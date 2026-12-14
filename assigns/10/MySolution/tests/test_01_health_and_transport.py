"""Health, response headers, content types, malformed and oversized requests.

Spec coverage (Assign10.md, "Automated tests must ... cover"):
- item 8: the Assign09 transport and validation rules (415, 400 malformed,
  413, ignored GET/DELETE bodies, timestamps, opaque 500) still hold for a
  signed-in account. Every library request here goes through the real
  session, Origin, and CSRF checks (the `api` fixture is signed in as alice),
  so these tests also confirm those rules apply after the auth steps of
  API.md §2.1.1 (steps 7-9 after steps 3-5).
- API.md §2.2 headers: `Cache-Control: no-store, no-transform` on every /api/v1 response,
  the security headers, and no CORS headers.
- API.md §2.1.4: health is public.
"""

import re

import pytest

from conftest import API, JSON, Api, assert_error
from studio_db.config import Settings
from studio_db.routes import create_app


def test_health_returns_ok_and_version_without_a_session(test_app):
    anon = test_app.client()  # health is public (API.md §2.1.4)
    r = anon.get("/health")
    assert r.status_code == 200
    assert r.mimetype == JSON
    assert r.get_json() == {"status": "ok", "version": "1.1"}


def test_health_rejects_post_with_405_and_allow_header(api):
    r = api.client.post(API + "/health", json={})
    err = assert_error(r, 405, "method_not_allowed")
    assert "GET" in r.headers["Allow"] and "POST" not in r.headers["Allow"]
    assert "details" not in err


def test_unsupported_method_on_record_route_returns_405(api):
    r = api.request("PATCH", "/programs/anything", {})
    assert_error(r, 405, "method_not_allowed")
    assert set(r.headers["Allow"].split(", ")) >= {"GET", "PUT", "DELETE"}


@pytest.mark.parametrize("path", ["/nope", "/api/v2/health", "/api/v1/programs/", "/api/v1"])
def test_unknown_route_returns_404_json(api, path):
    assert_error(api.client.get(path), 404, "record_not_found")


def test_success_responses_have_json_content_type(api):
    r = api.post("/programs", {"name": "p", "source": "1"})
    assert r.status_code == 201 and r.mimetype == JSON


# ------------------------------------------------------------------ headers

SECURITY_HEADERS = {"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
                    "Referrer-Policy": "same-origin"}


def _assert_api_headers(r):
    assert r.headers.get("Cache-Control") == "no-store, no-transform", (r.status_code, dict(r.headers))
    for name, value in SECURITY_HEADERS.items():
        assert r.headers.get(name) == value, (name, r.status_code)
    assert not [h for h in r.headers.keys() if h.lower().startswith("access-control-")]


def test_every_api_response_is_no_store_with_security_headers(test_app, api):
    p = api.create_program()
    responses = {
        "public 200": test_app.client().get("/health"),
        "201": api.post("/programs", {"name": "q", "source": "1"}),
        "200": api.get(f"/programs/{p['id']}"),
        "list 200": api.get("/programs"),
        "400": api.post("/programs", {"name": ""}),
        "401": test_app.client().get("/programs"),
        "404": api.get("/programs/nope"),
        "405": api.client.post(API + "/health", json={}),
        "409": api.put(f"/programs/{p['id']}", {"name": "p", "source": "1"}, if_match='"9"'),
        "204": api.delete(f"/programs/{p['id']}", if_match='"1"'),
    }
    for label, r in responses.items():
        assert str(r.status_code) == label.split()[-1], label
        _assert_api_headers(r)
    assert responses["204"].get_data() == b""


def test_cors_preflight_is_never_approved(api):
    r = api.client.options(API + "/programs", headers={
        "Origin": "http://evil.example", "Access-Control-Request-Method": "POST"})
    assert not [h for h in r.headers.keys() if h.lower().startswith("access-control-")]


# ------------------------------------------------------------ content types

def test_post_without_content_type_returns_415(api):
    r = api.request("POST", "/programs", data=b'{"name": "p", "source": "1"}')
    assert_error(r, 415, "unsupported_media_type")


@pytest.mark.parametrize("ctype", ["text/plain", "application/x-www-form-urlencoded",
                                   "application/jsonx", "text/json"])
def test_post_with_wrong_content_type_returns_415(api, ctype):
    r = api.request("POST", "/programs", data=b'{"name": "p", "source": "1"}',
                    content_type=ctype)
    assert_error(r, 415, "unsupported_media_type")
    assert api.get("/programs").get_json()["items"] == []


def test_put_with_wrong_content_type_returns_415(api):
    p = api.create_program()
    r = api.request("PUT", f"/programs/{p['id']}", data=b"{}", content_type="text/plain",
                    if_match='"1"')
    assert_error(r, 415, "unsupported_media_type")


def test_json_content_type_with_charset_is_accepted(api):
    r = api.request("POST", "/programs", data=b'{"name": "p", "source": "1"}',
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
    r = api.request("POST", "/programs", data=raw, content_type=JSON)
    err = assert_error(r, 400, "invalid_request", location="body", problem="malformed")
    assert "field" not in err["details"]


@pytest.mark.parametrize("raw", [b"[]", b'"text"', b"42", b"null", b"true"])
def test_non_object_json_body_returns_400(api, raw):
    r = api.request("POST", "/collections", data=raw, content_type=JSON)
    assert_error(r, 400, "invalid_request", location="body", problem="malformed")


def test_body_over_1_mib_returns_413(api):
    big = b'{"name": "p", "source": "' + b"x" * (1024 * 1024) + b'"}'
    r = api.request("POST", "/programs", data=big, content_type=JSON)
    err = assert_error(r, 413, "payload_too_large")
    assert err["details"] == {"max": 1048576}


def test_oversized_body_is_413_even_with_wrong_content_type(api):
    r = api.request("POST", "/programs", data=b"x" * (1024 * 1024 + 1),
                    content_type="text/plain")
    assert_error(r, 413, "payload_too_large")


def test_get_and_delete_ignore_a_request_body(api):
    p = api.create_program()
    r = api.request("GET", f"/programs/{p['id']}", data=b"not json",
                    content_type="text/plain")
    assert r.status_code == 200
    r = api.request("DELETE", f"/programs/{p['id']}", data=b"not json",
                    content_type="text/plain", if_match='"1"')
    assert r.status_code == 204


# --------------------------------------------- apps built without TestApp

@pytest.fixture
def real_app(tmp_path):
    """create_app with its own defaults (real clock, its own DB and auth)."""
    settings = Settings.from_env({"STUDIO_DB_PATH": str(tmp_path / "real.sqlite3")})
    app = create_app(settings, rpc_app=None)
    app.config["TESTING"] = True
    yield app
    app.extensions["studio_db.db"].close()


def test_timestamps_from_real_clock_are_utc_iso8601_with_ms(real_app):
    api = Api(real_app.test_client(), real_app)  # real clock, not the test TickClock
    api.signup("alice")
    p = api.create_program(name="p", source="1")
    pattern = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z"
    assert re.fullmatch(pattern, p["created_at"])
    assert p["updated_at"] == p["created_at"]


class _ExplodingService:
    limits = {"MAX_BODY_BYTES": 1024}

    def list_programs(self, _owner_id, _args):
        raise RuntimeError("secret detail /home/someone/studio_db/store.py")


def test_unexpected_failure_returns_500_without_internal_details(test_app):
    # Same database and auth as test_app, but a service that raises.
    app = create_app(test_app.settings, db=test_app.db, service=_ExplodingService(),
                     auth=test_app.auth, rpc_app=None)
    app.config["TESTING"] = True
    api = Api(app.test_client(), app)
    api.signup("alice")
    r = api.get("/programs")
    err = assert_error(r, 500, "internal_error")
    text = r.get_data(as_text=True)
    assert "secret" not in text and "RuntimeError" not in text and "/home" not in text
    assert err == {"code": "internal_error", "message": "Internal server error"}
    _assert_api_headers(r)
