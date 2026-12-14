from __future__ import annotations

import json
import threading

import pytest

from conftest import create_collection, create_program
from dbservice import service as service_module
from dbservice.validation import MAX_SOURCE_CHARS


def error(response, status, code):
    assert response.status_code == status
    assert response.is_json
    assert response.get_json()["error"]["code"] == code
    return response.get_json()["error"]


def test_health_and_content_types(client):
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.mimetype == "application/json"
    assert response.get_json() == {"status": "ok", "version": "1.0"}
    assert client.post("/api/v1/programs", data="{}", content_type="text/plain").status_code == 415
    assert client.post("/api/v1/programs", data="{", content_type="application/json").status_code == 400


def test_studio_assets_are_served(client):
    page = client.get("/")
    script = client.get("/studio/app.js")
    assert page.status_code == 200 and b"LAMBDA-studio" in page.data
    assert script.status_code == 200 and b"class StorageAdapter" in script.data


def test_program_crud_and_etag(client):
    created = client.post("/api/v1/programs", json={"name": "  Factorial  ", "source": "1 + 2"})
    assert created.status_code == 201
    row = created.get_json()["program"]
    assert row["name"] == "Factorial" and row["revision"] == 1
    assert row["description"] == "" and created.headers["ETag"] == '"1"'
    fetched = client.get(f"/api/v1/programs/{row['id']}")
    assert fetched.get_json()["program"] == row
    assert fetched.headers["ETag"] == '"1"'
    updated = client.put(f"/api/v1/programs/{row['id']}", json={"name": "Factorial v2", "source": "6 * 7"}, headers={"If-Match": '"1"'})
    assert updated.status_code == 200 and updated.headers["ETag"] == '"2"'
    assert updated.get_json()["program"]["revision"] == 2
    deleted = client.delete(f"/api/v1/programs/{row['id']}", headers={"If-Match": '"2"'})
    assert deleted.status_code == 204 and deleted.data == b""
    error(client.get(f"/api/v1/programs/{row['id']}"), 404, "record_not_found")


def test_collection_crud_and_case_order(client):
    created = client.post("/api/v1/collections", json={"name": "Basics", "description": "smoke tests"})
    collection = created.get_json()["collection"]
    assert collection["revision"] == 1 and collection["cases"] == []
    assert created.headers["ETag"] == '"1"'
    assert client.get("/api/v1/collections").get_json()["items"][0]["id"] == collection["id"]
    metadata = client.put(
        f"/api/v1/collections/{collection['id']}", json={"name": "Basics", "description": "updated"}, headers={"If-Match": '"1"'}
    )
    assert metadata.status_code == 200 and metadata.get_json()["collection"]["cases"] == []
    created = metadata
    collection = metadata.get_json()["collection"]
    cases = [
        {"name": "sum", "source": "1 + 2", "expected": {"kind": "value", "value": "3"}},
        {"name": "syntax", "source": "if then", "expected": {"kind": "error", "category": "syntax"}},
    ]
    for case in cases:
        response = client.post(f"/api/v1/collections/{collection['id']}/cases", json=case, headers={"If-Match": created.headers["ETag"]})
        assert response.status_code == 201
        created, collection = response, response.get_json()["collection"]
    assert [case["name"] for case in collection["cases"]] == ["sum", "syntax"]
    assert collection["revision"] == 4
    case = collection["cases"][0]
    updated = client.put(
        f"/api/v1/collections/{collection['id']}/cases/{case['id']}",
        json={"name": case["name"], "description": case["description"], "source": "2 + 2", "expected": {"kind": "value", "value": "4"}},
        headers={"If-Match": created.headers["ETag"]},
    )
    assert updated.status_code == 200
    assert updated.get_json()["collection"]["cases"][0]["id"] == case["id"]
    assert updated.get_json()["collection"]["cases"][0]["source"] == "2 + 2"
    assert updated.headers["ETag"] == '"5"'
    deleted = client.delete(
        f"/api/v1/collections/{collection['id']}/cases/{case['id']}", headers={"If-Match": updated.headers["ETag"]}
    )
    assert deleted.status_code == 200
    assert [item["name"] for item in deleted.get_json()["collection"]["cases"]] == ["syntax"]
    assert deleted.headers["ETag"] == '"6"'
    refreshed = client.get(f"/api/v1/collections/{collection['id']}")
    assert refreshed.get_json()["collection"]["cases"] == deleted.get_json()["collection"]["cases"]
    assert refreshed.headers["ETag"] == '"6"'
    assert client.delete(f"/api/v1/collections/{collection['id']}", headers={"If-Match": '"6"'}).status_code == 204
    error(client.get(f"/api/v1/collections/{collection['id']}"), 404, "record_not_found")


@pytest.mark.parametrize("payload", [
    {},
    {"name": "ok"},
    {"name": 7, "source": "1"},
    {"name": "  ", "source": "1"},
    {"name": "n", "source": ""},
    {"name": "n", "source": "1", "extra": True},
])
def test_invalid_program_payloads(client, payload):
    error(client.post("/api/v1/programs", json=payload), 400, "invalid_request")


def test_size_limits_and_unknown_case_fields(client):
    oversize = client.post("/api/v1/programs", json={"name": "large", "source": "x" * (MAX_SOURCE_CHARS + 1)})
    error(oversize, 413, "invalid_request")
    collection = create_collection(client)
    case = {"name": "x", "source": "1", "expected": {"kind": "value", "value": "1", "other": "no"}}
    error(client.post(f"/api/v1/collections/{collection['id']}/cases", json=case, headers={"If-Match": '"1"'}), 400, "invalid_request")
    invalid_category = {"name": "x", "source": "1", "expected": {"kind": "error", "category": []}}
    error(client.post(f"/api/v1/collections/{collection['id']}/cases", json=invalid_category, headers={"If-Match": '"1"'}), 400, "invalid_request")
    null_description = client.post("/api/v1/programs", json={"name": "null description", "source": "1", "description": None})
    error(null_description, 400, "invalid_request")


def test_unique_names_unknown_ids_and_methods(client):
    create_program(client, "Shared")
    error(client.post("/api/v1/programs", json={"name": " Shared ", "source": "2"}), 409, "duplicate_name")
    create_collection(client, "Shared")
    error(client.get("/api/v1/programs/no-such-id"), 404, "record_not_found")
    assert client.put("/api/v1/health").status_code == 405
    assert client.get("/api/v1/not-a-route").status_code == 404


def test_missing_precondition_and_stale_revision_do_not_mutate(client):
    row = create_program(client, "safe", "1 + 1")
    missing = client.put(f"/api/v1/programs/{row['id']}", json={"name": "changed", "source": "9"})
    err = error(missing, 428, "precondition_required")
    assert err["current_revision"] == 1
    stale = client.put(f"/api/v1/programs/{row['id']}", json={"name": "changed", "source": "9"}, headers={"If-Match": '"0"'})
    err = error(stale, 409, "revision_conflict")
    assert err["current_revision"] == 1
    assert client.get(f"/api/v1/programs/{row['id']}").get_json()["program"] == row
    error(client.delete(f"/api/v1/programs/{row['id']}", headers={"If-Match": '"0"'}), 409, "revision_conflict")
    assert client.get(f"/api/v1/programs/{row['id']}").status_code == 200


def test_failed_duplicate_update_has_no_partial_effect(client):
    first = create_program(client, "one", "1")
    second = create_program(client, "two", "2")
    response = client.put(f"/api/v1/programs/{second['id']}", json={"name": "one", "source": "99"}, headers={"If-Match": '"1"'})
    error(response, 409, "duplicate_name")
    current = client.get(f"/api/v1/programs/{second['id']}").get_json()["program"]
    assert current == second
    assert client.get(f"/api/v1/programs/{first['id']}").get_json()["program"] == first


def test_list_snapshot_pagination_stable_under_add_update_delete(client):
    rows = [create_program(client, f"p{i}", str(i)) for i in range(3)]
    ordered = sorted(rows, key=lambda row: row["id"])
    first = client.get("/api/v1/programs?limit=1").get_json()
    assert first["items"][0]["id"] == ordered[0]["id"]
    cursor = first["next_cursor"]
    client.put(f"/api/v1/programs/{ordered[1]['id']}", json={"name": "changed", "source": "99"}, headers={"If-Match": '"1"'})
    client.delete(f"/api/v1/programs/{ordered[2]['id']}", headers={"If-Match": '"1"'})
    create_program(client, "late", "4")
    second = client.get(f"/api/v1/programs?limit=1&cursor={cursor}").get_json()
    third = client.get(f"/api/v1/programs?limit=1&cursor={second['next_cursor']}").get_json()
    assert second["items"][0] == ordered[1]
    assert third["items"][0] == ordered[2]
    assert third["next_cursor"] is None


def test_invalid_cursor_and_page_parameters(client):
    error(client.get("/api/v1/programs?limit=0"), 400, "invalid_request")
    error(client.get("/api/v1/programs?limit=nope"), 400, "invalid_request")
    error(client.get("/api/v1/programs?unexpected=1"), 400, "invalid_request")
    error(client.get("/api/v1/programs?cursor=garbage"), 400, "invalid_request")


def test_unknown_case_and_missing_header_order(client):
    collection = create_collection(client)
    missing = client.delete(f"/api/v1/collections/{collection['id']}/cases/no-case")
    error(missing, 404, "record_not_found")


def test_concurrent_same_revision_has_exactly_one_winner(client):
    row = create_program(client, "race", "1")
    barrier = threading.Barrier(2)
    results = []

    def update(name):
        with client.application.test_client() as thread_client:
            barrier.wait()
            response = thread_client.put(
                f"/api/v1/programs/{row['id']}", json={"name": name, "source": name}, headers={"If-Match": '"1"'}
            )
            results.append(response.status_code)

    workers = [threading.Thread(target=update, args=(f"winner-{i}",)) for i in range(2)]
    for worker in workers: worker.start()
    for worker in workers: worker.join(timeout=3)
    assert sorted(results) == [200, 409]
    current = client.get(f"/api/v1/programs/{row['id']}").get_json()["program"]
    assert current["revision"] == 2


def test_delete_collection_removes_cases_and_program_delete_keeps_snapshot(client):
    program = create_program(client, "independent", "1 + 2")
    collection = create_collection(client)
    case = {"name": "snapshot", "source": program["source"], "expected": {"kind": "value", "value": "3"}}
    added = client.post(f"/api/v1/collections/{collection['id']}/cases", json=case, headers={"If-Match": '"1"'}).get_json()["collection"]
    client.delete(f"/api/v1/programs/{program['id']}", headers={"If-Match": '"1"'})
    still_there = client.get(f"/api/v1/collections/{collection['id']}").get_json()["collection"]["cases"][0]
    assert still_there["source"] == program["source"] and still_there["id"] == added["cases"][0]["id"]
    assert client.delete(f"/api/v1/collections/{collection['id']}", headers={"If-Match": '"2"'}).status_code == 204
    error(client.get(f"/api/v1/collections/{collection['id']}"), 404, "record_not_found")


def test_error_responses_are_json_and_do_not_disclose_internal_details(client, monkeypatch):
    response = client.get("/api/v1/nope")
    assert response.mimetype == "application/json"
    assert response.get_json()["error"]["code"] == "record_not_found"
    row = create_program(client, "failure probe")
    store = client.application.extensions["database_service"]

    def fail(_record_id):
        raise RuntimeError("private traceback and filesystem path")

    monkeypatch.setattr(store, "get_program", fail)
    failure = client.get(f"/api/v1/programs/{row['id']}")
    error(failure, 500, "internal_error")
    assert "private traceback" not in failure.get_data(as_text=True)


def test_collection_and_total_record_capacity_limits(client, monkeypatch):
    monkeypatch.setattr(service_module, "MAX_CASES_PER_COLLECTION", 1)
    collection = create_collection(client)
    payload = {"name": "only", "source": "1", "expected": {"kind": "value", "value": "1"}}
    first = client.post(f"/api/v1/collections/{collection['id']}/cases", json=payload, headers={"If-Match": '"1"'})
    assert first.status_code == 201
    too_many = client.post(f"/api/v1/collections/{collection['id']}/cases", json={**payload, "name": "second"}, headers={"If-Match": '"2"'})
    error(too_many, 409, "capacity_limit")
    unchanged = client.get(f"/api/v1/collections/{collection['id']}").get_json()["collection"]
    assert unchanged["revision"] == 2 and len(unchanged["cases"]) == 1

    monkeypatch.setattr(service_module, "MAX_TOTAL_RECORDS", 1)
    # Use a fresh app/store so the previously created records do not consume the patched cap.
    from dbservice import create_app
    fresh = create_app().test_client()
    create_program(fresh, "capacity-one", "1")
    error(fresh.post("/api/v1/programs", json={"name": "capacity-two", "source": "2"}), 409, "capacity_limit")
