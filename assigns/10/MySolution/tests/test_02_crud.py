"""Create, list, get, update, delete for programs and collections.

Spec coverage (Assign10.md, "Automated tests must ... cover"): item 8,
"Assign09 validation, duplicate names, revisions, stale conflicts,
pagination, atomicity, and case snapshots remain correct per account".
Every request runs as a signed-in account (the `api` fixture is alice)
through the real session, Origin, and CSRF checks and a real SQLite database.

uses TEST-ONLY HELPER: TickClock (installed by conftest.TestApp), so
"updated_at increased" assertions cannot flake within one millisecond.
"""

from conftest import assert_error, etag

PROGRAM_FIELDS = {"id", "name", "source", "description", "created_at", "updated_at", "revision"}
COLLECTION_FIELDS = {"id", "name", "description", "created_at", "updated_at", "revision", "cases"}


# ------------------------------------------------------------------ programs

def test_create_program_returns_201_full_record_etag_and_location(api):
    r = api.post("/programs", {"name": "fact", "source": "fact(6)", "description": "d"})
    assert r.status_code == 201
    p = r.get_json()["program"]
    assert set(r.get_json()) == {"program"}
    assert set(p) == PROGRAM_FIELDS
    assert (p["name"], p["source"], p["description"], p["revision"]) == ("fact", "fact(6)", "d", 1)
    assert p["created_at"] == p["updated_at"]
    assert isinstance(p["id"], str) and p["id"]
    assert r.headers["ETag"] == '"1"'
    assert r.headers["Location"] == f"/api/v1/programs/{p['id']}"


def test_create_program_without_description_defaults_to_empty(api):
    assert api.create_program(name="p")["description"] == ""


def test_create_program_trims_name_but_stores_source_verbatim(api):
    p = api.create_program(name="  spaced name\t", source="  1 + 2\n")
    assert p["name"] == "spaced name"
    assert p["source"] == "  1 + 2\n"


def test_created_program_location_can_be_fetched(api):
    r = api.post("/programs", {"name": "p", "source": "1"})
    got = api.client.get(r.headers["Location"])
    assert got.status_code == 200
    assert got.get_json()["program"] == r.get_json()["program"]


def test_get_program_returns_record_and_etag(api):
    p = api.create_program()
    r = api.get(f"/programs/{p['id']}")
    assert r.status_code == 200
    assert r.get_json() == {"program": p}
    assert r.headers["ETag"] == '"1"'


def test_list_programs_returns_full_records_in_creation_order(api):
    created = [api.create_program(name=f"p{i}") for i in range(3)]
    r = api.get("/programs")
    assert r.status_code == 200
    assert r.get_json() == {"items": created, "next_cursor": None}


def test_list_programs_when_empty(api):
    assert api.get("/programs").get_json() == {"items": [], "next_cursor": None}


def test_update_program_replaces_fields_and_increments_revision(api):
    p = api.create_program(name="old", source="1", description="keep?")
    r = api.put(f"/programs/{p['id']}", {"name": " new ", "source": "2", "description": "x"},
                if_match='"1"')
    assert r.status_code == 200
    u = r.get_json()["program"]
    assert (u["name"], u["source"], u["description"], u["revision"]) == ("new", "2", "x", 2)
    assert u["id"] == p["id"] and u["created_at"] == p["created_at"]
    assert u["updated_at"] > p["updated_at"]
    assert r.headers["ETag"] == '"2"'
    assert api.get(f"/programs/{p['id']}").get_json()["program"] == u


def test_update_program_omitting_description_resets_it_to_empty(api):
    p = api.create_program(description="something")
    u = api.put(f"/programs/{p['id']}", {"name": "prog", "source": "1"},
                if_match='"1"').get_json()["program"]
    assert u["description"] == ""


def test_update_program_with_identical_values_still_increments_revision(api):
    p = api.create_program(name="same", source="1")
    u = api.put(f"/programs/{p['id']}", {"name": "same", "source": "1"},
                if_match='"1"').get_json()["program"]
    assert u["revision"] == 2 and u["updated_at"] > p["updated_at"]


def test_delete_program_returns_204_then_404(api):
    p = api.create_program()
    r = api.delete(f"/programs/{p['id']}", if_match='"1"')
    assert r.status_code == 204 and r.get_data() == b""
    assert_error(api.get(f"/programs/{p['id']}"), 404, "record_not_found")
    assert api.get("/programs").get_json()["items"] == []


def test_deleted_program_name_can_be_reused(api):
    p = api.create_program(name="reuse")
    api.delete(f"/programs/{p['id']}", if_match='"1"')
    again = api.create_program(name="reuse")
    assert again["id"] != p["id"] and again["revision"] == 1


# --------------------------------------------------------------- collections

def test_create_collection_returns_201_empty_cases_etag_and_location(api):
    r = api.post("/collections", {"name": " arith ", "description": "basic"})
    assert r.status_code == 201
    c = r.get_json()["collection"]
    assert set(c) == COLLECTION_FIELDS
    assert (c["name"], c["description"], c["revision"], c["cases"]) == ("arith", "basic", 1, [])
    assert c["created_at"] == c["updated_at"]
    assert r.headers["ETag"] == '"1"'
    assert r.headers["Location"] == f"/api/v1/collections/{c['id']}"


def test_get_collection_returns_record_and_etag(api):
    c = api.create_collection()
    r = api.get(f"/collections/{c['id']}")
    assert r.status_code == 200
    assert r.get_json() == {"collection": c}
    assert r.headers["ETag"] == '"1"'


def test_list_collections_includes_cases_in_creation_order(api):
    a = api.create_collection(name="a")
    b = api.create_collection(name="b")
    b = api.add_case(b["id"], 1, name="only")
    items = api.get("/collections").get_json()["items"]
    assert items == [a, b]
    assert items[1]["cases"][0]["name"] == "only"


def test_update_collection_changes_metadata_only_and_keeps_cases(api):
    c = api.create_collection(name="c", description="d")
    c = api.add_case(c["id"], 1, name="one")
    c = api.add_case(c["id"], 2, name="two")
    r = api.put(f"/collections/{c['id']}", {"name": "renamed"}, if_match=etag(3))
    assert r.status_code == 200 and r.headers["ETag"] == '"4"'
    u = r.get_json()["collection"]
    assert (u["name"], u["description"], u["revision"]) == ("renamed", "", 4)
    assert u["cases"] == c["cases"]


def test_update_collection_rejects_cases_field(api):
    c = api.create_collection()
    r = api.put(f"/collections/{c['id']}", {"name": "c", "cases": []}, if_match='"1"')
    assert_error(r, 400, "invalid_request", field="cases", problem="unknown_field")


def test_delete_collection_returns_204_then_404(api):
    c = api.create_collection()
    r = api.delete(f"/collections/{c['id']}", if_match='"1"')
    assert r.status_code == 204 and r.get_data() == b""
    assert_error(api.get(f"/collections/{c['id']}"), 404, "record_not_found")


def test_program_and_collection_ids_are_distinct_per_kind(api):
    p = api.create_program()
    c = api.create_collection()
    assert_error(api.get(f"/collections/{p['id']}"), 404, "record_not_found")
    assert_error(api.get(f"/programs/{c['id']}"), 404, "record_not_found")
