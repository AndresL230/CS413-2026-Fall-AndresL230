"""Task 4 item 5: CSRF token and Origin validation for registration, sign-in,
sign-out, password change, and every state-changing library request; nothing
changes when a request is rejected; safe reads do not mutate (API.md §2.1,
§2.3.1, §7).

Every unsafe route is tested with every failure mode. Each rejected request
is followed by a check of the whole database (all four tables, read at the
persistence boundary), of the session state, and then by the same request
with the right Origin and token, which must succeed: so the rejection was
caused by the CSRF/Origin check and by nothing else.

Test-only helpers used in this file (see TEST_ONLY_HELPERS):
- FakeMonotonic `auth_clock` for the anonymous-context expiry test.
- A fake WSGI app passed as `rpc_app=` for the /rpc Origin tests (records
  whether the request reached it). One extra test uses the real Assign07 app
  from studio_db.routes.load_rpc_app() and is skipped if it cannot be loaded.
"""

import secrets
import sqlite3

import pytest

from conftest import (
    CSRF_COOKIE,
    DEFAULT_PASSWORD,
    ORIGIN,
    SESSION_COOKIE,
    VALUE_42,
    FakeMonotonic,
    assert_error,
    etag,
    make_password,
)

TEST_ONLY_HELPERS = [
    "test_anonymous_token_expires_with_its_context",       # FakeMonotonic auth_clock
    "test_rpc_rejects_foreign_origin_and_allows_missing_origin",  # fake rpc WSGI app
    "test_rpc_other_methods_are_not_origin_checked",              # fake rpc WSGI app
]

PW = DEFAULT_PASSWORD
PW2 = make_password("pw2")
TABLES = ("accounts", "programs", "collections", "cases")


# ------------------------------------------------------------------ helpers

def db_state(test_app):
    """Every row of every table, read from the SQLite file."""
    conn = sqlite3.connect(str(test_app.db_path))
    try:
        return {t: conn.execute(f"SELECT * FROM {t} ORDER BY 1, 2").fetchall() for t in TABLES}
    finally:
        conn.close()


def anon(test_app):
    api = test_app.client()
    api.bootstrap_csrf()
    return api


class World:
    """A signed-in owner with one program and one collection holding one case,
    an anonymous browser, and another signed-in account and anonymous browser
    whose tokens are "tokens from another session"."""

    def __init__(self, t):
        self.t = t
        self.owner = t.user("owner")
        self.program = self.owner.create_program("p1", "1 + 2")
        coll = self.owner.create_collection("c1")
        self.collection = self.owner.add_case(coll["id"], coll["revision"], name="k1")
        self.case = self.collection["cases"][0]
        self.other = t.user("other")
        self.anon = anon(t)
        self.other_anon = anon(t)


def _p(w):
    return w.program


def _c(w):
    return w.collection


ROUTES = {
    "register": ("anon", "POST", lambda w: "/auth/register",
                 lambda w: {"username": "newcomer", "password": PW}, None),
    "login": ("anon", "POST", lambda w: "/auth/login",
              lambda w: {"username": "owner", "password": PW}, None),
    "logout": ("owner", "POST", lambda w: "/auth/logout", lambda w: None, None),
    "password": ("owner", "PUT", lambda w: "/auth/password",
                 lambda w: {"current_password": PW, "new_password": PW2}, None),
    "create_program": ("owner", "POST", lambda w: "/programs",
                       lambda w: {"name": "p2", "source": "2"}, None),
    "update_program": ("owner", "PUT", lambda w: f"/programs/{_p(w)['id']}",
                       lambda w: {"name": "p1", "source": "3 + 4"}, _p),
    "delete_program": ("owner", "DELETE", lambda w: f"/programs/{_p(w)['id']}",
                       lambda w: None, _p),
    "create_collection": ("owner", "POST", lambda w: "/collections",
                          lambda w: {"name": "c2"}, None),
    "update_collection": ("owner", "PUT", lambda w: f"/collections/{_c(w)['id']}",
                          lambda w: {"name": "c1-renamed"}, _c),
    "delete_collection": ("owner", "DELETE", lambda w: f"/collections/{_c(w)['id']}",
                          lambda w: None, _c),
    "add_case": ("owner", "POST", lambda w: f"/collections/{_c(w)['id']}/cases",
                 lambda w: {"name": "k2", "source": "6 * 7", "expected": VALUE_42}, _c),
    "update_case": ("owner", "PUT",
                    lambda w: f"/collections/{_c(w)['id']}/cases/{w.case['id']}",
                    lambda w: {"name": "k1", "source": "40 + 2", "expected": VALUE_42}, _c),
    "delete_case": ("owner", "DELETE",
                    lambda w: f"/collections/{_c(w)['id']}/cases/{w.case['id']}",
                    lambda w: None, _c),
}


def foreign_token(w, actor):
    """A real, live token that belongs to a different context/session."""
    return w.other_anon.csrf_token if actor == "anon" else w.other.csrf_token


MODES = {
    # name: (kwargs builder, expected code)
    "csrf-missing": (lambda w, a: {"csrf": None}, "csrf_failed"),
    "csrf-wrong": (lambda w, a: {"csrf": secrets.token_urlsafe(32)}, "csrf_failed"),
    "csrf-malformed": (lambda w, a: {"csrf": "not-a-token"}, "csrf_failed"),
    "csrf-bearer-prefix": (lambda w, a: {"csrf": "Bearer " + _actor(w, a).csrf_token},
                           "csrf_failed"),
    "csrf-from-another-session": (lambda w, a: {"csrf": foreign_token(w, a)}, "csrf_failed"),
    "origin-missing": (lambda w, a: {"origin": None}, "origin_rejected"),
    "origin-foreign": (lambda w, a: {"origin": "http://evil.example"}, "origin_rejected"),
    "origin-null": (lambda w, a: {"origin": "null"}, "origin_rejected"),
    "origin-other-port": (lambda w, a: {"origin": "http://127.0.0.1:8001"}, "origin_rejected"),
    "origin-https": (lambda w, a: {"origin": "https://127.0.0.1:8000"}, "origin_rejected"),
    "origin-trailing-slash": (lambda w, a: {"origin": ORIGIN + "/"}, "origin_rejected"),
    "origin-foreign-and-csrf-missing": (
        lambda w, a: {"origin": "http://evil.example", "csrf": None}, "origin_rejected"),
}


def _actor(w, actor):
    return w.anon if actor == "anon" else w.owner


def send(w, route, **kw):
    actor, method, path, body, record = ROUTES[route]
    api = _actor(w, actor)
    if_match = etag(record(w)["revision"]) if record else None
    return api.request(method, path(w), body(w), if_match=if_match, **kw)


def session_snapshot(w):
    """Cookie jars and live-session status of the actors."""
    return (
        w.owner.cookie(), w.owner.cookie(CSRF_COOKIE),
        w.anon.cookie(), w.anon.cookie(CSRF_COOKIE),
        w.owner.get("/auth/me").status_code,
        w.other.get("/auth/me").status_code,
    )


# ------------------------------------------- every unsafe route x every mode

@pytest.mark.parametrize("mode", list(MODES))
@pytest.mark.parametrize("route", list(ROUTES))
def test_unsafe_route_rejects_bad_csrf_or_origin_and_changes_nothing(make_app, route, mode):
    t = make_app()
    w = World(t)
    actor = ROUTES[route][0]
    build, code = MODES[mode]
    kwargs = build(w, actor)

    db_before = db_state(t)
    sessions_before = session_snapshot(w)

    r = send(w, route, **kwargs)
    assert_error(r, 403, code)
    assert not r.headers.getlist("Set-Cookie"), r.headers.getlist("Set-Cookie")

    assert db_state(t) == db_before
    assert session_snapshot(w) == sessions_before

    # Control: the identical request with the right Origin and token succeeds.
    ok = send(w, route)
    assert 200 <= ok.status_code < 300, (route, ok.status_code, ok.get_data(as_text=True))


def test_duplicated_csrf_header_is_rejected(test_app):
    api = test_app.user("dup")
    before = db_state(test_app)
    r = api.client.post("/api/v1/programs", json={"name": "p", "source": "1"},
                        headers=[("Origin", ORIGIN), ("X-CSRF-Token", api.csrf_token),
                                 ("X-CSRF-Token", api.csrf_token)])
    assert_error(r, 403, "csrf_failed")
    assert db_state(test_app) == before


def test_origin_check_runs_before_body_parsing_and_session_check_before_origin(test_app):
    api = test_app.user("order")
    r = api.client.post("/api/v1/programs", data=b"{not json", content_type="text/plain",
                        headers={"Origin": "http://evil.example"})
    assert_error(r, 403, "origin_rejected")
    stranger = test_app.client()
    r = stranger.post("/programs", {"name": "p", "source": "1"}, origin="http://evil.example")
    assert_error(r, 401, "authentication_required")


# ------------------------------------------------------- token transitions

def test_old_anonymous_token_is_rejected_after_sign_in(test_app):
    assert anon(test_app).register("switch").status_code == 202
    api = anon(test_app)
    anon_token, context_id = api.csrf_token, api.cookie(CSRF_COOKIE)
    assert api.login("switch").status_code == 200
    before = db_state(test_app)

    for route in ("create_program", "logout", "password"):
        actor, method, path, body, _ = ROUTES[route]
        r = api.request(method, path(None), body(None), csrf=anon_token)
        assert_error(r, 403, "csrf_failed")
    # Even with the old context cookie put back, register/login reject it.
    api.client.set_cookie(CSRF_COOKIE, context_id)
    r = api.post("/auth/register", {"username": "late", "password": PW}, csrf=anon_token)
    assert_error(r, 403, "csrf_failed")
    assert db_state(test_app) == before
    assert api.get("/auth/me").status_code == 200


def test_anonymous_token_never_accepted_on_authenticated_routes(test_app):
    owner = test_app.user("owner")
    stranger = anon(test_app)
    # The signed-in browser presents someone's valid anonymous context and token.
    owner.client.set_cookie(CSRF_COOKIE, stranger.cookie(CSRF_COOKIE))
    before = db_state(test_app)
    r = owner.post("/programs", {"name": "p", "source": "1"}, csrf=stranger.csrf_token)
    assert_error(r, 403, "csrf_failed")
    r = owner.post("/auth/logout", csrf=stranger.csrf_token)
    assert_error(r, 403, "csrf_failed")
    assert db_state(test_app) == before
    assert owner.get("/auth/me").status_code == 200


def test_anonymous_token_needs_its_own_context_cookie(test_app):
    a, b = anon(test_app), anon(test_app)
    r = a.post("/auth/register", {"username": "mixup", "password": PW}, csrf=b.csrf_token)
    assert_error(r, 403, "csrf_failed")
    nocookie = test_app.client()
    r = nocookie.post("/auth/register", {"username": "mixup", "password": PW},
                      csrf=a.csrf_token)
    assert_error(r, 403, "csrf_failed")
    assert db_state(test_app)["accounts"] == []


def test_session_token_without_its_session_cookie_is_rejected_on_pre_auth_routes(test_app):
    owner = test_app.user("owner")
    stranger = anon(test_app)
    r = stranger.post("/auth/register", {"username": "x-user", "password": PW},
                      csrf=owner.csrf_token)
    assert_error(r, 403, "csrf_failed")
    r = stranger.post("/auth/login", {"username": "owner", "password": PW},
                      csrf=owner.csrf_token)
    assert_error(r, 403, "csrf_failed")


def test_new_bootstrap_replaces_the_anonymous_context(test_app):
    api = anon(test_app)
    old_token = api.csrf_token
    api.bootstrap_csrf()
    assert api.csrf_token != old_token
    r = api.post("/auth/register", {"username": "replaced", "password": PW}, csrf=old_token)
    assert_error(r, 403, "csrf_failed")
    assert api.register("replaced").status_code == 202


def test_registration_does_not_consume_the_anonymous_token(test_app):
    api = anon(test_app)
    token = api.csrf_token
    assert api.register("reg-one").status_code == 202
    assert api.register("reg-two").status_code == 202
    assert api.csrf_token == token
    assert api.login("reg-one").status_code == 200


def test_anonymous_token_expires_with_its_context(make_app):
    clock = FakeMonotonic()  # TEST-ONLY HELPER
    t = make_app(auth_clock=clock)
    api = anon(t)
    clock.advance(900)
    assert_error(api.register("expired"), 403, "csrf_failed")
    api.bootstrap_csrf()
    assert api.register("expired").status_code == 202


def test_csrf_bootstrap_with_a_session_returns_its_current_token_without_rotation(test_app):
    api = test_app.user("tabs")
    a = api.get("/auth/csrf")
    b = api.get("/auth/csrf", headers={"Origin": ORIGIN})
    assert a.get_json() == b.get_json() == {"csrf_token": api.csrf_token, "scope": "session"}
    assert not a.headers.getlist("Set-Cookie") and not b.headers.getlist("Set-Cookie")
    api.create_program("still-valid")


# -------------------------------------------------- GET /auth/csrf Origin

@pytest.mark.parametrize("origin", ["http://evil.example", "null", "http://127.0.0.1:8001",
                                    ORIGIN + "/"])
def test_csrf_bootstrap_rejects_a_foreign_origin(test_app, origin):
    r = test_app.client().get("/auth/csrf", headers={"Origin": origin})
    assert_error(r, 403, "origin_rejected")
    assert not r.headers.getlist("Set-Cookie")


@pytest.mark.parametrize("origin", [None, ORIGIN, "http://localhost:8000"])
def test_csrf_bootstrap_allows_missing_or_allowed_origin(test_app, origin):
    headers = {"Origin": origin} if origin else {}
    r = test_app.client().get("/auth/csrf", headers=headers)
    assert r.status_code == 200
    assert r.get_json()["scope"] == "anonymous"


def test_signed_in_csrf_bootstrap_with_foreign_origin_is_rejected(test_app):
    api = test_app.user("tabs")
    r = api.get("/auth/csrf", headers={"Origin": "http://evil.example"})
    assert_error(r, 403, "origin_rejected")
    assert "csrf_token" not in r.get_data(as_text=True)


# -------------------------------------------------- safe reads do not mutate

def test_safe_reads_do_not_mutate_anything(test_app):
    api = test_app.user("reader")
    program = api.create_program("p1", "1 + 2")
    coll = api.create_collection("c1")
    coll = api.add_case(coll["id"], coll["revision"], name="k1")
    before = db_state(test_app)
    token = api.csrf_token

    reads = [
        "/programs", f"/programs/{program['id']}", "/collections",
        f"/collections/{coll['id']}", "/auth/me", "/auth/csrf", "/health",
        "/programs?limit=1", f"/programs/{program['id']}",
    ]
    for _ in range(3):
        for path in reads:
            r = api.get(path)
            assert r.status_code == 200, (path, r.get_data(as_text=True))
            assert not r.headers.getlist("Set-Cookie"), path
        # GETs ignore Origin, even a foreign one, and never need a token.
        assert api.get("/programs", headers={"Origin": "http://evil.example"}).status_code == 200

    assert db_state(test_app) == before
    status, tag, body = api.snapshot(f"/programs/{program['id']}")
    assert tag == etag(program["revision"])
    assert body["program"]["updated_at"] == program["updated_at"]
    status, tag, body = api.snapshot(f"/collections/{coll['id']}")
    assert tag == etag(coll["revision"])
    assert body["collection"] == coll
    assert api.csrf_token == token
    assert api.get("/auth/csrf").get_json()["csrf_token"] == token


def test_get_never_performs_a_state_change(test_app):
    # State changes only happen through unsafe methods: GET on mutation paths
    # is either a read or 405, never a mutation.
    api = test_app.user("getter")
    before = db_state(test_app)
    for path in ("/auth/logout", "/auth/password", "/auth/register", "/auth/login"):
        r = api.get(path)
        assert r.status_code == 405, path
    assert db_state(test_app) == before
    assert api.get("/auth/me").status_code == 200


# ------------------------------------------------------------------- /rpc

class FakeRpc:
    """TEST-ONLY HELPER: a tiny WSGI app standing in for the Assign07 service."""

    def __init__(self):
        self.calls = []

    def __call__(self, environ, start_response):
        self.calls.append((environ["REQUEST_METHOD"], environ.get("HTTP_ORIGIN")))
        start_response("200 OK", [("Content-Type", "application/json")])
        return [b'{"jsonrpc": "2.0", "id": 1, "result": "fake"}']


RPC_BODY = {"jsonrpc": "2.0", "id": 1, "method": "service.health"}


@pytest.mark.parametrize("origin, allowed", [
    (None, True),
    (ORIGIN, True),
    ("http://localhost:8000", True),
    ("http://evil.example", False),
    ("null", False),
    ("http://127.0.0.1:8001", False),
    (ORIGIN + "/", False),
])
def test_rpc_rejects_foreign_origin_and_allows_missing_origin(make_app, origin, allowed):
    fake = FakeRpc()  # TEST-ONLY HELPER: fake rpc WSGI app
    t = make_app(rpc_app=fake)
    client = t.app.test_client()
    headers = {"Origin": origin} if origin else {}
    r = client.post("/rpc", json=RPC_BODY, headers=headers)
    if allowed:
        assert r.status_code == 200
        assert fake.calls == [("POST", origin)]
    else:
        assert_error(r, 403, "origin_rejected")
        assert fake.calls == []


def test_rpc_other_methods_are_not_origin_checked(make_app):
    fake = FakeRpc()  # TEST-ONLY HELPER: fake rpc WSGI app
    t = make_app(rpc_app=fake)
    r = t.app.test_client().get("/rpc", headers={"Origin": "http://evil.example"})
    assert r.status_code == 200 and fake.calls == [("GET", "http://evil.example")]


def test_real_rpc_app_origin_rule(make_app):
    from studio_db.routes import load_rpc_app
    try:
        rpc = load_rpc_app()
    except Exception as exc:  # noqa: BLE001 - LAMBDA3 not available here
        pytest.skip(f"Assign07 RPC app not loadable: {type(exc).__name__}")
    t = make_app(rpc_app=rpc)
    client = t.app.test_client()
    r = client.post("/rpc", json=RPC_BODY)
    assert r.status_code == 200
    assert r.get_json()["result"]["status"] == "ok"
    r = client.post("/rpc", json=RPC_BODY, headers={"Origin": ORIGIN})
    assert r.status_code == 200
    r = client.post("/rpc", json=RPC_BODY, headers={"Origin": "http://evil.example"})
    assert_error(r, 403, "origin_rejected")
    # /rpc ignores session cookies and needs no CSRF token.
    client.set_cookie(SESSION_COOKIE, secrets.token_urlsafe(32))
    r = client.post("/rpc", json=RPC_BODY)
    assert r.status_code == 200 and not r.headers.getlist("Set-Cookie")
