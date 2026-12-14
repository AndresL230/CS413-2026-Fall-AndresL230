"""Spec test item 6: every database route, including the nested case routes,
requires authentication (API.md §2.1.1 step 3, §4, §14). Also the auth
routes that need a session: logout, me, password change (§2.1.3).

Every library route x method is sent with five session-cookie variants:
no cookie, a malformed cookie, an unknown (well-formed, never issued) cookie,
a revoked cookie (signed out), and an expired cookie (idle timeout). Each
request targets REAL records of a signed-in user with a valid body, a
current If-Match, an allowed Origin and the user's real CSRF token, so the
only thing wrong with it is the session. Each must give the identical
`401 authentication_required` body, clear a presented cookie, and change
nothing in the database (all four tables compared row by row).

A positive control proves every route is reachable with a valid session (the
401 comes from the session check, not from a broken route).
"""

import pytest

from conftest import (
    API,
    DEFAULT_PASSWORD,
    ORIGIN,
    SESSION_COOKIE,
    VALUE_42,
    FakeMonotonic,
    TestApp,
    assert_error,
    etag,
    make_password,
)
from crash_child import db_state

TEST_ONLY_HELPERS = [
    "FakeMonotonic auth clock (conftest) to expire a session without waiting 30 minutes",
    "direct SQL read of all tables (crash_child.db_state) to prove nothing changed",
]

# (method, path template, body template). {p} program, {c} collection, {k} case.
ROUTES = [
    ("GET", "/programs", None),
    ("POST", "/programs", {"name": "intruder", "source": "1"}),
    ("GET", "/programs/{p}", None),
    ("PUT", "/programs/{p}", {"name": "hijacked", "source": "2"}),
    ("DELETE", "/programs/{p}", None),
    ("GET", "/collections", None),
    ("POST", "/collections", {"name": "intruder"}),
    ("GET", "/collections/{c}", None),
    ("PUT", "/collections/{c}", {"name": "hijacked"}),
    ("DELETE", "/collections/{c}", None),
    ("POST", "/collections/{c}/cases", {"name": "x", "source": "1", "expected": VALUE_42}),
    ("PUT", "/collections/{c}/cases/{k}", {"name": "y", "source": "1", "expected": VALUE_42}),
    ("DELETE", "/collections/{c}/cases/{k}", None),
    ("POST", "/auth/logout", None),
    ("GET", "/auth/me", None),
    ("PUT", "/auth/password", {"current_password": DEFAULT_PASSWORD,
                               "new_password": make_password("new")}),
]
ROUTE_IDS = [f"{m} {p}" for m, p, _ in ROUTES]
COOKIES = ["none", "malformed", "unknown", "revoked", "expired"]


class World:
    """One app with a signed-in owner holding a program and a collection with
    a case, plus a revoked and an expired session cookie of that owner."""

    def __init__(self, tmp_path):
        self.clock = FakeMonotonic()  # TEST-ONLY HELPER: manual auth clock
        self.app = TestApp(tmp_path / "protect.sqlite3", auth_clock=self.clock)
        owner = self.app.user("owner")
        self.csrf_of_expired = owner.csrf_token
        self.program = owner.create_program()
        coll = owner.create_collection()
        self.collection = owner.add_case(coll["id"], 1)
        self.case_id = self.collection["cases"][0]["id"]
        self.expired_cookie = owner.cookie()

        # Revoked: sign in on another browser, then sign out there.
        other = self.app.client()
        assert other.login("owner").status_code == 200
        self.revoked_cookie = other.cookie()
        self.revoked_csrf = other.csrf_token
        assert other.logout().status_code == 204

        # Expire the first session (idle timeout is 1800 s).
        self.clock.advance(1801)
        self.unknown_cookie = "A" * 43  # well-formed token, never issued

    def path(self, template):
        return template.format(p=self.program["id"], c=self.collection["id"], k=self.case_id)

    def if_match(self, template):
        if "{k}" in template or "{c}" in template:
            return etag(self.collection["revision"])
        if "{p}" in template:
            return etag(self.program["revision"])
        return None


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    w = World(tmp_path_factory.mktemp("t20"))
    yield w
    w.app.close()


def _send(world, method, template, body, cookie_kind):
    api = world.app.client()
    csrf = world.csrf_of_expired
    if cookie_kind == "malformed":
        api.client.set_cookie(SESSION_COOKIE, "not a session!")
    elif cookie_kind == "unknown":
        api.client.set_cookie(SESSION_COOKIE, world.unknown_cookie)
    elif cookie_kind == "revoked":
        api.client.set_cookie(SESSION_COOKIE, world.revoked_cookie)
        csrf = world.revoked_csrf
    elif cookie_kind == "expired":
        api.client.set_cookie(SESSION_COOKIE, world.expired_cookie)
    api.csrf_token = csrf  # a real token, so CSRF could not be the failing check
    return api.request(method, world.path(template), body,
                       if_match=world.if_match(template), origin=ORIGIN)


@pytest.mark.parametrize("cookie_kind", COOKIES)
@pytest.mark.parametrize("method,template,body", ROUTES, ids=ROUTE_IDS)
def test_route_without_valid_session_is_401_and_changes_nothing(world, method, template,
                                                                body, cookie_kind):
    before = db_state(world.app.db_path)  # uses TEST-ONLY HELPER: direct SQL read
    r = _send(world, method, template, body, cookie_kind)
    assert_error(r, 401, "authentication_required")
    assert r.headers["Cache-Control"] == "no-store, no-transform"
    set_cookies = r.headers.getlist("Set-Cookie")
    if cookie_kind == "none":
        assert not any(c.startswith(f"{SESSION_COOKIE}=") for c in set_cookies)
    else:
        # A presented cookie is cleared (§2.1.1 step 3).
        cleared = [c for c in set_cookies if c.startswith(f"{SESSION_COOKIE}=;")]
        assert cleared, set_cookies
        assert "Expires=Thu, 01 Jan 1970" in cleared[0] or "Max-Age=0" in cleared[0]
    assert db_state(world.app.db_path) == before


@pytest.mark.parametrize("method,template,body", ROUTES, ids=ROUTE_IDS)
def test_all_session_failures_give_the_identical_401_body(world, method, template, body):
    bodies = {kind: _send(world, method, template, body, kind).get_data()
              for kind in COOKIES}
    assert len(set(bodies.values())) == 1, bodies


def test_401_for_existing_and_unknown_ids_is_identical(world):
    """Without a session, a real ID and a made-up ID are indistinguishable."""
    api = world.app.client()
    real = api.get(f"/programs/{world.program['id']}")
    fake = api.get("/programs/prg_ffffffffffffffff")
    assert real.status_code == fake.status_code == 401
    assert real.get_data() == fake.get_data()
    real = api.delete(f"/collections/{world.collection['id']}/cases/{world.case_id}",
                      if_match='"1"')
    fake = api.delete("/collections/col_ffffffffffffffff/cases/case_ffffffffffffffff",
                      if_match='"1"')
    assert real.status_code == fake.status_code == 401
    assert real.get_data() == fake.get_data()


def test_query_and_body_cannot_supply_an_identity(world):
    """Query strings, headers and bodies naming a user never authenticate."""
    api = world.app.client()
    owner_id = db_state(world.app.db_path)["accounts"][0][0]  # uses TEST-ONLY HELPER: SQL read
    r = api.get("/programs", query={"owner_id": owner_id})
    assert_error(r, 401, "authentication_required")
    r = api.get("/programs", headers={"X-User-Id": owner_id, "Authorization": f"Bearer {owner_id}"})
    assert_error(r, 401, "authentication_required")
    r = api.post("/programs", {"name": "x", "source": "1", "owner_id": owner_id})
    assert_error(r, 401, "authentication_required")


def test_positive_control_every_route_passes_the_session_check(make_app):
    """With a valid session the same requests are not 401: the routes exist
    and the 401s above come from the session check."""
    app = make_app()
    owner = app.user("control")
    program = owner.create_program()
    coll = owner.add_case(owner.create_collection()["id"], 1)
    ids = {"p": program["id"], "c": coll["id"], "k": coll["cases"][0]["id"]}
    # Deletes last (case before its collection), so every target still exists.
    ordered = sorted(ROUTES, key=lambda r: (r[0] == "DELETE") * (10 - r[1].count("{")))
    for method, template, body in ordered:
        if template == "/auth/logout":
            continue  # would end the session; checked last
        rev = None
        if "{c}" in template:
            got = owner.get(f"/collections/{ids['c']}")
            rev = got.headers.get("ETag", '"1"')
        elif "{p}" in template:
            got = owner.get(f"/programs/{ids['p']}")
            rev = got.headers.get("ETag", '"1"')
        r = owner.request(method, template.format(**ids), body, if_match=rev)
        assert r.status_code != 401, (method, template, r.get_data(as_text=True))
        assert r.status_code < 300, (method, template, r.get_data(as_text=True))
        if template == "/auth/password":
            owner.csrf_token = r.get_json()["csrf_token"]
    assert owner.logout().status_code == 204
    assert_error(owner.get("/auth/me"), 401, "authentication_required")


def test_unknown_route_is_404_before_the_session_check(world):
    """Steps 1-2 come before step 3: no session + unknown path is 404."""
    api = world.app.client()
    r = api.get("/programz")
    assert_error(r, 404, "record_not_found")
    assert api.client.open(API + "/programs/x", method="PATCH").status_code == 405
