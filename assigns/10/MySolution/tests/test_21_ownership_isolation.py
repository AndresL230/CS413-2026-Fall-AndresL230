"""Spec test item 7 (a user cannot list, get, update, delete, or infer another
user's records; cursors and snapshots are isolated) and the per-account
aspects of item 8 (duplicate names, capacity, revisions, stale conflicts and
pagination snapshots are scoped to the account). API.md §13.3, §13.4, §14,
§17, and the spec's "Authorization and data ownership contract".

Every "same as unknown" assertion compares the WHOLE response: status, body
bytes, and the full header list.
"""

import re

import pytest

from conftest import TYPE_ERROR, VALUE_42, assert_error, etag
from crash_child import db_state

TEST_ONLY_HELPERS = [
    "small limits= (SNAPSHOT_MAX, MAX_PROGRAMS, MAX_COLLECTIONS, MAX_CASES_TOTAL)",
    "direct SQL read (crash_child.db_state / sqlite3) of owner_id columns and table rows",
]

UNKNOWN_PRG = "prg_ffffffffffffffff"
UNKNOWN_COL = "col_ffffffffffffffff"
UNKNOWN_CASE = "case_ffffffffffffffff"
UNKNOWN_CURSOR_TOKEN = "Q" * 22
CASE_BODY = {"name": "probe", "source": "6 * 7", "expected": VALUE_42}


def whole(resp):
    """Everything a client can observe about a response."""
    return resp.status_code, resp.get_data(), sorted(resp.headers.items())


@pytest.fixture
def two(make_app):
    """App with users A (with records) and B (with one record of each kind)."""
    app = make_app()
    a = app.user()
    b = app.user()
    world = {
        "app": app, "a": a, "b": b,
        "a_prog": a.create_program("main", "1 + 1"),
        "a_coll": a.add_case(a.add_case(a.create_collection("main")["id"], 1, name="one")["id"],
                             2, name="two", expected=TYPE_ERROR, source="1 + true"),
        "b_prog": b.create_program("bprog"),
        "b_coll": b.add_case(b.create_collection("bcoll")["id"], 1, name="bcase"),
    }
    return world


def a_view(w):
    a = w["a"]
    return (a.snapshot(f"/programs/{w['a_prog']['id']}"),
            a.snapshot(f"/collections/{w['a_coll']['id']}"),
            a.get("/programs").get_json(), a.get("/collections").get_json())


# ------------------------------------------------------------------ lists

def test_lists_show_only_own_records(two):
    a, b = two["a"], two["b"]
    for i in range(3):
        a.create_program(f"a{i}")
    b_progs = b.get("/programs").get_json()
    assert [p["id"] for p in b_progs["items"]] == [two["b_prog"]["id"]]
    assert b_progs["next_cursor"] is None
    b_colls = b.get("/collections").get_json()
    assert [c["id"] for c in b_colls["items"]] == [two["b_coll"]["id"]]
    a_ids = {p["id"] for p in a.get("/programs").get_json()["items"]}
    assert two["b_prog"]["id"] not in a_ids and len(a_ids) == 4
    # Paging through B's list never reaches A's records either.
    r = b.get("/programs", query={"limit": "1"})
    assert [p["id"] for p in r.get_json()["items"]] == [two["b_prog"]["id"]]


# ------------------------------------------- foreign == unknown (404 bodies)

IF_MATCH_VARIANTS = [None, '"1"', '"3"', '"99"', "garbage"]


def _foreign_and_unknown(w, op, if_match):
    """(response for A's record, response for an unknown ID), both sent by B."""
    b = w["b"]
    ap, ac = w["a_prog"]["id"], w["a_coll"]["id"]
    ak = w["a_coll"]["cases"][0]["id"]
    prog_body = {"name": "stolen", "source": "0"}
    coll_body = {"name": "stolen"}
    calls = {
        "get_program": lambda pid: b.get(f"/programs/{pid}"),
        "put_program": lambda pid: b.put(f"/programs/{pid}", prog_body, if_match=if_match),
        "delete_program": lambda pid: b.delete(f"/programs/{pid}", if_match=if_match),
        "get_collection": lambda cid: b.get(f"/collections/{cid}"),
        "put_collection": lambda cid: b.put(f"/collections/{cid}", coll_body, if_match=if_match),
        "delete_collection": lambda cid: b.delete(f"/collections/{cid}", if_match=if_match),
        "post_case": lambda cid: b.post(f"/collections/{cid}/cases", CASE_BODY, if_match=if_match),
        "put_case": lambda cid: b.put(f"/collections/{cid}/cases/{ak if cid == ac else UNKNOWN_CASE}",
                                      CASE_BODY, if_match=if_match),
        "delete_case": lambda cid: b.delete(
            f"/collections/{cid}/cases/{ak if cid == ac else UNKNOWN_CASE}", if_match=if_match),
    }
    fn = calls[op]
    if op.endswith("program"):
        return fn(ap), fn(UNKNOWN_PRG)
    return fn(ac), fn(UNKNOWN_COL)


FOREIGN_CASES = (
    [(op, None) for op in ("get_program", "get_collection")]
    + [(op, im) for op in ("put_program", "delete_program", "put_collection",
                           "delete_collection", "post_case", "put_case", "delete_case")
       for im in IF_MATCH_VARIANTS]
)


@pytest.mark.parametrize("op,if_match", FOREIGN_CASES,
                         ids=[f"{op}-if_match={im}" for op, im in FOREIGN_CASES])
def test_foreign_record_gives_byte_identical_404_to_unknown_id(two, op, if_match):
    before_view = a_view(two)
    before_db = db_state(two["app"].db_path)  # uses TEST-ONLY HELPER: direct SQL read
    foreign, unknown = _foreign_and_unknown(two, op, if_match)
    assert_error(foreign, 404, "record_not_found")
    assert whole(foreign) == whole(unknown)
    assert "ETag" not in foreign.headers
    assert a_view(two) == before_view
    assert db_state(two["app"].db_path) == before_db


def test_foreign_case_id_under_own_collection_is_identical_to_unknown_case(two):
    """B cannot probe A's case IDs through B's own collection either."""
    b = two["b"]
    bc = two["b_coll"]
    ak = two["a_coll"]["cases"][0]["id"]
    for send in (
        lambda k: b.put(f"/collections/{bc['id']}/cases/{k}", CASE_BODY, if_match='"2"'),
        lambda k: b.delete(f"/collections/{bc['id']}/cases/{k}", if_match='"2"'),
    ):
        foreign, unknown = send(ak), send(UNKNOWN_CASE)
        assert_error(foreign, 404, "record_not_found")
        assert whole(foreign) == whole(unknown)
    assert b.get(f"/collections/{bc['id']}").get_json()["collection"] == bc


def test_owner_still_sees_and_controls_their_records_after_probing(two):
    a = two["a"]
    for op in ("put_program", "delete_program", "put_collection", "delete_collection",
               "post_case", "delete_case"):
        _foreign_and_unknown(two, op, '"1"')
    r = a.put(f"/programs/{two['a_prog']['id']}", {"name": "main", "source": "2"},
              if_match='"1"')
    assert r.status_code == 200 and r.get_json()["program"]["revision"] == 2
    r = a.delete(f"/collections/{two['a_coll']['id']}", if_match='"3"')
    assert r.status_code == 204


# ------------------------------------------------------------------ cursors

def test_cursor_replayed_by_another_account_is_expired_like_an_unknown_cursor(two):
    a, b = two["a"], two["b"]
    for i in range(4):
        a.create_program(f"p{i}")
    first = a.get("/programs", query={"limit": "2"}).get_json()
    cursor = first["next_cursor"]
    assert cursor
    stolen = b.get("/programs", query={"limit": "2", "cursor": cursor})
    assert_error(stolen, 400, "invalid_request", location="query", field="cursor",
                 problem="expired")
    token, kind, offset = re.fullmatch(r"c1\.([^.]+)\.([a-z]+)\.(\d+)", cursor).groups()
    unknown = b.get("/programs", query={"limit": "2",
                                       "cursor": f"c1.{UNKNOWN_CURSOR_TOKEN}.{kind}.{offset}"})
    assert whole(stolen) == whole(unknown)
    # Whatever the kind or offset, another account's token is `expired`
    # (never wrong_list or malformed, which would reveal that it exists).
    for variant, path in ((f"c1.{token}.collections.{offset}", "/collections"),
                          (f"c1.{token}.programs.999", "/programs"),
                          (f"c1.{token}.collections.2", "/programs")):
        r = b.get(path, query={"cursor": variant})
        assert_error(r, 400, "invalid_request", problem="expired")
    # The owner can still use it: B's replay neither consumed nor broke it.
    again = a.get("/programs", query={"limit": "2", "cursor": cursor})
    assert again.status_code == 200
    assert [p["name"] for p in again.get_json()["items"]] == ["p1", "p2"]


def test_each_account_pages_through_its_own_snapshot(two):
    a, b = two["a"], two["b"]
    for i in range(3):
        a.create_program(f"a{i}")
        b.create_program(f"b{i}")
    pa = a.get("/programs", query={"limit": "2"}).get_json()
    pb = b.get("/programs", query={"limit": "2"}).get_json()
    names_a = [p["name"] for p in pa["items"]]
    names_b = [p["name"] for p in pb["items"]]
    while pa["next_cursor"]:
        pa = a.get("/programs", query={"limit": "2", "cursor": pa["next_cursor"]}).get_json()
        names_a += [p["name"] for p in pa["items"]]
    while pb["next_cursor"]:
        pb = b.get("/programs", query={"limit": "2", "cursor": pb["next_cursor"]}).get_json()
        names_b += [p["name"] for p in pb["items"]]
    assert names_a == ["main", "a0", "a1", "a2"]
    assert names_b == ["bprog", "b0", "b1", "b2"]


def test_snapshot_cap_is_per_account(make_app):
    # uses TEST-ONLY HELPER: small SNAPSHOT_MAX via limits=
    app = make_app(limits={"SNAPSHOT_MAX": 2})
    a, b = app.user(), app.user()
    for api in (a, b):
        for i in range(3):
            api.create_program(f"p{i}")

    def start(api):
        c = api.get("/programs", query={"limit": "1"}).get_json()["next_cursor"]
        assert c
        return c

    b1 = start(b)
    a1, a2, a3 = start(a), start(a), start(a)  # a1 evicted by a3 (A's LRU)
    assert_error(a.get("/programs", query={"cursor": a1}), 400, "invalid_request",
                 problem="expired")
    for cur in (a2, a3):
        assert a.get("/programs", query={"cursor": cur}).status_code == 200
    # A's three new snapshots did not evict B's only one.
    r = b.get("/programs", query={"cursor": b1, "limit": "1"})
    assert r.status_code == 200
    assert [p["name"] for p in r.get_json()["items"]] == ["p1"]
    # And B filling its own cap evicts only B's oldest.
    b2, b3 = start(b), start(b)
    assert_error(b.get("/programs", query={"cursor": b1}), 400, "invalid_request",
                 problem="expired")
    for cur in (b2, b3):
        assert b.get("/programs", query={"cursor": cur}).status_code == 200
    for cur in (a2, a3):
        assert a.get("/programs", query={"cursor": cur}).status_code == 200


# --------------------------------------------------------- per-account names

def test_names_are_unique_per_account_only(two):
    a, b = two["a"], two["b"]
    assert b.post("/programs", {"name": "main", "source": "1"}).status_code == 201
    assert b.post("/collections", {"name": "main"}).status_code == 201
    assert_error(a.post("/programs", {"name": "main", "source": "1"}), 409, "duplicate_name")
    assert_error(a.post("/collections", {"name": "main"}), 409, "duplicate_name")
    assert_error(b.post("/programs", {"name": "main", "source": "1"}), 409, "duplicate_name")
    # Renaming into a name only the OTHER account uses is fine.
    r = a.put(f"/programs/{two['a_prog']['id']}", {"name": "bprog", "source": "1"},
              if_match='"1"')
    assert r.status_code == 200
    # Renaming into one's own existing name is 409.
    r = b.put(f"/programs/{two['b_prog']['id']}", {"name": "main", "source": "1"},
              if_match='"1"')
    assert_error(r, 409, "duplicate_name")


# ------------------------------------------------------ per-account capacity

def test_capacity_is_per_account(make_app):
    # uses TEST-ONLY HELPER: small capacity limits via limits=
    app = make_app(limits={"MAX_PROGRAMS": 2, "MAX_COLLECTIONS": 1, "MAX_CASES_TOTAL": 2})
    a, b = app.user(), app.user()
    a.create_program("p1")
    a.create_program("p2")
    coll = a.create_collection("c")
    coll = a.add_case(coll["id"], 1, name="k1")
    coll = a.add_case(coll["id"], 2, name="k2")
    assert_error(a.post("/programs", {"name": "p3", "source": "1"}), 409, "capacity_limit",
                 resource="programs", max=2)
    assert_error(a.post("/collections", {"name": "c2"}), 409, "capacity_limit",
                 resource="collections", max=1)
    assert_error(a.post(f"/collections/{coll['id']}/cases", CASE_BODY, if_match='"3"'), 409,
                 "capacity_limit", resource="cases_total", max=2)
    # B is unaffected by A being full, and can fill its own quota.
    b.create_program("p1")
    b.create_program("p2")
    bc = b.create_collection("c")
    bc = b.add_case(bc["id"], 1, name="k1")
    bc = b.add_case(bc["id"], 2, name="k2")
    assert_error(b.post("/programs", {"name": "p3", "source": "1"}), 409, "capacity_limit",
                 resource="programs")
    # Deleting one of A's programs frees A's quota, not B's.
    a_first = a.get("/programs").get_json()["items"][0]
    assert a.delete(f"/programs/{a_first['id']}", if_match='"1"').status_code == 204
    assert a.post("/programs", {"name": "p3", "source": "1"}).status_code == 201
    assert_error(b.post("/programs", {"name": "p3", "source": "1"}), 409, "capacity_limit")


# ---------------------------------------------------------- owner never set

OWNER_FIELD_REQUESTS = [
    ("POST", "/programs", {"name": "x", "source": "1"}, None),
    ("PUT", "/programs/{p}", {"name": "x", "source": "1"}, '"1"'),
    ("POST", "/collections", {"name": "x"}, None),
    ("PUT", "/collections/{c}", {"name": "x"}, '"2"'),
    ("POST", "/collections/{c}/cases", dict(CASE_BODY), '"2"'),
    ("PUT", "/collections/{c}/cases/{k}", dict(CASE_BODY), '"2"'),
]


@pytest.mark.parametrize("field", ["owner_id", "user_id"])
@pytest.mark.parametrize("method,template,body,if_match", OWNER_FIELD_REQUESTS,
                         ids=[f"{m} {t}" for m, t, _, _ in OWNER_FIELD_REQUESTS])
def test_client_cannot_set_the_owner(two, field, method, template, body, if_match):
    b = two["b"]
    a_id = two["a"].user["id"]
    path = template.format(p=two["b_prog"]["id"], c=two["b_coll"]["id"],
                           k=two["b_coll"]["cases"][0]["id"])
    before = db_state(two["app"].db_path)  # uses TEST-ONLY HELPER: direct SQL read
    r = b.request(method, path, {**body, field: a_id}, if_match=if_match)
    assert_error(r, 400, "invalid_request", location="body", field=field,
                 problem="unknown_field")
    assert db_state(two["app"].db_path) == before


def test_owner_in_query_string_is_rejected_and_ignored(two):
    b = two["b"]
    r = b.get("/programs", query={"owner_id": two["a"].user["id"]})
    assert_error(r, 400, "invalid_request", location="query", problem="unknown_field")


def test_username_is_not_the_owner_key(make_app):
    """Ownership uses the immutable usr_ ID, never the (case-folded) username."""
    app = make_app()
    carol = app.user("Carol")
    carol2 = app.user("carol2")
    carol.create_program("mine")
    carol2.create_program("mine")
    carol.create_collection("mine")
    ids = {}
    for api in (carol, carol2):
        me = api.get("/auth/me").get_json()["user"]
        assert re.fullmatch(r"usr_[0-9a-f]{16}", me["id"])
        ids[me["username"]] = me["id"]
    assert set(ids) == {"Carol", "carol2"}
    # uses TEST-ONLY HELPER: direct SQL read of owner_id columns
    state = db_state(app.db_path)
    accounts = {row[1]: row for row in state["accounts"]}  # username -> row
    assert accounts["Carol"][0] == ids["Carol"] and accounts["Carol"][2] == "carol"
    prog_owner = {row[2] for row in state["programs"]}  # programs.owner_id column
    assert prog_owner == {ids["Carol"], ids["carol2"]}
    coll_owner = {row[2] for row in state["collections"]}
    assert coll_owner == {ids["Carol"]}
    for owner in prog_owner | coll_owner:
        assert owner not in {"Carol", "carol", "carol2"}
        assert owner.startswith("usr_")
    # And each sees only their own "mine".
    assert len(carol.get("/programs").get_json()["items"]) == 1
    assert len(carol2.get("/collections").get_json()["items"]) == 0


# ------------------------------------------- item 8: per-account revisions etc.

def test_revisions_and_stale_conflicts_are_independent_per_account(two):
    a, b = two["a"], two["b"]
    ap, bp = two["a_prog"]["id"], two["b_prog"]["id"]
    for rev in (1, 2, 3):
        r = a.put(f"/programs/{ap}", {"name": "main", "source": f"{rev}"}, if_match=etag(rev))
        assert r.status_code == 200
    assert a.get(f"/programs/{ap}").headers["ETag"] == '"4"'
    assert b.get(f"/programs/{bp}").headers["ETag"] == '"1"'
    # A's current revision is stale-in-the-future for B's record.
    r = b.put(f"/programs/{bp}", {"name": "bprog", "source": "9"}, if_match='"4"')
    err = assert_error(r, 409, "revision_conflict")
    assert err["current_revision"] == 1 and r.headers["ETag"] == '"1"'
    r = b.put(f"/programs/{bp}", {"name": "bprog", "source": "9"}, if_match='"1"')
    assert r.status_code == 200 and r.headers["ETag"] == '"2"'
    # A's stale write is reported with A's own current revision.
    r = a.put(f"/programs/{ap}", {"name": "main", "source": "x"}, if_match='"2"')
    err = assert_error(r, 409, "revision_conflict")
    assert err["current_revision"] == 4
    # Collections too: B's case add does not move A's collection revision.
    a_rev = a.get(f"/collections/{two['a_coll']['id']}").get_json()["collection"]["revision"]
    b.add_case(two["b_coll"]["id"], 2, name="more")
    assert a.get(f"/collections/{two['a_coll']['id']}").get_json()["collection"]["revision"] \
        == a_rev


def test_pagination_snapshots_are_stable_per_account(two):
    a, b = two["a"], two["b"]
    for i in range(4):
        a.create_program(f"a{i}")
    first = a.get("/programs", query={"limit": "2"}).get_json()  # main, a0 | a1 a2 a3
    a_items_before = a.get("/programs", query={"limit": "100"}).get_json()["items"]
    # A changes its own data; B churns its own data.
    a1 = a_items_before[2]
    assert a.put(f"/programs/{a1['id']}", {"name": "a1-renamed", "source": "5"},
                 if_match='"1"').status_code == 200
    assert a.delete(f"/programs/{a_items_before[3]['id']}", if_match='"1"').status_code == 204
    a.create_program("late")
    for i in range(5):
        b.create_program(f"b{i}")
    b_page = b.get("/programs", query={"limit": "2"}).get_json()
    # A's remaining pages come from A's snapshot, exactly as captured.
    rest = []
    cursor = first["next_cursor"]
    while cursor:
        page = a.get("/programs", query={"limit": "2", "cursor": cursor}).get_json()
        rest += page["items"]
        cursor = page["next_cursor"]
    assert rest == a_items_before[2:]
    # B's chain is B's own data only and is also stable against A's changes.
    a.create_program("later")
    b_rest = b.get("/programs", query={"limit": "100", "cursor": b_page["next_cursor"]})
    assert [p["name"] for p in b_rest.get_json()["items"]] == ["b1", "b2", "b3", "b4"]


def test_collection_snapshot_keeps_cases_as_captured_per_account(two):
    a, b = two["a"], two["b"]
    a.create_collection("second")
    first = a.get("/collections", query={"limit": "1"}).get_json()
    second_before = a.get("/collections").get_json()["items"][1]
    a.add_case(second_before["id"], 1, name="new")
    b.add_case(two["b_coll"]["id"], 2, name="b-new")
    page = a.get("/collections", query={"cursor": first["next_cursor"]}).get_json()
    assert page["items"] == [second_before]
    assert page["items"][0]["cases"] == []
