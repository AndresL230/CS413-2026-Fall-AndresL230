"""Deleting a collection removes its cases; deleting a program leaves test
case snapshots unchanged.

Spec coverage (Assign10.md, "Automated tests must ... cover"): item 8,
"Assign09 validation, duplicate names, revisions, stale conflicts,
pagination, atomicity, and case snapshots remain correct per account".
Every request runs as a signed-in account (the `api` fixture is alice)
through the real session, Origin, and CSRF checks and a real SQLite database.
"Case snapshots" here means a case stores its own copy of the source: later
changes to, or deletion of, the program it was copied from never touch it.
"""

from conftest import TYPE_ERROR, VALUE_42, assert_error


def test_deleting_collection_removes_it_and_its_cases(api):
    c = api.create_collection(name="doomed")
    c = api.add_case(c["id"], 1, name="a")
    c = api.add_case(c["id"], 2, name="b")
    case_ids = [x["id"] for x in c["cases"]]
    assert api.delete(f"/collections/{c['id']}", if_match='"3"').status_code == 204

    assert_error(api.get(f"/collections/{c['id']}"), 404, "record_not_found")
    for case_id in case_ids:
        assert_error(api.put(f"/collections/{c['id']}/cases/{case_id}",
                             {"name": "a", "source": "1", "expected": VALUE_42},
                             if_match='"3"'), 404, "record_not_found")
        assert_error(api.delete(f"/collections/{c['id']}/cases/{case_id}", if_match='"3"'),
                     404, "record_not_found")
    assert api.get("/collections").get_json()["items"] == []


def test_deleting_collection_does_not_touch_other_collections(api):
    keep = api.add_case(api.create_collection(name="keep")["id"], 1, name="a")
    gone = api.add_case(api.create_collection(name="gone")["id"], 1, name="a")
    api.delete(f"/collections/{gone['id']}", if_match='"2"')
    assert api.get(f"/collections/{keep['id']}").get_json()["collection"] == keep
    assert api.get("/collections").get_json()["items"] == [keep]


def test_deleted_collection_cases_no_longer_count_toward_total_capacity(make_api):
    api = make_api(limits={"MAX_CASES_TOTAL": 2})
    a = api.create_collection(name="a")
    a = api.add_case(a["id"], 1, name="1")
    a = api.add_case(a["id"], 2, name="2")
    api.delete(f"/collections/{a['id']}", if_match='"3"')
    b = api.create_collection(name="b")
    api.add_case(b["id"], 1, name="1")  # asserts 201


def test_deleted_collection_name_can_be_reused_and_starts_empty(api):
    c = api.add_case(api.create_collection(name="again")["id"], 1)
    api.delete(f"/collections/{c['id']}", if_match='"2"')
    new = api.create_collection(name="again")
    assert new["id"] != c["id"] and new["cases"] == [] and new["revision"] == 1


def test_updating_and_deleting_program_leaves_case_snapshots_unchanged(api):
    source = "let fact : sint -> sint = fix fact(n: sint): sint => " \
             "if n <= 1 then 1 else n * fact(n - 1) in fact(6) end"
    prog = api.create_program(name="fact", source=source)

    # the studio copies the program's source into a test case
    c = api.create_collection(name="from program")
    c = api.add_case(c["id"], 1, name="fact 6", source=prog["source"],
                     expected={"kind": "value", "value": "720"})
    c = api.add_case(c["id"], 2, name="bad", source="1 + true", expected=TYPE_ERROR)
    before = api.snapshot(f"/collections/{c['id']}")

    r = api.put(f"/programs/{prog['id']}", {"name": "fact", "source": "fact(0)"},
                if_match='"1"')
    assert r.status_code == 200
    assert api.snapshot(f"/collections/{c['id']}") == before

    assert api.delete(f"/programs/{prog['id']}", if_match='"2"').status_code == 204
    after = api.snapshot(f"/collections/{c['id']}")
    assert after == before
    assert after[2]["collection"]["cases"][0]["source"] == source


def test_deleting_program_with_same_name_as_case_does_not_affect_case(api):
    prog = api.create_program(name="shared", source="1")
    c = api.add_case(api.create_collection()["id"], 1, name="shared", source="1")
    api.delete(f"/programs/{prog['id']}", if_match='"1"')
    assert api.get(f"/collections/{c['id']}").get_json()["collection"] == c
