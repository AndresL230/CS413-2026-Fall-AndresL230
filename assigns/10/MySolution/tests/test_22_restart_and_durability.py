"""Spec test item 10 (data survives restart; documented session/cursor
behavior after restart; a storage error is never reported as success;
concurrent same-If-Match writes are atomic) and spec durability item 5
(password verifiers are never returned by any HTTP endpoint). Also item 3's
"documented restart behavior" for sessions. API.md §18, §19, §20.

"Restart" = close the TestApp (every SQLite connection closed, all process
memory state dropped: sessions, CSRF contexts, throttle, snapshots) and build
a new TestApp on the same database file.
"""

import logging
import sqlite3
import sys
import threading

import pytest

from conftest import (
    DEFAULT_PASSWORD,
    SESSION_COOKIE,
    TYPE_ERROR,
    VALUE_42,
    Api,
    assert_error,
    etag,
)
from crash_child import db_state

TEST_ONLY_HELPERS = [
    "monkeypatch of Database.connection with a wrapper whose COMMIT raises (storage failure)",
    "sys.setswitchinterval(1e-6) during the race test (forces thread interleaving)",
    "direct SQL read (crash_child.db_state) of every table before/after",
]


# ------------------------------------------------------------------- restart

def _build_library(app):
    a = app.user("restart_a")
    b = app.user("restart_b")
    p1 = a.create_program("p1", "1 + 2", description="first")
    p2 = a.create_program("p2", "3 * 4")
    gone = a.create_program("gone", "0")
    assert a.delete(f"/programs/{gone['id']}", if_match='"1"').status_code == 204
    for rev in (1, 2):
        r = a.put(f"/programs/{p1['id']}", {"name": "p1", "source": f"{rev} + 40",
                                            "description": f"rev{rev + 1}"},
                  if_match=etag(rev))
        assert r.status_code == 200
    coll = a.create_collection("suite", description="ordered cases")
    coll = a.add_case(coll["id"], 1, name="c1")
    coll = a.add_case(coll["id"], 2, name="c2", source="1 + true", expected=TYPE_ERROR)
    coll = a.add_case(coll["id"], 3, name="c3", source="(", expected={"kind": "error",
                                                                    "category": "syntax"})
    c2 = coll["cases"][1]["id"]
    r = a.delete(f"/collections/{coll['id']}/cases/{c2}", if_match='"4"')
    coll = r.get_json()["collection"]
    coll = a.add_case(coll["id"], 5, name="c4", description="added last")
    c3 = coll["cases"][1]["id"]
    r = a.put(f"/collections/{coll['id']}/cases/{c3}",
              {"name": "c3", "source": "6 * 7", "expected": VALUE_42}, if_match='"6"')
    assert r.status_code == 200
    a.create_collection("empty")
    b.create_program("p1", "99")  # same name, other account
    return a, b, [p1["id"], p2["id"]], [coll["id"]]


def _observe(api, program_ids, collection_ids):
    seen = {}
    for pid in program_ids:
        seen[pid] = api.snapshot(f"/programs/{pid}")
    for cid in collection_ids:
        seen[cid] = api.snapshot(f"/collections/{cid}")
    seen["programs"] = api.get("/programs").get_json()
    seen["collections"] = api.get("/collections").get_json()
    return seen


def test_library_survives_restart_exactly(make_app):
    app1 = make_app()
    a, b, pids, cids = _build_library(app1)
    before_a = _observe(a, pids, cids)
    before_b = _observe(b, [], [])
    rows_before = db_state(app1.db_path)  # uses TEST-ONLY HELPER: direct SQL read
    coll = before_a[cids[0]][2]["collection"]
    assert [c["name"] for c in coll["cases"]] == ["c1", "c3", "c4"]
    assert coll["revision"] == 7
    app1.close()

    app2 = make_app(db_path=app1.db_path)
    assert db_state(app2.db_path) == rows_before
    a2, b2 = app2.client(), app2.client()
    assert a2.login("restart_a").status_code == 200
    assert b2.login("restart_b").status_code == 200
    assert a2.user == a.user and b2.user == b.user  # same immutable user IDs
    after_a = _observe(a2, pids, cids)
    after_b = _observe(b2, [], [])
    # IDs, names, sources, case order, revisions, ETags, timestamps: identical.
    assert after_a == before_a
    assert after_b == before_b
    # The stored revisions keep working as If-Match values after restart.
    r = a2.put(f"/programs/{pids[0]}", {"name": "p1", "source": "7"}, if_match='"3"')
    assert r.status_code == 200 and r.headers["ETag"] == '"4"'
    r = a2.post(f"/collections/{cids[0]}/cases",
                {"name": "c5", "source": "42", "expected": VALUE_42}, if_match='"7"')
    assert r.status_code == 201
    assert [c["name"] for c in r.get_json()["collection"]["cases"]] == ["c1", "c3", "c4", "c5"]
    # New records still sort after the old ones (creation sequence persisted).
    a2.create_program("p-new")
    names = [p["name"] for p in a2.get("/programs").get_json()["items"]]
    assert names == ["p1", "p2", "p-new"]


def test_after_restart_old_sessions_csrf_tokens_and_cursors_are_dead(make_app):
    app1 = make_app()
    a = app1.user("sess_a")
    for i in range(3):
        a.create_program(f"p{i}")
    old_cookie = a.cookie()
    old_csrf = a.csrf_token
    cursor = a.get("/programs", query={"limit": "1"}).get_json()["next_cursor"]
    assert cursor
    app1.close()

    app2 = make_app(db_path=app1.db_path)
    stale = app2.client()
    stale.client.set_cookie(SESSION_COOKIE, old_cookie)
    stale.csrf_token = old_csrf
    r = stale.get("/auth/me")
    assert_error(r, 401, "authentication_required")
    assert any(c.startswith(f"{SESSION_COOKIE}=;") for c in r.headers.getlist("Set-Cookie"))
    stale.client.set_cookie(SESSION_COOKIE, old_cookie)
    assert_error(stale.get("/programs"), 401, "authentication_required")
    stale.client.set_cookie(SESSION_COOKIE, old_cookie)
    assert_error(stale.post("/programs", {"name": "x", "source": "1"}), 401,
                 "authentication_required")

    # The account itself survived: sign in again with the same password.
    fresh = app2.client()
    r = fresh.login("sess_a", DEFAULT_PASSWORD)
    assert r.status_code == 200
    assert fresh.cookie() != old_cookie
    # Old cursor: `expired`, byte-identical to a never-issued cursor.
    r = fresh.get("/programs", query={"limit": "1", "cursor": cursor})
    assert_error(r, 400, "invalid_request", location="query", field="cursor",
                 problem="expired")
    kind_offset = cursor.split(".", 2)[2]
    unknown = fresh.get("/programs", query={"limit": "1",
                                           "cursor": f"c1.{'Z' * 22}.{kind_offset}"})
    assert r.get_data() == unknown.get_data()
    # Old CSRF token with the new session: 403 csrf_failed, nothing created.
    r = fresh.post("/programs", {"name": "x", "source": "1"}, csrf=old_csrf)
    assert_error(r, 403, "csrf_failed")
    assert [p["name"] for p in fresh.get("/programs").get_json()["items"]] == ["p0", "p1", "p2"]


def test_wrong_password_still_fails_after_restart(make_app):
    app1 = make_app()
    app1.user("pw_after")
    app1.close()
    app2 = make_app(db_path=app1.db_path)
    api = app2.client()
    assert_error(api.login("pw_after", "a different passphrase 12"), 401, "invalid_credentials")
    assert api.login("pw_after").status_code == 200


def test_password_change_survives_restart(make_app):
    app1 = make_app()
    a = app1.user("pw_change")
    new = "fresh passphrase for restart 9"
    r = a.put("/auth/password", {"current_password": DEFAULT_PASSWORD, "new_password": new})
    assert r.status_code == 200
    app1.close()
    app2 = make_app(db_path=app1.db_path)
    api = app2.client()
    assert_error(api.login("pw_change", DEFAULT_PASSWORD), 401, "invalid_credentials")
    api = app2.client()
    assert api.login("pw_change", new).status_code == 200


# ---------------------------------------------- storage error is never success

class _FailingCommit:
    """TEST-ONLY HELPER: wraps a sqlite3.Connection; COMMIT raises."""

    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql, *args):
        if sql == "COMMIT":
            raise sqlite3.OperationalError("disk I/O error (injected)")
        return self._conn.execute(sql, *args)

    def __getattr__(self, name):
        return getattr(self._conn, name)


@pytest.fixture
def failing_world(make_app):
    app = make_app()
    a = app.user("storage")
    prog = a.create_program("p", "1")
    coll = a.add_case(a.add_case(a.create_collection("c")["id"], 1, name="k1")["id"], 2,
                      name="k2")
    return app, a, prog, coll


STORAGE_OPS = {
    "create_program": lambda a, p, c: a.post("/programs", {"name": "new", "source": "1"}),
    "update_program": lambda a, p, c: a.put(f"/programs/{p['id']}",
                                            {"name": "p2", "source": "2"}, if_match='"1"'),
    "delete_program": lambda a, p, c: a.delete(f"/programs/{p['id']}", if_match='"1"'),
    "create_collection": lambda a, p, c: a.post("/collections", {"name": "new"}),
    "update_collection": lambda a, p, c: a.put(f"/collections/{c['id']}", {"name": "c2"},
                                               if_match='"3"'),
    "delete_collection": lambda a, p, c: a.delete(f"/collections/{c['id']}", if_match='"3"'),
    "add_case": lambda a, p, c: a.post(f"/collections/{c['id']}/cases",
                                       {"name": "k3", "source": "1", "expected": VALUE_42},
                                       if_match='"3"'),
    "update_case": lambda a, p, c: a.put(f"/collections/{c['id']}/cases/{c['cases'][0]['id']}",
                                         {"name": "k1b", "source": "9", "expected": VALUE_42},
                                         if_match='"3"'),
    "delete_case": lambda a, p, c: a.delete(
        f"/collections/{c['id']}/cases/{c['cases'][0]['id']}", if_match='"3"'),
    "change_password": lambda a, p, c: a.put(
        "/auth/password", {"current_password": DEFAULT_PASSWORD,
                           "new_password": "never committed phrase 55"}),
}


@pytest.mark.parametrize("op", list(STORAGE_OPS))
def test_commit_failure_is_500_and_leaves_the_old_state(failing_world, monkeypatch, op):
    app, a, prog, coll = failing_world
    before_rows = db_state(app.db_path)  # uses TEST-ONLY HELPER: direct SQL read
    before_views = (a.snapshot(f"/programs/{prog['id']}"),
                    a.snapshot(f"/collections/{coll['id']}"))
    real_connection = app.db.connection
    # uses TEST-ONLY HELPER: every connection the app uses now fails on COMMIT
    monkeypatch.setattr(app.db, "connection", lambda: _FailingCommit(real_connection()))
    r = STORAGE_OPS[op](a, prog, coll)
    monkeypatch.undo()

    assert_error(r, 500, "internal_error")
    assert "ETag" not in r.headers and "Location" not in r.headers
    assert not any(c.startswith(f"{SESSION_COOKIE}=") for c in r.headers.getlist("Set-Cookie"))
    assert db_state(app.db_path) == before_rows
    # The app recovered: same session, same data, writes work again.
    assert (a.snapshot(f"/programs/{prog['id']}"),
            a.snapshot(f"/collections/{coll['id']}")) == before_views
    assert a.post("/programs", {"name": "after", "source": "1"}).status_code == 201
    if op == "change_password":
        other = app.client()
        assert other.login("storage", DEFAULT_PASSWORD).status_code == 200


def test_register_commit_failure_is_500_and_creates_no_account(make_app, monkeypatch):
    app = make_app()
    api = app.client()
    api.bootstrap_csrf()
    real_connection = app.db.connection
    # uses TEST-ONLY HELPER: COMMIT raises
    monkeypatch.setattr(app.db, "connection", lambda: _FailingCommit(real_connection()))
    r = api.register("never_stored")
    monkeypatch.undo()
    assert_error(r, 500, "internal_error")
    assert db_state(app.db_path)["accounts"] == []
    assert_error(app.client().login("never_stored"), 401, "invalid_credentials")


# --------------------------------------------- concurrent same If-Match race

@pytest.fixture
def fast_switching():
    old = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)  # TEST-ONLY HELPER: force interleaving
    yield
    sys.setswitchinterval(old)


def _race(send_a, send_b):
    barrier = threading.Barrier(2)
    out = [None, None]
    errors = []

    def run(i, send):
        try:
            barrier.wait(timeout=10)
            out[i] = send()
        except BaseException as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(0, send_a)),
               threading.Thread(target=run, args=(1, send_b))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert not errors, errors
    return out


def test_same_if_match_from_two_browsers_exactly_one_wins(make_app, fast_switching):
    app = make_app()
    first = app.user("racer")
    second = app.client()
    assert second.login("racer").status_code == 200  # a second, independent session
    prog = first.create_program("race", "0")
    coll = first.create_collection("race")
    rounds = 15
    for i in range(rounds):
        rev = i + 1
        r1, r2 = _race(
            lambda: first.put(f"/programs/{prog['id']}", {"name": "race", "source": f"a{i}"},
                              if_match=etag(rev)),
            lambda: second.put(f"/programs/{prog['id']}", {"name": "race", "source": f"b{i}"},
                               if_match=etag(rev)),
        )
        statuses = sorted([r1.status_code, r2.status_code])
        assert statuses == [200, 409], (r1.get_data(), r2.get_data())
        loser = r1 if r1.status_code == 409 else r2
        assert_error(loser, 409, "revision_conflict")
        assert loser.get_json()["error"]["current_revision"] == rev + 1
        winner = r1 if r1.status_code == 200 else r2
        assert first.get(f"/programs/{prog['id']}").get_json()["program"] == \
            winner.get_json()["program"]
    for i in range(rounds):
        rev = i + 1
        r1, r2 = _race(
            lambda: first.post(f"/collections/{coll['id']}/cases",
                               {"name": f"a{i}", "source": "1", "expected": VALUE_42},
                               if_match=etag(rev)),
            lambda: second.post(f"/collections/{coll['id']}/cases",
                                {"name": f"b{i}", "source": "1", "expected": VALUE_42},
                                if_match=etag(rev)),
        )
        assert sorted([r1.status_code, r2.status_code]) == [201, 409]
    final = first.get(f"/collections/{coll['id']}").get_json()["collection"]
    assert final["revision"] == rounds + 1
    assert len(final["cases"]) == rounds  # one case per round, never two, never zero


# ------------------------------------------------ verifiers never disclosed

class _Recorder(Api):
    """Api that keeps every response (status, headers, body) it receives."""

    seen = None

    def request(self, *args, **kw):
        r = super().request(*args, **kw)
        if self.seen is not None:
            self.seen.append(r)
        return r


def test_no_response_in_a_full_workflow_contains_a_password_verifier(make_app, caplog):
    caplog.set_level(logging.DEBUG)
    app = make_app()
    seen = []

    def browser():
        api = _Recorder(app.app.test_client(), app.app)
        api.seen = seen
        return api

    a, b = browser(), browser()
    a.signup("scan_a")
    b.signup("scan_b")
    a.register("scan_a")                      # duplicate registration
    browser().login("scan_a", "wrong passphrase entirely 1")  # failed sign-in
    a.get("/auth/me")
    a.get("/auth/csrf")
    for i in range(3):
        a.create_program(f"p{i}", "1 + 2")
    pages = a.get("/programs", query={"limit": "2"}).get_json()
    a.get("/programs", query={"cursor": pages["next_cursor"]})
    pid = pages["items"][0]["id"]
    a.get(f"/programs/{pid}")
    a.put(f"/programs/{pid}", {"name": "p0", "source": "2"}, if_match='"1"')
    a.put(f"/programs/{pid}", {"name": "p0", "source": "2"}, if_match='"1"')  # stale
    coll = a.create_collection("c")
    coll = a.add_case(coll["id"], 1, name="k")
    a.put(f"/collections/{coll['id']}/cases/{coll['cases'][0]['id']}",
          {"name": "k", "source": "6 * 7", "expected": VALUE_42}, if_match='"2"')
    a.get("/collections")
    a.get(f"/collections/{coll['id']}")
    b.get(f"/collections/{coll['id']}")           # foreign 404
    a.post("/programs", {"name": "bad", "source": "1", "owner_id": "x"})  # 400
    a.delete(f"/collections/{coll['id']}/cases/{coll['cases'][0]['id']}", if_match='"3"')
    a.delete(f"/collections/{coll['id']}", if_match='"4"')
    a.delete(f"/programs/{pid}", if_match='"2"')
    r = a.put("/auth/password", {"current_password": DEFAULT_PASSWORD,
                                 "new_password": "rotated passphrase value 31"})
    a.csrf_token = r.get_json()["csrf_token"]
    a.put("/auth/password", {"current_password": "wrong wrong wrong wrong",
                             "new_password": "rotated passphrase value 32"})
    a.logout()
    a.get("/auth/me")                              # 401 after sign-out
    assert len(seen) > 30

    # uses TEST-ONLY HELPER: direct SQL read of the stored verifiers
    verifiers = [row[3] for row in db_state(app.db_path)["accounts"]]
    assert len(verifiers) == 2 and all(v.startswith("$argon2") for v in verifiers)
    for r in seen:
        blob = r.get_data() + "\n".join(f"{k}: {v}" for k, v in r.headers.items()).encode()
        assert b"$argon2" not in blob, (r.status_code, blob[:200])
        assert b"\"verifier\"" not in blob  # no verifier field in any JSON body
        for v in verifiers:
            assert v.encode() not in blob
            assert v.split("$")[-1].encode() not in blob  # the raw hash part
    assert "$argon2" not in caplog.text
