"""Duplicate names, unknown record IDs, page/cursor boundaries, list snapshots.

Spec coverage (Assign10.md, "Automated tests must ... cover"): item 8,
"Assign09 validation, duplicate names, revisions, stale conflicts,
pagination, atomicity, and case snapshots remain correct per account".
Every request runs as a signed-in account (the `api` fixture is alice)
through the real session, Origin, and CSRF checks and a real SQLite database.

Duplicate-name tests also check that the uniqueness scope is the account:
another user (bob, on the same app and database) may use the same name.
Cross-account isolation of records, lists, and cursors is covered in the
ownership tests, not here.

The cursor-expiry tests use TEST-ONLY HELPER: FakeMonotonic as the snapshot
clock (marked on each test).
"""

import pytest

from conftest import FakeMonotonic, VALUE_42, assert_error

# ------------------------------------------------------------ duplicate names


def test_duplicate_program_name_returns_409(test_app, api):
    api.create_program(name="fact")
    assert_error(api.post("/programs", {"name": "fact", "source": "1"}), 409, "duplicate_name")
    # uniqueness is per account: another user may use the same name
    bob = test_app.user("bob")
    assert bob.create_program(name="fact")["name"] == "fact"
    assert_error(bob.post("/programs", {"name": "fact", "source": "1"}), 409, "duplicate_name")


def test_duplicate_program_name_detected_after_trimming(api):
    api.create_program(name="fact")
    assert_error(api.post("/programs", {"name": "  fact\t", "source": "1"}), 409,
                 "duplicate_name")


def test_names_are_case_sensitive(api):
    api.create_program(name="fact")
    assert api.post("/programs", {"name": "Fact", "source": "1"}).status_code == 201


def test_duplicate_collection_name_returns_409(test_app, api):
    api.create_collection(name="suite")
    assert_error(api.post("/collections", {"name": " suite "}), 409, "duplicate_name")
    # uniqueness is per account: another user may use the same name
    bob = test_app.user("bob")
    assert bob.create_collection(name="suite")["name"] == "suite"
    assert_error(bob.post("/collections", {"name": "suite"}), 409, "duplicate_name")


def test_program_and_collection_may_share_a_name(api):
    api.create_program(name="shared")
    assert api.post("/collections", {"name": "shared"}).status_code == 201


def test_duplicate_case_name_within_collection_returns_409(api):
    c = api.add_case(api.create_collection()["id"], 1, name="answer")
    r = api.post(f"/collections/{c['id']}/cases",
                 {"name": " answer ", "source": "1", "expected": VALUE_42}, if_match='"2"')
    assert_error(r, 409, "duplicate_name")


def test_same_case_name_allowed_in_different_collections(api):
    api.add_case(api.create_collection(name="a")["id"], 1, name="answer")
    api.add_case(api.create_collection(name="b")["id"], 1, name="answer")  # asserts 201


def test_rename_program_onto_another_name_returns_409(test_app, api):
    api.create_program(name="one")
    two = api.create_program(name="two")
    assert_error(api.put(f"/programs/{two['id']}", {"name": "one", "source": "1"},
                         if_match='"1"'), 409, "duplicate_name")
    # a name held only by another account does not block a rename
    test_app.user("bob").create_program(name="three")
    r = api.put(f"/programs/{two['id']}", {"name": "three", "source": "1"}, if_match='"1"')
    assert r.status_code == 200 and r.get_json()["program"]["name"] == "three"


def test_rename_collection_onto_another_name_returns_409(api):
    api.create_collection(name="one")
    two = api.create_collection(name="two")
    assert_error(api.put(f"/collections/{two['id']}", {"name": "one"}, if_match='"1"'),
                 409, "duplicate_name")


def test_rename_case_onto_sibling_name_returns_409(api):
    c = api.create_collection()
    c = api.add_case(c["id"], 1, name="one")
    c = api.add_case(c["id"], 2, name="two")
    r = api.put(f"/collections/{c['id']}/cases/{c['cases'][1]['id']}",
                {"name": "one", "source": "1", "expected": VALUE_42}, if_match='"3"')
    assert_error(r, 409, "duplicate_name")


# ---------------------------------------------------------- unknown record IDs

UNKNOWN_IDS = ["doesnotexist", "prg_0000000000000000", "col_0000000000000000", "123",
               "x" * 300, "%20"]


@pytest.mark.parametrize("record_id", UNKNOWN_IDS)
def test_unknown_program_id_returns_404_for_every_method(api, record_id):
    assert_error(api.get(f"/programs/{record_id}"), 404, "record_not_found")
    assert_error(api.put(f"/programs/{record_id}", {"name": "p", "source": "1"},
                         if_match='"1"'), 404, "record_not_found")
    assert_error(api.delete(f"/programs/{record_id}", if_match='"1"'), 404, "record_not_found")


@pytest.mark.parametrize("record_id", UNKNOWN_IDS)
def test_unknown_collection_id_returns_404_for_every_method(api, record_id):
    assert_error(api.get(f"/collections/{record_id}"), 404, "record_not_found")
    assert_error(api.put(f"/collections/{record_id}", {"name": "c"}, if_match='"1"'),
                 404, "record_not_found")
    assert_error(api.delete(f"/collections/{record_id}", if_match='"1"'), 404,
                 "record_not_found")


def test_unknown_case_id_in_existing_collection_returns_404(api):
    c = api.add_case(api.create_collection()["id"], 1)
    body = {"name": "x", "source": "1", "expected": VALUE_42}
    assert_error(api.put(f"/collections/{c['id']}/cases/doesnotexist", body, if_match='"2"'),
                 404, "record_not_found")
    assert_error(api.delete(f"/collections/{c['id']}/cases/doesnotexist", if_match='"2"'),
                 404, "record_not_found")


# -------------------------------------------------------- pages and cursors

def _page(api, path="/programs", **query):
    r = api.get(path, query)
    assert r.status_code == 200, r.get_json()
    body = r.get_json()
    assert set(body) == {"items", "next_cursor"}
    return [i["name"] for i in body["items"]], body["next_cursor"]


def _make_programs(api, n):
    return [api.create_program(name=f"p{i:02d}", source=str(i)) for i in range(n)]


def test_default_page_size_is_50(api):
    _make_programs(api, 51)
    names, cursor = _page(api)
    assert len(names) == 50 and cursor is not None
    names, cursor = _page(api, cursor=cursor)
    assert names == ["p50"] and cursor is None


def test_exactly_limit_items_gives_single_page_with_null_cursor(api):
    _make_programs(api, 3)
    names, cursor = _page(api, limit=3)
    assert names == ["p00", "p01", "p02"] and cursor is None


def test_limit_plus_one_items_gives_second_page_of_one(api):
    _make_programs(api, 4)
    names, cursor = _page(api, limit=3)
    assert names == ["p00", "p01", "p02"] and cursor is not None
    names, cursor = _page(api, limit=3, cursor=cursor)
    assert names == ["p03"] and cursor is None


def test_limit_1_walks_every_item_in_order_without_gaps_or_repeats(api):
    _make_programs(api, 7)
    seen, cursor = _page(api, limit=1)
    while cursor is not None:
        names, cursor = _page(api, limit=1, cursor=cursor)
        assert len(names) == 1
        seen += names
    assert seen == [f"p{i:02d}" for i in range(7)]


def test_limit_100_is_maximum_page(api):
    _make_programs(api, 101)
    names, cursor = _page(api, limit=100)
    assert len(names) == 100 and cursor is not None


def test_limit_may_change_between_pages(api):
    _make_programs(api, 6)
    names, cursor = _page(api, limit=1)
    names, cursor = _page(api, limit=4, cursor=cursor)
    assert names == ["p01", "p02", "p03", "p04"]
    names, cursor = _page(api, limit=4, cursor=cursor)
    assert names == ["p05"] and cursor is None


def test_reusing_a_cursor_returns_the_same_page(api):
    _make_programs(api, 5)
    _, cursor = _page(api, limit=2)
    first = api.get("/programs", {"limit": 2, "cursor": cursor}).get_json()
    second = api.get("/programs", {"limit": 2, "cursor": cursor}).get_json()
    assert first == second


def test_snapshot_excludes_records_created_after_first_page(api):
    _make_programs(api, 3)
    _, cursor = _page(api, limit=2)
    api.create_program(name="late")
    names, cursor = _page(api, limit=2, cursor=cursor)
    assert names == ["p02"] and cursor is None
    assert "late" in _page(api, limit=100)[0]  # a fresh listing sees it


def test_snapshot_keeps_captured_version_of_updated_and_deleted_records(api):
    progs = _make_programs(api, 4)
    first = api.get("/programs", {"limit": 2}).get_json()
    cursor = first["next_cursor"]
    api.put(f"/programs/{progs[2]['id']}", {"name": "renamed", "source": "changed"},
            if_match='"1"')
    api.delete(f"/programs/{progs[3]['id']}", if_match='"1"')
    page2 = api.get("/programs", {"limit": 2, "cursor": cursor}).get_json()
    assert page2["items"] == [progs[2], progs[3]]  # exact captured representations
    assert page2["next_cursor"] is None
    live = [p["name"] for p in api.get("/programs").get_json()["items"]]
    assert live == ["p00", "p01", "renamed"]


def test_collection_snapshot_keeps_captured_cases(api):
    a = api.add_case(api.create_collection(name="a")["id"], 1, name="orig")
    b = api.create_collection(name="b")
    first = api.get("/collections", {"limit": 1}).get_json()
    api.add_case(b["id"], 1, name="added-later")
    api.delete(f"/collections/{a['id']}/cases/{a['cases'][0]['id']}", if_match='"2"')
    page2 = api.get("/collections", {"limit": 1, "cursor": first["next_cursor"]}).get_json()
    assert page2["items"] == [b]  # b as captured: no cases yet
    assert first["items"] == [a]


def test_garbage_cursor_returns_400_malformed(api):
    for bad in ["garbage", "c1.short.programs.1", "c2.AAAAAAAAAAAAAAAAAAAAAA.programs.1"]:
        assert_error(api.get("/programs", {"cursor": bad}), 400, "invalid_request",
                     location="query", field="cursor", problem="malformed")


def test_cursor_with_offset_beyond_snapshot_returns_400_malformed(api):
    _make_programs(api, 3)
    _, cursor = _page(api, limit=1)
    tampered = cursor.rsplit(".", 1)[0] + ".3"
    assert_error(api.get("/programs", {"cursor": tampered}), 400, "invalid_request",
                 field="cursor", problem="malformed")


def test_well_formed_unknown_cursor_returns_400_expired(api):
    assert_error(api.get("/programs", {"cursor": "c1.AAAAAAAAAAAAAAAAAAAAAA.programs.1"}),
                 400, "invalid_request", field="cursor", problem="expired")


def test_programs_cursor_on_collections_list_returns_400_wrong_list(api):
    _make_programs(api, 2)
    _, cursor = _page(api, limit=1)
    assert_error(api.get("/collections", {"cursor": cursor}), 400, "invalid_request",
                 field="cursor", problem="wrong_list")


def test_cursor_expires_after_10_idle_minutes(make_api):  # uses TEST-ONLY HELPER: FakeMonotonic
    clock = FakeMonotonic()
    api = make_api(snapshot_clock=clock)
    _make_programs(api, 3)
    _, cursor = _page(api, limit=1)
    clock.advance(601)
    assert_error(api.get("/programs", {"limit": 1, "cursor": cursor}), 400, "invalid_request",
                 field="cursor", problem="expired")


def test_using_a_cursor_resets_its_idle_timer(make_api):  # uses TEST-ONLY HELPER: FakeMonotonic
    clock = FakeMonotonic()
    api = make_api(snapshot_clock=clock)
    _make_programs(api, 3)
    _, c1 = _page(api, limit=1)
    clock.advance(599)
    _, c2 = _page(api, limit=1, cursor=c1)
    clock.advance(599)  # 1198 s after creation, 599 s after last use
    names, _ = _page(api, limit=1, cursor=c2)
    assert names == ["p02"]


def test_least_recently_used_snapshot_is_evicted_at_capacity(make_api):
    api = make_api(limits={"SNAPSHOT_MAX": 2})
    _make_programs(api, 3)
    cursors = [_page(api, limit=1)[1] for _ in range(3)]  # third evicts first
    assert_error(api.get("/programs", {"cursor": cursors[0]}), 400, "invalid_request",
                 problem="expired")
    assert api.get("/programs", {"cursor": cursors[1]}).status_code == 200
    assert api.get("/programs", {"cursor": cursors[2]}).status_code == 200


def test_cursor_expires_on_restart_but_the_listed_records_survive(make_app):
    # Snapshots live in process memory, records in SQLite (API.md §13.3, §20).
    first = make_app()
    api = first.user("alice")
    created = _make_programs(api, 2)
    _, cursor = _page(api, limit=1)
    first.close()

    restarted = make_app(db_path=first.db_path)  # new process, same database
    api = restarted.client()
    assert api.login("alice").status_code == 200  # sessions do not survive; sign in again
    assert_error(api.get("/programs", {"limit": 1, "cursor": cursor}), 400, "invalid_request",
                 field="cursor", problem="expired")
    assert api.get("/programs").get_json() == {"items": created, "next_cursor": None}
