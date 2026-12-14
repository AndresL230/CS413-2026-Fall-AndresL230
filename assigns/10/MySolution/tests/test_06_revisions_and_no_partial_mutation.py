"""Revision increments, stale update/delete conflicts, no partial mutation
after failed operations, and per-account capacity limits.

Spec coverage (Assign10.md, "Automated tests must ... cover"): item 8,
"Assign09 validation, duplicate names, revisions, stale conflicts,
pagination, atomicity, and case snapshots remain correct per account".
Every request runs as a signed-in account (the `api` fixture is alice)
through the real session, Origin, and CSRF checks and a real SQLite database.

uses TEST-ONLY HELPER: TickClock (installed by conftest.TestApp), so
"updated_at increased" assertions cannot flake within one millisecond.

Every "unchanged" test GETs the record before and after the failing request
and compares status, ETag, and the whole JSON body (so revision and
updated_at are included).
"""

import pytest

from conftest import TYPE_ERROR, VALUE_42, assert_error, etag

# ------------------------------------------------------------- increments


def test_program_revision_increments_by_one_per_update(api):
    p = api.create_program()
    for rev in range(1, 6):
        r = api.put(f"/programs/{p['id']}", {"name": "prog", "source": f"{rev} + 0"},
                    if_match=etag(rev))
        assert r.status_code == 200
        assert r.get_json()["program"]["revision"] == rev + 1
        assert r.headers["ETag"] == etag(rev + 1)


def test_every_case_mutation_increments_collection_revision_once(api):
    c = api.create_collection()
    c = api.add_case(c["id"], 1, name="a")
    assert c["revision"] == 2
    case_id = c["cases"][0]["id"]
    r = api.put(f"/collections/{c['id']}/cases/{case_id}",
                {"name": "a", "source": "6 * 7", "expected": VALUE_42}, if_match='"2"')
    assert r.get_json()["collection"]["revision"] == 3
    r = api.delete(f"/collections/{c['id']}/cases/{case_id}", if_match='"3"')
    assert r.get_json()["collection"]["revision"] == 4
    r = api.put(f"/collections/{c['id']}", {"name": "coll"}, if_match='"4"')
    assert r.get_json()["collection"]["revision"] == 5
    assert api.get(f"/collections/{c['id']}").headers["ETag"] == '"5"'


def test_updated_at_changes_and_created_at_does_not(api):
    c = api.create_collection()
    after = api.add_case(c["id"], 1)
    assert after["created_at"] == c["created_at"]
    assert after["updated_at"] > c["updated_at"]


# ------------------------------------------------------- stale conflicts

def test_stale_program_put_returns_409_with_current_revision_and_etag(api):
    p = api.create_program()
    api.put(f"/programs/{p['id']}", {"name": "prog", "source": "2"}, if_match='"1"')
    r = api.put(f"/programs/{p['id']}", {"name": "prog", "source": "3"}, if_match='"1"')
    err = assert_error(r, 409, "revision_conflict")
    assert err["current_revision"] == 2
    assert r.headers["ETag"] == '"2"'


def test_future_revision_in_if_match_is_also_a_conflict(api):
    p = api.create_program()
    err = assert_error(api.put(f"/programs/{p['id']}", {"name": "p", "source": "1"},
                               if_match='"99"'), 409, "revision_conflict")
    assert err["current_revision"] == 1


def test_stale_program_delete_returns_409_and_keeps_record(api):
    p = api.create_program()
    api.put(f"/programs/{p['id']}", {"name": "prog", "source": "2"}, if_match='"1"')
    before = api.snapshot(f"/programs/{p['id']}")
    err = assert_error(api.delete(f"/programs/{p['id']}", if_match='"1"'), 409,
                       "revision_conflict")
    assert err["current_revision"] == 2
    assert api.snapshot(f"/programs/{p['id']}") == before


def test_stale_collection_put_and_delete_return_409(api):
    c = api.add_case(api.create_collection()["id"], 1)  # revision 2
    assert_error(api.put(f"/collections/{c['id']}", {"name": "x"}, if_match='"1"'),
                 409, "revision_conflict")
    assert_error(api.delete(f"/collections/{c['id']}", if_match='"1"'), 409,
                 "revision_conflict")


def test_stale_case_add_update_delete_return_409(api):
    c = api.add_case(api.create_collection()["id"], 1)  # revision 2
    case_id = c["cases"][0]["id"]
    body = {"name": "n", "source": "1", "expected": VALUE_42}
    for r in (api.post(f"/collections/{c['id']}/cases", body, if_match='"1"'),
              api.put(f"/collections/{c['id']}/cases/{case_id}", body, if_match='"1"'),
              api.delete(f"/collections/{c['id']}/cases/{case_id}", if_match='"1"')):
        assert assert_error(r, 409, "revision_conflict")["current_revision"] == 2


# ----------------------------------------------------- precondition order

def test_missing_record_is_404_even_without_if_match(api):
    assert_error(api.put("/programs/nope", {"name": "p", "source": "1"}), 404,
                 "record_not_found")
    assert_error(api.delete("/collections/nope"), 404, "record_not_found")
    assert_error(api.post("/collections/nope/cases",
                          {"name": "n", "source": "1", "expected": VALUE_42}),
                 404, "record_not_found")


def test_missing_record_is_404_even_with_malformed_if_match(api):
    assert_error(api.delete("/programs/nope", if_match="garbage"), 404, "record_not_found")


def test_missing_case_is_404_even_without_if_match(api):
    c = api.create_collection()
    assert_error(api.delete(f"/collections/{c['id']}/cases/nope"), 404, "record_not_found")


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
def test_existing_program_without_if_match_returns_428(api, method):
    p = api.create_program()
    body = {"name": "p", "source": "1"} if method == "PUT" else None
    assert_error(api.request(method, f"/programs/{p['id']}", body), 428,
                 "precondition_required")


def test_existing_collection_and_case_routes_without_if_match_return_428(api):
    c = api.add_case(api.create_collection()["id"], 1)
    case_id = c["cases"][0]["id"]
    body = {"name": "n", "source": "1", "expected": VALUE_42}
    for r in (api.put(f"/collections/{c['id']}", {"name": "x"}),
              api.delete(f"/collections/{c['id']}"),
              api.post(f"/collections/{c['id']}/cases", body),
              api.put(f"/collections/{c['id']}/cases/{case_id}", body),
              api.delete(f"/collections/{c['id']}/cases/{case_id}")):
        assert_error(r, 428, "precondition_required")


def test_stale_if_match_with_invalid_body_reports_conflict_first(api):
    p = api.create_program()
    api.put(f"/programs/{p['id']}", {"name": "p", "source": "2"}, if_match='"1"')
    assert_error(api.put(f"/programs/{p['id']}", {"name": ""}, if_match='"1"'), 409,
                 "revision_conflict")


def test_if_match_on_create_is_ignored(api):
    r = api.post("/programs", {"name": "p", "source": "1"}, if_match='"42"')
    assert r.status_code == 201 and r.get_json()["program"]["revision"] == 1


# ------------------------------------------------- no partial mutation

@pytest.fixture
def prog(api):
    """A program at revision 2 next to a sibling named 'other'."""
    api.create_program(name="other")
    p = api.create_program(name="target", source="1", description="orig")
    api.put(f"/programs/{p['id']}", {"name": "target", "source": "2", "description": "orig"},
            if_match='"1"')
    return f"/programs/{p['id']}"


@pytest.mark.parametrize("label,body,if_match,status,code", [
    ("stale revision", {"name": "changed", "source": "9"}, '"1"', 409, "revision_conflict"),
    ("duplicate name", {"name": "other", "source": "9"}, '"2"', 409, "duplicate_name"),
    ("blank name", {"name": " ", "source": "9"}, '"2"', 400, "invalid_request"),
    ("unknown field", {"name": "changed", "source": "9", "x": 1}, '"2"', 400,
     "invalid_request"),
    ("oversized source", {"name": "changed", "source": "9" * 32769}, '"2"', 400,
     "invalid_request"),
    ("wrong type", {"name": "changed", "source": 9}, '"2"', 400, "invalid_request"),
    ("missing If-Match", {"name": "changed", "source": "9"}, None, 428,
     "precondition_required"),
    ("malformed If-Match", {"name": "changed", "source": "9"}, "2", 400, "invalid_request"),
])
def test_failed_program_put_leaves_record_unchanged(api, prog, label, body, if_match,
                                                     status, code):
    before = api.snapshot(prog)
    assert_error(api.put(prog, body, if_match=if_match), status, code)
    assert api.snapshot(prog) == before, label


def test_failed_program_delete_leaves_record_unchanged(api, prog):
    before = api.snapshot(prog)
    assert_error(api.delete(prog, if_match='"1"'), 409, "revision_conflict")
    assert_error(api.delete(prog), 428, "precondition_required")
    assert api.snapshot(prog) == before


@pytest.fixture
def coll(api):
    """A collection at revision 3 with cases 'a', 'b', next to collection 'other'."""
    api.create_collection(name="other")
    c = api.create_collection(name="target", description="orig")
    c = api.add_case(c["id"], 1, name="a")
    c = api.add_case(c["id"], 2, name="b", source="1 + true", expected=TYPE_ERROR)
    return c


@pytest.mark.parametrize("label,body,if_match,status,code", [
    ("stale revision", {"name": "changed"}, '"2"', 409, "revision_conflict"),
    ("duplicate name", {"name": "other"}, '"3"', 409, "duplicate_name"),
    ("cases field", {"name": "changed", "cases": []}, '"3"', 400, "invalid_request"),
    ("oversized description", {"name": "changed", "description": "d" * 2001}, '"3"', 400,
     "invalid_request"),
])
def test_failed_collection_put_leaves_collection_unchanged(api, coll, label, body, if_match,
                                                           status, code):
    path = f"/collections/{coll['id']}"
    before = api.snapshot(path)
    assert_error(api.put(path, body, if_match=if_match), status, code)
    assert api.snapshot(path) == before, label


@pytest.mark.parametrize("label,body,if_match,status,code", [
    ("stale revision", {"name": "c", "source": "1", "expected": VALUE_42}, '"2"', 409,
     "revision_conflict"),
    ("duplicate case name", {"name": "a", "source": "1", "expected": VALUE_42}, '"3"', 409,
     "duplicate_name"),
    ("bad expected", {"name": "c", "source": "1", "expected": {"kind": "error",
                                                              "category": "runtime"}},
     '"3"', 400, "invalid_request"),
    ("unknown field in expected", {"name": "c", "source": "1",
                                   "expected": {**VALUE_42, "type": "sint"}},
     '"3"', 400, "invalid_request"),
    ("blank source", {"name": "c", "source": "  ", "expected": VALUE_42}, '"3"', 400,
     "invalid_request"),
])
def test_failed_case_add_leaves_collection_unchanged(api, coll, label, body, if_match,
                                                     status, code):
    path = f"/collections/{coll['id']}"
    before = api.snapshot(path)
    assert_error(api.post(f"{path}/cases", body, if_match=if_match), status, code)
    assert api.snapshot(path) == before, label


def test_failed_case_update_and_delete_leave_collection_unchanged(api, coll):
    path = f"/collections/{coll['id']}"
    a, b = coll["cases"]
    before = api.snapshot(path)
    assert_error(api.put(f"{path}/cases/{b['id']}",
                         {"name": "a", "source": "1", "expected": VALUE_42}, if_match='"3"'),
                 409, "duplicate_name")
    assert_error(api.put(f"{path}/cases/{b['id']}",
                         {"name": "b", "source": "1", "expected": "x"}, if_match='"3"'),
                 400, "invalid_request")
    assert_error(api.delete(f"{path}/cases/{a['id']}", if_match='"2"'), 409,
                 "revision_conflict")
    assert_error(api.delete(f"{path}/cases/nope", if_match='"3"'), 404, "record_not_found")
    assert api.snapshot(path) == before


# ------------------------------------------------------------ capacity

LIMITS = {"MAX_PROGRAMS": 2, "MAX_COLLECTIONS": 2, "MAX_CASES_PER_COLLECTION": 2,
          "MAX_CASES_TOTAL": 3}


def test_program_capacity_returns_409_and_creates_nothing(make_api):
    api = make_api(limits=LIMITS)
    api.create_program(name="a")
    api.create_program(name="b")
    before = api.get("/programs").get_json()
    err = assert_error(api.post("/programs", {"name": "c", "source": "1"}), 409,
                       "capacity_limit")
    assert err["details"] == {"resource": "programs", "max": 2}
    assert api.get("/programs").get_json() == before


def test_program_capacity_frees_up_after_delete(make_api):
    api = make_api(limits=LIMITS)
    a = api.create_program(name="a")
    api.create_program(name="b")
    api.delete(f"/programs/{a['id']}", if_match='"1"')
    api.create_program(name="c")  # asserts 201


def test_collection_capacity_returns_409(make_api):
    api = make_api(limits=LIMITS)
    api.create_collection(name="a")
    api.create_collection(name="b")
    err = assert_error(api.post("/collections", {"name": "c"}), 409, "capacity_limit")
    assert err["details"] == {"resource": "collections", "max": 2}


def test_cases_per_collection_capacity_leaves_collection_unchanged(make_api):
    api = make_api(limits=LIMITS)
    c = api.create_collection()
    c = api.add_case(c["id"], 1, name="one")
    c = api.add_case(c["id"], 2, name="two")
    path = f"/collections/{c['id']}"
    before = api.snapshot(path)
    err = assert_error(api.post(f"{path}/cases",
                                {"name": "three", "source": "1", "expected": VALUE_42},
                                if_match='"3"'), 409, "capacity_limit")
    assert err["details"] == {"resource": "cases_in_collection", "max": 2}
    assert api.snapshot(path) == before


def test_total_cases_capacity_leaves_collection_unchanged(make_api):
    api = make_api(limits=LIMITS)
    a = api.create_collection(name="a")
    a = api.add_case(a["id"], 1, name="1")
    a = api.add_case(a["id"], 2, name="2")
    b = api.create_collection(name="b")
    b = api.add_case(b["id"], 1, name="3")
    path = f"/collections/{b['id']}"
    before = api.snapshot(path)
    err = assert_error(api.post(f"{path}/cases",
                                {"name": "4", "source": "1", "expected": VALUE_42},
                                if_match='"2"'), 409, "capacity_limit")
    assert err["details"] == {"resource": "cases_total", "max": 3}
    assert api.snapshot(path) == before


def test_capacity_is_counted_per_account(make_app):
    # API.md §14, §17: one account's records never count toward another's limits.
    test_app = make_app(limits=LIMITS)
    alice, bob = test_app.user("alice"), test_app.user("bob")
    alice.create_program(name="a")
    alice.create_program(name="b")
    first = alice.create_collection(name="a")
    other = alice.create_collection(name="b")
    alice.add_case(first["id"], 1, name="1")
    alice.add_case(first["id"], 2, name="2")
    alice.add_case(other["id"], 1, name="3")  # alice now holds 3 cases: cases_total is full
    assert_error(alice.post("/programs", {"name": "c", "source": "1"}), 409, "capacity_limit")
    assert_error(alice.post("/collections", {"name": "c"}), 409, "capacity_limit")
    err = assert_error(alice.post(f"/collections/{other['id']}/cases",
                                  {"name": "4", "source": "1", "expected": VALUE_42},
                                  if_match='"2"'), 409, "capacity_limit")
    assert err["details"] == {"resource": "cases_total", "max": 3}

    # bob gets the full allowance, including the names alice used
    for name in ("a", "b"):
        bob.create_program(name=name)
    c = bob.create_collection(name="a")
    c = bob.add_case(c["id"], 1, name="1")
    c = bob.add_case(c["id"], 2, name="2")
    d = bob.add_case(bob.create_collection(name="b")["id"], 1, name="3")
    assert len(c["cases"]) + len(d["cases"]) == 3
    # and once bob is full, his own limit applies to him
    assert_error(bob.post("/programs", {"name": "c", "source": "1"}), 409, "capacity_limit")


def test_duplicate_name_is_reported_before_capacity(make_api):
    api = make_api(limits=LIMITS)
    api.create_program(name="a")
    api.create_program(name="b")
    assert_error(api.post("/programs", {"name": "a", "source": "1"}), 409, "duplicate_name")
