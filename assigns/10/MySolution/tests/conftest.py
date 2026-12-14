"""Shared fixtures. Tests reach the application only through HTTP (Flask test
client) unless a test says otherwise.

Every app gets its own temporary SQLite database (real schema, real
transactions) and the real studio_auth layer with real Argon2id hashing.

Test-only helpers (injected through create_app's documented hooks; marked with
`# TEST-ONLY HELPER` where used):
- TickClock: each record timestamp is 1 ms after the previous one, so
  "updated_at changed" assertions cannot flake within one millisecond.
- FakeMonotonic: a manual monotonic clock for snapshot expiry and for the auth
  layer (session idle/absolute expiry, CSRF context lifetime, throttling).
- rpc_app=None: the Flask app is built without the Assign07 /rpc mount unless
  a test asks for it, so library tests do not start LAMBDA3 workers.
"""

import itertools
import secrets
import threading
from datetime import UTC, datetime, timedelta

import pytest

from studio_auth import AuthConfig, AuthService
from studio_db.config import Settings
from studio_db.routes import create_app
from studio_db.service import DatabaseService
from studio_db.sqlite_store import Database, SQLiteAccountRepository, SQLiteStore

API = "/api/v1"
JSON = "application/json"
ORIGIN = "http://127.0.0.1:8000"
SESSION_COOKIE = "lambda_session"
CSRF_COOKIE = "lambda_csrf"
VALUE_42 = {"kind": "value", "value": "42"}
TYPE_ERROR = {"kind": "error", "category": "type"}
SYNTAX_ERROR = {"kind": "error", "category": "syntax"}
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}

# No password is fixed in the repository: every password that creates or signs
# in to an account is generated per test run. The space keeps it a passphrase;
# 32 random base64url characters cannot be on the blocklist or contain a
# test username's context words.
def make_password(label="pw"):
    """A fresh policy-valid password for this run (>= 15 code points)."""
    return f"{label} {secrets.token_urlsafe(24)}"


DEFAULT_PASSWORD = make_password()


class TickClock:  # TEST-ONLY HELPER
    def __init__(self):
        self._t = datetime(2026, 11, 30, 12, 0, 0, tzinfo=UTC)
        self._lock = threading.Lock()

    def __call__(self):
        with self._lock:
            self._t += timedelta(milliseconds=1)
            t = self._t
        return t.strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


class FakeMonotonic:  # TEST-ONLY HELPER
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def etag(rev):
    return f'"{rev}"'


class Api:
    """Helper over one Flask test client (one browser: its own cookie jar).

    Unsafe requests automatically carry `Origin` and the current
    `X-CSRF-Token`, like the studio does. Pass `origin=None` / `csrf=None` to
    omit them, or other values to send wrong ones. Every call is a real HTTP
    request through the full app (session, CSRF, routes, service, SQLite).
    """

    def __init__(self, client, app=None):
        self.client = client
        self.app = app
        self.csrf_token = None
        self.user = None

    # -------------------------------------------------------------- raw HTTP

    def request(self, method, path, body=None, *, if_match=None, headers=None,
                origin=..., csrf=..., **kw):
        hdrs = dict(headers or {})
        if if_match is not None:
            hdrs["If-Match"] = if_match
        if method.upper() in UNSAFE:
            if origin is ...:
                origin = ORIGIN
            if csrf is ...:
                csrf = self.csrf_token
        else:
            origin = None if origin is ... else origin
            csrf = None if csrf is ... else csrf
        if origin is not None:
            hdrs.setdefault("Origin", origin)
        if csrf is not None:
            hdrs.setdefault("X-CSRF-Token", csrf)
        if body is not None:
            kw["json"] = body
        return self.client.open(API + path, method=method, headers=hdrs, **kw)

    def get(self, path, query=None, **kw):
        return self.request("GET", path, query_string=query, **kw)

    def post(self, path, body=None, **kw):
        return self.request("POST", path, body, **kw)

    def put(self, path, body=None, **kw):
        return self.request("PUT", path, body, **kw)

    def delete(self, path, **kw):
        return self.request("DELETE", path, **kw)

    # ----------------------------------------------------------------- auth

    def bootstrap_csrf(self):
        r = self.get("/auth/csrf")
        assert r.status_code == 200, r.get_data(as_text=True)
        self.csrf_token = r.get_json()["csrf_token"]
        return r

    def register(self, username, password=DEFAULT_PASSWORD):
        if self.csrf_token is None:
            self.bootstrap_csrf()
        return self.post("/auth/register", {"username": username, "password": password})

    def login(self, username, password=DEFAULT_PASSWORD):
        if self.csrf_token is None:
            self.bootstrap_csrf()
        r = self.post("/auth/login", {"username": username, "password": password})
        if r.status_code == 200:
            body = r.get_json()
            self.csrf_token = body["csrf_token"]
            self.user = body["user"]
        return r

    def signup(self, username, password=DEFAULT_PASSWORD):
        """Register + sign in; asserts success; returns the public user."""
        r = self.register(username, password)
        assert r.status_code == 202, r.get_data(as_text=True)
        r = self.login(username, password)
        assert r.status_code == 200, r.get_data(as_text=True)
        return self.user

    def logout(self):
        return self.post("/auth/logout")

    def cookie(self, name=SESSION_COOKIE):
        c = self.client.get_cookie(name)
        return None if c is None else c.value

    # -- creation helpers that assert success and return the representation

    def create_program(self, name="prog", source="1 + 2", **extra):
        r = self.post("/programs", {"name": name, "source": source, **extra})
        assert r.status_code == 201, r.get_json()
        return r.get_json()["program"]

    def create_collection(self, name="coll", **extra):
        r = self.post("/collections", {"name": name, **extra})
        assert r.status_code == 201, r.get_json()
        return r.get_json()["collection"]

    def add_case(self, collection_id, revision, name="case", source="20 + 22",
                 expected=VALUE_42, **extra):
        r = self.post(f"/collections/{collection_id}/cases",
                      {"name": name, "source": source, "expected": expected, **extra},
                      if_match=etag(revision))
        assert r.status_code == 201, r.get_json()
        return r.get_json()["collection"]

    def snapshot(self, path):
        """GET a record; return (status, ETag, body) for before/after comparisons."""
        r = self.get(path)
        return r.status_code, r.headers.get("ETag"), r.get_json()


class TestApp:
    """One running application instance (Flask app + SQLite file + auth)."""

    __test__ = False  # not a pytest test class

    def __init__(self, db_path, *, limits=None, snapshot_clock=None, auth_clock=None,
                 auth_config=None, rpc_app=None, settings_env=None):
        self.db_path = db_path
        self.db = Database(db_path)
        self.auth_clock = auth_clock
        self.settings = Settings.from_env({"STUDIO_DB_PATH": str(db_path), **(settings_env or {})})
        service = DatabaseService(SQLiteStore(self.db), limits=limits, clock=TickClock(),
                                  snapshot_clock=snapshot_clock)
        auth_kwargs = {"clock": auth_clock} if auth_clock is not None else {}
        self.auth = AuthService(SQLiteAccountRepository(self.db),
                                auth_config or AuthConfig(), **auth_kwargs)
        self.app = create_app(self.settings, db=self.db, service=service, auth=self.auth,
                              rpc_app=rpc_app)
        self.app.config["TESTING"] = True

    def client(self):
        """A new browser: a fresh test client with an empty cookie jar."""
        return Api(self.app.test_client(), self.app)

    def user(self, username=None, password=DEFAULT_PASSWORD):
        """A new browser signed in as a newly registered user."""
        username = username or f"user{next(_names)}"
        api = self.client()
        api.signup(username, password)
        return api

    def close(self):
        self.db.close()


_names = itertools.count(1)


@pytest.fixture
def make_app(tmp_path):
    """Factory: make_app(limits=..., snapshot_clock=..., auth_clock=...) -> TestApp.

    Each call gets its own database file under tmp_path. Pass the same
    `db_path=` again to simulate a restart on the same database.
    """
    created = []
    counter = itertools.count(1)

    def make(db_path=None, **kw):
        path = db_path or tmp_path / f"studio-{next(counter)}.sqlite3"
        t = TestApp(path, **kw)
        created.append(t)
        return t

    yield make
    for t in created:
        t.close()


@pytest.fixture
def test_app(make_app):
    return make_app()


@pytest.fixture
def app(test_app):
    return test_app.app


@pytest.fixture
def api(test_app):
    """Signed-in user 'alice' on a fresh app: the Assign09 suite runs as her."""
    return test_app.user("alice")


@pytest.fixture
def make_api(make_app):
    """Factory for a signed-in Api on a fresh app with custom limits or snapshot clock."""

    def make(limits=None, snapshot_clock=None):
        return make_app(limits=limits, snapshot_clock=snapshot_clock).user("alice")

    return make


def assert_error(resp, status, code, **details):
    assert resp.status_code == status, (resp.status_code, resp.get_data(as_text=True))
    assert resp.mimetype == JSON
    body = resp.get_json()
    assert set(body) == {"error"}
    assert body["error"]["code"] == code
    assert isinstance(body["error"]["message"], str) and body["error"]["message"]
    for key, value in details.items():
        assert body["error"]["details"][key] == value, body
    return body["error"]
