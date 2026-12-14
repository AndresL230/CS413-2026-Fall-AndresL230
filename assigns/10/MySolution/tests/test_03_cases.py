"""Add, update, delete, and ordered retrieval of test cases.

Spec coverage (Assign10.md, "Automated tests must ... cover"): item 8,
"Assign09 validation, duplicate names, revisions, stale conflicts,
pagination, atomicity, and case snapshots remain correct per account".
Every request runs as a signed-in account (the `api` fixture is alice)
through the real session, Origin, and CSRF checks and a real SQLite database.

uses TEST-ONLY HELPER: TickClock (installed by conftest.TestApp), so
"updated_at increased" assertions cannot flake within one millisecond.
"""

from conftest import SYNTAX_ERROR, TYPE_ERROR, VALUE_42, assert_error, etag

CASE_FIELDS = {"id", "name", "source", "expected", "description"}


def _names(collection):
    return [c["name"] for c in collection["cases"]]


def test_add_case_returns_201_collection_and_bumps_revision(api):
    c = api.create_collection()
    r = api.post(f"/collections/{c['id']}/cases",
                 {"name": " answer ", "source": "20 + 22", "expected": VALUE_42},
                 if_match='"1"')
    assert r.status_code == 201
    assert set(r.get_json()) == {"collection"}
    u = r.get_json()["collection"]
    assert r.headers["ETag"] == '"2"' and u["revision"] == 2
    assert u["updated_at"] > c["updated_at"] and u["created_at"] == c["created_at"]
    (case,) = u["cases"]
    assert set(case) == CASE_FIELDS
    assert case["name"] == "answer"
    assert case["source"] == "20 + 22"
    assert case["expected"] == VALUE_42
    assert case["description"] == ""


def test_add_case_appends_at_end_in_order(api):
    c = api.create_collection()
    for i, name in enumerate(["first", "second", "third"], start=1):
        c = api.add_case(c["id"], i, name=name)
    assert _names(c) == ["first", "second", "third"]
    assert c["revision"] == 4


def test_add_case_accepts_all_three_expected_shapes(api):
    c = api.create_collection()
    c = api.add_case(c["id"], 1, name="v", expected=VALUE_42)
    c = api.add_case(c["id"], 2, name="s", source="if then", expected=SYNTAX_ERROR)
    c = api.add_case(c["id"], 3, name="t", source="1 + true", expected=TYPE_ERROR)
    assert [x["expected"] for x in c["cases"]] == [VALUE_42, SYNTAX_ERROR, TYPE_ERROR]


def test_add_case_accepts_empty_expected_value_string(api):
    c = api.create_collection()
    c = api.add_case(c["id"], 1, expected={"kind": "value", "value": ""})
    assert c["cases"][0]["expected"] == {"kind": "value", "value": ""}


def test_case_ids_are_unique_within_collection(api):
    c = api.create_collection()
    for i in range(1, 11):
        c = api.add_case(c["id"], i, name=f"c{i}")
    ids = [x["id"] for x in c["cases"]]
    assert len(set(ids)) == 10 and all(isinstance(i, str) and i for i in ids)


def test_get_collection_returns_cases_in_stored_order(api):
    c = api.create_collection()
    for i, name in enumerate(["b", "a", "c"], start=1):
        c = api.add_case(c["id"], i, name=name)
    got = api.get(f"/collections/{c['id']}").get_json()["collection"]
    assert _names(got) == ["b", "a", "c"]  # insertion order, not sorted
    assert got == c


def test_update_case_in_place_keeps_id_and_position(api):
    c = api.create_collection()
    for i, name in enumerate(["one", "two", "three"], start=1):
        c = api.add_case(c["id"], i, name=name)
    middle = c["cases"][1]
    r = api.put(f"/collections/{c['id']}/cases/{middle['id']}",
                {"name": "TWO", "source": "1 + true", "expected": TYPE_ERROR,
                 "description": "now a type error"},
                if_match=etag(4))
    assert r.status_code == 200 and r.headers["ETag"] == '"5"'
    u = r.get_json()["collection"]
    assert _names(u) == ["one", "TWO", "three"]
    assert u["cases"][1] == {"id": middle["id"], "name": "TWO", "source": "1 + true",
                             "expected": TYPE_ERROR, "description": "now a type error"}
    assert u["cases"][0] == c["cases"][0] and u["cases"][2] == c["cases"][2]
    assert u["revision"] == 5


def test_update_case_keeping_its_own_name_is_allowed(api):
    c = api.create_collection()
    c = api.add_case(c["id"], 1, name="same")
    r = api.put(f"/collections/{c['id']}/cases/{c['cases'][0]['id']}",
                {"name": "same", "source": "6 * 7", "expected": VALUE_42}, if_match='"2"')
    assert r.status_code == 200


def test_delete_case_returns_200_collection_and_keeps_order(api):
    c = api.create_collection()
    for i, name in enumerate(["a", "b", "c", "d"], start=1):
        c = api.add_case(c["id"], i, name=name)
    target = c["cases"][1]
    r = api.delete(f"/collections/{c['id']}/cases/{target['id']}", if_match=etag(5))
    assert r.status_code == 200
    assert r.headers["ETag"] == '"6"'
    u = r.get_json()["collection"]
    assert _names(u) == ["a", "c", "d"] and u["revision"] == 6
    assert api.get(f"/collections/{c['id']}").get_json()["collection"] == u


def test_deleted_case_cannot_be_updated_or_deleted_again(api):
    c = api.create_collection()
    c = api.add_case(c["id"], 1)
    case_id = c["cases"][0]["id"]
    api.delete(f"/collections/{c['id']}/cases/{case_id}", if_match='"2"')
    assert_error(api.delete(f"/collections/{c['id']}/cases/{case_id}", if_match='"3"'),
                 404, "record_not_found")
    assert_error(api.put(f"/collections/{c['id']}/cases/{case_id}",
                         {"name": "x", "source": "1", "expected": VALUE_42}, if_match='"3"'),
                 404, "record_not_found")


def test_case_of_another_collection_is_not_found(api):
    a = api.add_case(api.create_collection(name="a")["id"], 1)
    b = api.create_collection(name="b")
    other_case = a["cases"][0]["id"]
    assert_error(api.delete(f"/collections/{b['id']}/cases/{other_case}", if_match='"1"'),
                 404, "record_not_found")


def test_case_routes_on_missing_collection_return_404(api):
    body = {"name": "x", "source": "1", "expected": VALUE_42}
    assert_error(api.post("/collections/nope/cases", body, if_match='"1"'), 404, "record_not_found")
    assert_error(api.put("/collections/nope/cases/x", body, if_match='"1"'), 404, "record_not_found")
    assert_error(api.delete("/collections/nope/cases/x", if_match='"1"'), 404, "record_not_found")


def test_get_on_case_collection_route_is_405(api):
    c = api.create_collection()
    assert_error(api.get(f"/collections/{c['id']}/cases"), 405, "method_not_allowed")
