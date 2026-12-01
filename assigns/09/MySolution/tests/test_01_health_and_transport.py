"""Task 4 item 1: health, content types, malformed and invalid requests."""

import re

import pytest

from conftest import API, JSON, assert_error
from studio_db.routes import create_app


def test_health_returns_ok_and_version(api):
    r = api.get("/health")
    assert r.status_code == 200
    assert r.mimetype == JSON
    assert r.get_json() == {"status": "ok", "version": "1.0"}


def test_health_rejects_post_with_405_and_allow_header(api):
    r = api.client.post(API + "/health", json={})
    err = assert_error(r, 405, "method_not_allowed")
    assert "GET" in r.headers["Allow"] and "POST" not in r.headers["Allow"]
    assert "details" not in err


def test_unsupported_method_on_record_route_returns_405(api):
    r = api.client.patch(API + "/programs/anything", json={})
    assert_error(r, 405, "method_not_allowed")
    assert set(r.headers["Allow"].split(", ")) >= {"GET", "PUT", "DELETE"}


@pytest.mark.parametrize("path", ["/nope", "/api/v2/health", "/api/v1/programs/", "/api/v1"])
def test_unknown_route_returns_404_json(api, path):
    assert_error(api.client.get(path), 404, "record_not_found")


def test_success_responses_have_json_content_type(api):
    r = api.post("/programs", {"name": "p", "source": "1"})
    assert r.status_code == 201 and r.mimetype == JSON


def test_post_without_content_type_returns_415(api):
    r = api.client.post(API + "/programs", data=b'{"name": "p", "source": "1"}')
    assert_error(r, 415, "unsupported_media_type")


@pytest.mark.parametrize("ctype", ["text/plain", "application/x-www-form-urlencoded",
                                   "application/jsonx", "text/json"])
def test_post_with_wrong_content_type_returns_415(api, ctype):
    r = api.client.post(API + "/programs", data=b'{"name": "p", "source": "1"}',
                        content_type=ctype)
    assert_error(r, 415, "unsupported_media_type")


def test_put_with_wrong_content_type_returns_415(api):
    p = api.create_program()
    r = api.client.put(API + f"/programs/{p['id']}", data=b"{}", content_type="text/plain",
                       headers={"If-Match": '"1"'})
    assert_error(r, 415, "unsupported_media_type")


def test_json_content_type_with_charset_is_accepted(api):
    r = api.client.post(API + "/programs", data=b'{"name": "p", "source": "1"}',
                        content_type="application/json; charset=utf-8")
    assert r.status_code == 201


@pytest.mark.parametrize("raw", [
    b'{"name":',               # truncated
    b"",                       # empty body
    b"{'name': 'p'}",          # single quotes
    b'{"name": "p", }',        # trailing comma
    b'{"name": NaN}',          # non-standard constant
    b'{"name": "\xff"}',       # invalid UTF-8
])
def test_malformed_json_returns_400_malformed(api, raw):
    r = api.client.post(API + "/programs", data=raw, content_type=JSON)
    err = assert_error(r, 400, "invalid_request", location="body", problem="malformed")
    assert "field" not in err["details"]


@pytest.mark.parametrize("raw", [b"[]", b'"text"', b"42", b"null", b"true"])
def test_non_object_json_body_returns_400(api, raw):
    r = api.client.post(API + "/collections", data=raw, content_type=JSON)
    assert_error(r, 400, "invalid_request", location="body", problem="malformed")


def test_body_over_1_mib_returns_413(api):
    big = b'{"name": "p", "source": "' + b"x" * (1024 * 1024) + b'"}'
    r = api.client.post(API + "/programs", data=big, content_type=JSON)
    err = assert_error(r, 413, "payload_too_large")
    assert err["details"] == {"max": 1048576}


def test_oversized_body_is_413_even_with_wrong_content_type(api):
    r = api.client.post(API + "/programs", data=b"x" * (1024 * 1024 + 1),
                        content_type="text/plain")
    assert_error(r, 413, "payload_too_large")


def test_get_and_delete_ignore_a_request_body(api):
    p = api.create_program()
    r = api.client.get(API + f"/programs/{p['id']}", data=b"not json", content_type="text/plain")
    assert r.status_code == 200
    r = api.client.delete(API + f"/programs/{p['id']}", data=b"not json",
                          content_type="text/plain", headers={"If-Match": '"1"'})
    assert r.status_code == 204


def test_timestamps_from_real_clock_are_utc_iso8601_with_ms():
    client = create_app().test_client()  # real clock, not the test TickClock
    p = client.post(API + "/programs", json={"name": "p", "source": "1"}).get_json()["program"]
    pattern = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z"
    assert re.fullmatch(pattern, p["created_at"])
    assert p["updated_at"] == p["created_at"]


class _ExplodingService:
    limits = {"MAX_BODY_BYTES": 1024}

    def list_programs(self, _args):
        raise RuntimeError("secret detail /home/someone/studio_db/store.py")


def test_unexpected_failure_returns_500_without_internal_details():
    client = create_app(service=_ExplodingService()).test_client()
    r = client.get(API + "/programs")
    err = assert_error(r, 500, "internal_error")
    text = r.get_data(as_text=True)
    assert "secret" not in text and "RuntimeError" not in text and "/home" not in text
    assert set(err) == {"code", "message"}
