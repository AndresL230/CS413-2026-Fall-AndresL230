"""Missing, wrongly typed, blank, oversized, and unknown fields; query-parameter
and If-Match validation.

Spec coverage (Assign10.md, "Automated tests must ... cover"): item 8,
"Assign09 validation, duplicate names, revisions, stale conflicts,
pagination, atomicity, and case snapshots remain correct per account".
Every request runs as a signed-in account (the `api` fixture is alice)
through the real session, Origin, and CSRF checks and a real SQLite database.
"""

import pytest

from conftest import VALUE_42, assert_error

GOOD_PROGRAM = {"name": "p", "source": "1"}
GOOD_COLLECTION = {"name": "c"}
GOOD_CASE = {"name": "k", "source": "1", "expected": VALUE_42}


@pytest.fixture
def coll(api):
    return api.create_collection(name="target")


def _post_case(api, coll, body):
    return api.post(f"/collections/{coll['id']}/cases", body, if_match='"1"')


# ------------------------------------------------------------ missing fields

@pytest.mark.parametrize("body,field", [
    ({"source": "1"}, "name"),
    ({"name": "p"}, "source"),
    ({}, "name"),
])
def test_program_missing_required_field_returns_400_required(api, body, field):
    assert_error(api.post("/programs", body), 400, "invalid_request",
                 location="body", field=field, problem="required")


def test_collection_missing_name_returns_400_required(api):
    assert_error(api.post("/collections", {"description": "x"}), 400, "invalid_request",
                 field="name", problem="required")


@pytest.mark.parametrize("drop,field", [("name", "name"), ("source", "source"),
                                        ("expected", "expected")])
def test_case_missing_required_field_returns_400_required(api, coll, drop, field):
    body = {k: v for k, v in GOOD_CASE.items() if k != drop}
    assert_error(_post_case(api, coll, body), 400, "invalid_request",
                 field=field, problem="required")


@pytest.mark.parametrize("expected,field", [
    ({"value": "1"}, "expected.kind"),
    ({"kind": "value"}, "expected.value"),
    ({"kind": "error"}, "expected.category"),
])
def test_expected_missing_inner_field_returns_400_required(api, coll, expected, field):
    assert_error(_post_case(api, coll, {**GOOD_CASE, "expected": expected}), 400,
                 "invalid_request", field=field, problem="required")


# -------------------------------------------------------------- wrong types

@pytest.mark.parametrize("field,value", [
    ("name", 5), ("name", None), ("name", ["p"]), ("name", True),
    ("source", 12), ("source", None), ("source", {"x": 1}),
    ("description", None), ("description", 3), ("description", []),
])
def test_program_wrongly_typed_field_returns_400_type(api, field, value):
    assert_error(api.post("/programs", {**GOOD_PROGRAM, field: value}), 400, "invalid_request",
                 field=field, problem="type")


@pytest.mark.parametrize("expected,field", [
    ("value 42", "expected"),
    (None, "expected"),
    ([VALUE_42], "expected"),
    ({"kind": 1, "value": "1"}, "expected.kind"),
    ({"kind": "value", "value": 42}, "expected.value"),
    ({"kind": "value", "value": None}, "expected.value"),
    ({"kind": "error", "category": 1}, "expected.category"),
])
def test_case_wrongly_typed_expected_returns_400_type(api, coll, expected, field):
    assert_error(_post_case(api, coll, {**GOOD_CASE, "expected": expected}), 400,
                 "invalid_request", field=field, problem="type")


@pytest.mark.parametrize("expected,field", [
    ({"kind": "runtime"}, "expected.kind"),
    ({"kind": "VALUE", "value": "1"}, "expected.kind"),
    ({"kind": "error", "category": "runtime"}, "expected.category"),
    ({"kind": "error", "category": "Type"}, "expected.category"),
])
def test_case_invalid_expected_value_returns_400_invalid_value(api, coll, expected, field):
    assert_error(_post_case(api, coll, {**GOOD_CASE, "expected": expected}), 400,
                 "invalid_request", field=field, problem="invalid_value")


# -------------------------------------------------------------------- blank

@pytest.mark.parametrize("name", ["", "   ", "\t\n", "  "])
def test_blank_name_returns_400_blank(api, name):
    assert_error(api.post("/programs", {**GOOD_PROGRAM, "name": name}), 400, "invalid_request",
                 field="name", problem="blank")
    assert_error(api.post("/collections", {"name": name}), 400, "invalid_request",
                 field="name", problem="blank")


@pytest.mark.parametrize("source", ["", "   ", "\n\n\t"])
def test_blank_source_returns_400_blank(api, coll, source):
    assert_error(api.post("/programs", {**GOOD_PROGRAM, "source": source}), 400,
                 "invalid_request", field="source", problem="blank")
    assert_error(_post_case(api, coll, {**GOOD_CASE, "source": source}), 400,
                 "invalid_request", field="source", problem="blank")


# ---------------------------------------------------------------- oversized

def test_name_of_100_chars_is_accepted_and_101_rejected(api):
    assert api.post("/programs", {**GOOD_PROGRAM, "name": "n" * 100}).status_code == 201
    assert_error(api.post("/programs", {**GOOD_PROGRAM, "name": "m" * 101}), 400,
                 "invalid_request", field="name", problem="too_long", max=100, actual=101)


def test_name_length_is_measured_after_trimming(api):
    r = api.post("/programs", {**GOOD_PROGRAM, "name": "   " + "n" * 100 + "   "})
    assert r.status_code == 201 and r.get_json()["program"]["name"] == "n" * 100


def test_source_at_limit_accepted_and_over_limit_rejected(api):
    assert api.post("/programs", {"name": "ok", "source": "1" * 32768}).status_code == 201
    assert_error(api.post("/programs", {"name": "big", "source": "1" * 32769}), 400,
                 "invalid_request", field="source", problem="too_long", max=32768, actual=32769)


def test_description_at_limit_accepted_and_over_limit_rejected(api):
    assert api.post("/programs", {**GOOD_PROGRAM, "description": "d" * 2000}).status_code == 201
    assert_error(api.post("/collections", {"name": "c", "description": "d" * 2001}), 400,
                 "invalid_request", field="description", problem="too_long",
                 max=2000, actual=2001)


def test_expected_value_over_limit_rejected(api, coll):
    body = {**GOOD_CASE, "expected": {"kind": "value", "value": "9" * 32769}}
    assert_error(_post_case(api, coll, body), 400, "invalid_request",
                 field="expected.value", problem="too_long", max=32768, actual=32769)


def test_case_source_over_limit_rejected(api, coll):
    assert_error(_post_case(api, coll, {**GOOD_CASE, "source": "x" * 32769}), 400,
                 "invalid_request", field="source", problem="too_long")


def test_lengths_count_code_points_not_bytes(api):
    # 100 four-byte characters is still 100 characters
    assert api.post("/programs", {**GOOD_PROGRAM, "name": "\U0001F600" * 100}).status_code == 201


# ------------------------------------------------------------ unknown fields

# owner_id / user_id: the owner always comes from the session (API.md §14)
@pytest.mark.parametrize("field", ["id", "revision", "created_at", "updated_at", "extra",
                                   "owner_id", "user_id"])
def test_program_unknown_or_server_managed_field_returns_400(api, field):
    assert_error(api.post("/programs", {**GOOD_PROGRAM, field: "x"}), 400, "invalid_request",
                 field=field, problem="unknown_field")


@pytest.mark.parametrize("field", ["cases", "id", "revision", "source", "owner_id"])
def test_collection_unknown_field_returns_400(api, field):
    assert_error(api.post("/collections", {**GOOD_COLLECTION, field: []}), 400,
                 "invalid_request", field=field, problem="unknown_field")


@pytest.mark.parametrize("field", ["id", "position", "program_id"])
def test_case_unknown_field_returns_400(api, coll, field):
    assert_error(_post_case(api, coll, {**GOOD_CASE, field: "x"}), 400, "invalid_request",
                 field=field, problem="unknown_field")


@pytest.mark.parametrize("expected,field", [
    ({"kind": "value", "value": "1", "type": "sint"}, "expected.type"),
    ({"kind": "value", "value": "1", "category": "type"}, "expected.category"),
    ({"kind": "error", "category": "type", "value": "1"}, "expected.value"),
    ({"kind": "error", "category": "syntax", "message": "m"}, "expected.message"),
])
def test_unknown_field_inside_expected_returns_400(api, coll, expected, field):
    assert_error(_post_case(api, coll, {**GOOD_CASE, "expected": expected}), 400,
                 "invalid_request", field=field, problem="unknown_field")


def test_unknown_field_is_reported_before_other_problems(api):
    assert_error(api.post("/programs", {"name": "", "extra": 1}), 400, "invalid_request",
                 field="extra", problem="unknown_field")


def test_update_validates_body_like_create(api):
    p = api.create_program()
    assert_error(api.put(f"/programs/{p['id']}", {"name": "p", "source": "1", "revision": 2},
                         if_match='"1"'), 400, "invalid_request", problem="unknown_field")
    assert_error(api.put(f"/programs/{p['id']}", {"name": "p"}, if_match='"1"'), 400,
                 "invalid_request", field="source", problem="required")


# ---------------------------------------------------------- query parameters

@pytest.mark.parametrize("value,problem", [
    ("0", "out_of_range"), ("101", "out_of_range"), ("-1", "out_of_range"),
    ("abc", "type"), ("1.5", "type"), ("", "type"), (" 5", "type"),
    ("9" * 40, "out_of_range"),
])
def test_invalid_limit_returns_400(api, value, problem):
    for path in ("/programs", "/collections"):
        assert_error(api.get(path, {"limit": value}), 400, "invalid_request",
                     location="query", field="limit", problem=problem)


def test_unknown_query_parameter_returns_400(api):
    assert_error(api.get("/programs", {"page": "2"}), 400, "invalid_request",
                 location="query", field="page", problem="unknown_field")


def test_repeated_query_parameter_returns_400(api):
    r = api.client.get("/api/v1/programs?limit=1&limit=2")
    assert_error(r, 400, "invalid_request", field="limit", problem="duplicate_parameter")


def test_empty_cursor_returns_400_malformed(api):
    assert_error(api.get("/programs", {"cursor": ""}), 400, "invalid_request",
                 field="cursor", problem="malformed")


# ------------------------------------------------------------------ If-Match

@pytest.mark.parametrize("value", ['W/"1"', "*", "1", '"1", "2"', '"01"', '"0"', '"abc"',
                                   "'1'", '"-1"', '""'])
def test_malformed_if_match_on_existing_record_returns_400(api, value):
    p = api.create_program()
    assert_error(api.delete(f"/programs/{p['id']}", if_match=value), 400, "invalid_request",
                 location="header", field="If-Match", problem="malformed")
    assert api.get(f"/programs/{p['id']}").status_code == 200
