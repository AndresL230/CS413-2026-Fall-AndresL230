"""Shared fixtures. Tests only touch the service through HTTP (Flask test client).

Two clocks are injected for determinism, never the store:
- TickClock: each timestamp is 1 ms after the previous one, so "updated_at
  changed" assertions cannot flake when two requests land in the same ms.
- FakeMonotonic: lets snapshot-expiry tests move time forward.
"""

import threading
from datetime import UTC, datetime, timedelta

import pytest

from studio_db.routes import create_app
from studio_db.service import DatabaseService
from studio_db.store import InMemoryStore

API = "/api/v1"
JSON = "application/json"
VALUE_42 = {"kind": "value", "value": "42"}
TYPE_ERROR = {"kind": "error", "category": "type"}
SYNTAX_ERROR = {"kind": "error", "category": "syntax"}


class TickClock:
    def __init__(self):
        self._t = datetime(2026, 11, 30, 12, 0, 0, tzinfo=UTC)
        self._lock = threading.Lock()

    def __call__(self):
        with self._lock:
            self._t += timedelta(milliseconds=1)
            t = self._t
        return t.strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


class FakeMonotonic:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def etag(rev):
    return f'"{rev}"'


class Api:
    """Thin helper over the Flask test client. Every call is a real HTTP request."""

    def __init__(self, client):
        self.client = client

    def request(self, method, path, body=None, *, if_match=None, headers=None, **kw):
        hdrs = dict(headers or {})
        if if_match is not None:
            hdrs["If-Match"] = if_match
        if body is not None:
            kw["json"] = body
        return self.client.open(API + path, method=method, headers=hdrs, **kw)

    def get(self, path, query=None):
        return self.client.get(API + path, query_string=query)

    def post(self, path, body, **kw):
        return self.request("POST", path, body, **kw)

    def put(self, path, body, **kw):
        return self.request("PUT", path, body, **kw)

    def delete(self, path, **kw):
        return self.request("DELETE", path, **kw)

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


def build_app(limits=None, snapshot_clock=None):
    service = DatabaseService(InMemoryStore(), limits=limits, clock=TickClock(),
                              snapshot_clock=snapshot_clock)
    app = create_app(service=service)
    app.config["TESTING"] = True
    return app


@pytest.fixture
def app():
    return build_app()


@pytest.fixture
def api(app):
    return Api(app.test_client())


@pytest.fixture
def make_api():
    """Factory for an Api on a fresh app with custom limits or snapshot clock."""

    def make(limits=None, snapshot_clock=None):
        return Api(build_app(limits, snapshot_clock).test_client())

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
