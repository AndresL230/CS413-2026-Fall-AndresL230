"""Task 4 items 3 and 4: session creation and cookie flags, rotation at
sign-in, idle and absolute expiry, sign-out and password-change revocation,
restart behavior; identical rejection of missing, malformed, unknown, expired,
and revoked sessions; no credential disclosure in responses (API.md §6, §7.3,
§8).

Test-only helpers used in this file (see TEST_ONLY_HELPERS):
- FakeMonotonic (conftest) passed as `auth_clock`, to move session time
  forward without sleeping.
"""

import os
import re
import secrets
import sqlite3

import pytest

from conftest import (
    CSRF_COOKIE,
    DEFAULT_PASSWORD,
    JSON,
    SESSION_COOKIE,
    FakeMonotonic,
    assert_error,
    make_password,
)

TEST_ONLY_HELPERS = [
    "test_idle_timeout_is_1800_seconds_and_requests_refresh_it",               # FakeMonotonic
    "test_csrf_bootstrap_does_not_refresh_last_activity",                      # FakeMonotonic
    "test_absolute_lifetime_is_43200_seconds_even_with_activity",              # FakeMonotonic
    "test_password_change_rotation_keeps_the_absolute_lifetime",               # FakeMonotonic
    "test_rejected_sessions_all_get_the_identical_401",                        # FakeMonotonic
    "test_anonymous_csrf_context_expires_after_900_seconds",                   # FakeMonotonic
]

PW = DEFAULT_PASSWORD
PW2 = make_password("pw2")
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{43}")


# ------------------------------------------------------------------ helpers

def parse_set_cookies(resp):
    """{name: (value, {attribute_lowercase: value or True}, raw_header)}"""
    out = {}
    for header in resp.headers.getlist("Set-Cookie"):
        pair, *attrs = [p.strip() for p in header.split(";")]
        name, _, value = pair.partition("=")
        parsed = {}
        for a in attrs:
            k, sep, v = a.partition("=")
            parsed[k.strip().lower()] = v.strip() if sep else True
        out[name] = (value, parsed, header)
    return out


def is_clearing(attrs):
    return attrs.get("max-age") == "0"


def anon(test_app):
    api = test_app.client()
    api.bootstrap_csrf()
    return api


def with_cookie(test_app, value, name=SESSION_COOKIE):
    """A new browser holding only the given cookie value."""
    api = test_app.client()
    if value is not None:
        api.client.set_cookie(name, value)
    return api


def me_status(test_app, session_id):
    return with_cookie(test_app, session_id).get("/auth/me").status_code


def change_password(api, current, new):
    r = api.put("/auth/password", {"current_password": current, "new_password": new})
    if r.status_code == 200:
        api.csrf_token = r.get_json()["csrf_token"]
    return r


# ------------------------------------------------------------- cookie flags

def test_session_cookie_flags_on_loopback_http(test_app):
    api = test_app.client()
    assert api.register("flags").status_code == 202
    r = api.login("flags")
    assert r.status_code == 200
    cookies = parse_set_cookies(r)

    value, attrs, raw = cookies[SESSION_COOKIE]
    assert TOKEN_RE.fullmatch(value)
    assert value == api.cookie()
    assert attrs.get("httponly") is True
    assert attrs.get("samesite") == "Strict"
    assert attrs.get("path") == "/"
    assert "domain" not in attrs
    assert "secure" not in attrs                 # loopback HTTP mode
    assert "max-age" not in attrs and "expires" not in attrs  # browser-session cookie
    assert raw == f"{SESSION_COOKIE}={value}; HttpOnly; Path=/; SameSite=Strict"

    # The anonymous CSRF context cookie is cleared at sign-in.
    _, csrf_attrs, _ = cookies[CSRF_COOKIE]
    assert cookies[CSRF_COOKIE][0] == ""
    assert is_clearing(csrf_attrs)
    assert csrf_attrs.get("path") == "/" and csrf_attrs.get("httponly") is True
    assert api.cookie(CSRF_COOKIE) is None


def test_anonymous_csrf_cookie_flags(test_app):
    r = test_app.client().get("/auth/csrf")
    assert r.status_code == 200
    body = r.get_json()
    assert body["scope"] == "anonymous" and body["expires_in"] == 900
    cookies = parse_set_cookies(r)
    assert set(cookies) == {CSRF_COOKIE}
    value, attrs, _ = cookies[CSRF_COOKIE]
    assert value and value != body["csrf_token"]
    assert attrs.get("max-age") == "900"
    assert attrs.get("httponly") is True
    assert attrs.get("samesite") == "Strict"
    assert attrs.get("path") == "/"
    assert "domain" not in attrs and "secure" not in attrs


def test_https_mode_uses_host_prefixed_secure_cookies(make_app):
    t = make_app(settings_env={"STUDIO_SECURE_COOKIES": "1"})
    api = t.client()

    r = api.get("/auth/csrf")
    cookies = parse_set_cookies(r)
    assert set(cookies) == {"__Host-csrf"}
    _, attrs, _ = cookies["__Host-csrf"]
    assert attrs.get("secure") is True and attrs.get("path") == "/"
    assert "domain" not in attrs and attrs.get("max-age") == "900"
    api.csrf_token = r.get_json()["csrf_token"]

    assert api.register("secure").status_code == 202
    r = api.login("secure")
    assert r.status_code == 200, r.get_json()
    cookies = parse_set_cookies(r)
    assert SESSION_COOKIE not in cookies and CSRF_COOKIE not in cookies
    value, attrs, raw = cookies["__Host-session"]
    assert TOKEN_RE.fullmatch(value)
    assert raw == f"__Host-session={value}; Secure; HttpOnly; Path=/; SameSite=Strict"
    assert is_clearing(cookies["__Host-csrf"][1])
    assert cookies["__Host-csrf"][1].get("secure") is True

    assert api.get("/auth/me").status_code == 200
    r = api.post("/auth/logout")
    assert r.status_code == 204
    value, attrs, _ = parse_set_cookies(r)["__Host-session"]
    assert value == "" and is_clearing(attrs) and attrs.get("secure") is True


def test_session_id_is_never_written_to_the_database_file(test_app):
    api = test_app.user("diskcheck")
    api.create_program("p")
    sid, token = api.cookie(), api.csrf_token
    blob = b""
    for suffix in ("", "-wal", "-shm", "-journal"):
        path = str(test_app.db_path) + suffix
        if os.path.exists(path):
            with open(path, "rb") as f:
                blob += f.read()
    assert blob
    assert sid.encode() not in blob
    assert token.encode() not in blob


# ------------------------------------------------------- rotation at sign-in

def test_sign_in_rotates_and_revokes_the_presented_session(test_app):
    for name in ("first", "second"):
        assert anon(test_app).register(name).status_code == 202
    api = anon(test_app)
    assert api.login("first").status_code == 200
    s1, t1 = api.cookie(), api.csrf_token

    r = api.login("second")        # presents s1 with its session-bound token
    assert r.status_code == 200
    s2, t2 = api.cookie(), api.csrf_token
    assert s2 != s1 and t2 != t1

    assert me_status(test_app, s1) == 401          # presented session revoked
    assert me_status(test_app, s2) == 200
    # The old session's token does not work with the new session.
    r = api.post("/programs", {"name": "p", "source": "1"}, csrf=t1)
    assert_error(r, 403, "csrf_failed")


def test_sign_in_with_a_planted_session_cookie_gets_a_fresh_id(test_app):
    # Session fixation: the attacker plants their own valid session cookie in the
    # victim's browser. The victim's sign-in must not keep or reuse it.
    attacker = test_app.user("attacker")
    planted = attacker.cookie()
    assert anon(test_app).register("victim").status_code == 202

    victim = with_cookie(test_app, planted)
    victim.bootstrap_csrf()      # with a valid session this is the attacker's session token
    r = victim.login("victim")
    assert r.status_code == 200
    assert victim.cookie() != planted
    assert victim.get("/auth/me").get_json()["user"]["username"] == "victim"
    assert me_status(test_app, planted) == 401     # the planted session was revoked


def test_sign_in_with_an_unknown_planted_cookie_gets_a_fresh_id(test_app):
    assert anon(test_app).register("victim").status_code == 202
    planted = secrets.token_urlsafe(32)
    victim = with_cookie(test_app, planted)
    victim.bootstrap_csrf()
    assert victim.login("victim").status_code == 200
    assert victim.cookie() != planted
    assert me_status(test_app, planted) == 401


def test_sign_in_deletes_the_anonymous_csrf_context(test_app):
    assert anon(test_app).register("ctx").status_code == 202
    api = anon(test_app)
    anon_token, context_id = api.csrf_token, api.cookie(CSRF_COOKIE)
    assert context_id
    assert api.login("ctx").status_code == 200
    assert api.cookie(CSRF_COOKIE) is None

    # Replaying the old context cookie and its token is rejected server-side.
    replay = with_cookie(test_app, context_id, CSRF_COOKIE)
    r = replay.post("/auth/register", {"username": "late", "password": PW}, csrf=anon_token)
    assert_error(r, 403, "csrf_failed")
    r = replay.post("/auth/login", {"username": "ctx", "password": PW}, csrf=anon_token)
    assert_error(r, 403, "csrf_failed")
    # And the anonymous token is not a session token either.
    r = api.post("/programs", {"name": "p", "source": "1"}, csrf=anon_token)
    assert_error(r, 403, "csrf_failed")


# ------------------------------------------------------------------ expiry

def test_idle_timeout_is_1800_seconds_and_requests_refresh_it(make_app):
    clock = FakeMonotonic()  # TEST-ONLY HELPER
    t = make_app(auth_clock=clock)
    api = t.user("idle")
    for _ in range(3):
        clock.advance(1799)
        assert api.get("/auth/me").status_code == 200   # refreshes last_activity
    clock.advance(1799)
    assert api.get("/programs").status_code == 200       # library GETs refresh too
    clock.advance(1800)
    r = api.get("/auth/me")
    assert_error(r, 401, "authentication_required")
    assert is_clearing(parse_set_cookies(r)[SESSION_COOKIE][1])


def test_csrf_bootstrap_does_not_refresh_last_activity(make_app):
    clock = FakeMonotonic()  # TEST-ONLY HELPER
    t = make_app(auth_clock=clock)
    api = t.user("bootstrap")
    clock.advance(1000)
    r = api.get("/auth/csrf")
    assert r.get_json() == {"csrf_token": api.csrf_token, "scope": "session"}
    clock.advance(800)            # 1800 s since the last authenticated request
    assert_error(api.get("/auth/me"), 401, "authentication_required")


def test_absolute_lifetime_is_43200_seconds_even_with_activity(make_app):
    clock = FakeMonotonic()  # TEST-ONLY HELPER
    t = make_app(auth_clock=clock)
    api = t.user("absolute")
    elapsed = 0
    while elapsed + 1700 < 43199:
        clock.advance(1700)
        elapsed += 1700
        assert api.get("/auth/me").status_code == 200
    clock.advance(43199 - elapsed)
    assert api.get("/auth/me").status_code == 200        # 1 s before the limit
    clock.advance(1)
    assert_error(api.get("/auth/me"), 401, "authentication_required")
    # The account itself still works.
    assert anon(t).login("absolute").status_code == 200


def test_anonymous_csrf_context_expires_after_900_seconds(make_app):
    clock = FakeMonotonic()  # TEST-ONLY HELPER
    t = make_app(auth_clock=clock)
    early, late = anon(t), anon(t)
    clock.advance(899)
    assert early.register("early").status_code == 202
    clock.advance(1)
    assert_error(late.register("late"), 403, "csrf_failed")


# ------------------------------------------------------------- sign-out

def test_logout_revokes_the_session_server_side(test_app):
    api = test_app.user("bye")
    sid, token = api.cookie(), api.csrf_token
    r = api.post("/auth/logout")
    assert r.status_code == 204
    assert r.get_data() == b""
    value, attrs, _ = parse_set_cookies(r)[SESSION_COOKIE]
    assert value == "" and is_clearing(attrs) and attrs.get("path") == "/"
    assert api.cookie() is None

    # Replaying the old cookie (as if the browser had kept it) is rejected.
    replay = with_cookie(test_app, sid)
    assert_error(replay.get("/auth/me"), 401, "authentication_required")
    r = replay.post("/programs", {"name": "p", "source": "1"}, csrf=token)
    assert_error(r, 401, "authentication_required")
    r = replay.post("/auth/logout", csrf=token)
    assert_error(r, 401, "authentication_required")
    # A new anonymous token is available and sign-in works again.
    again = anon(test_app)
    assert again.login("bye").status_code == 200


def test_logout_only_revokes_its_own_session(test_app):
    a = test_app.user("multi")
    b = anon(test_app)
    assert b.login("multi").status_code == 200
    assert a.post("/auth/logout").status_code == 204
    assert b.get("/auth/me").status_code == 200


# ------------------------------------------------------ password change

def test_password_change_rotates_current_and_revokes_other_sessions(test_app):
    a = test_app.user("rotator")
    b = anon(test_app)
    assert b.login("rotator").status_code == 200
    other_user = test_app.user("bystander")
    a_sid, a_token, b_sid = a.cookie(), a.csrf_token, b.cookie()

    r = change_password(a, PW, PW2)
    assert r.status_code == 200
    value, attrs, _ = parse_set_cookies(r)[SESSION_COOKIE]
    assert TOKEN_RE.fullmatch(value) and value != a_sid
    assert attrs.get("httponly") is True and attrs.get("samesite") == "Strict"
    assert a.cookie() == value
    assert a.csrf_token != a_token

    assert me_status(test_app, a_sid) == 401       # previous ID stops at once
    assert me_status(test_app, b_sid) == 401       # other session revoked
    assert a.get("/auth/me").status_code == 200    # rotated session retained
    assert other_user.get("/auth/me").status_code == 200   # other accounts untouched

    # The previous CSRF token is dead; the new one works.
    r = a.post("/programs", {"name": "p", "source": "1"}, csrf=a_token)
    assert_error(r, 403, "csrf_failed")
    a.create_program("after-change")


def test_password_change_rotation_keeps_the_absolute_lifetime(make_app):
    clock = FakeMonotonic()  # TEST-ONLY HELPER
    t = make_app(auth_clock=clock)
    api = t.user("keepabs")
    elapsed = 0
    while elapsed + 1700 < 43000:
        clock.advance(1700)
        elapsed += 1700
        assert api.get("/auth/me").status_code == 200
    assert change_password(api, PW, PW2).status_code == 200
    clock.advance(43200 - elapsed)
    assert_error(api.get("/auth/me"), 401, "authentication_required")


# ------------------------------------------------------------------ restart

def test_restart_rejects_old_cookies_but_accounts_and_data_survive(make_app):
    first = make_app()
    api = first.user("restart")
    program = api.create_program("kept", "1 + 2")
    sid = api.cookie()

    second = make_app(db_path=first.db_path)    # new process on the same database
    replay = with_cookie(second, sid)
    r = replay.get("/auth/me")
    assert_error(r, 401, "authentication_required")
    assert is_clearing(parse_set_cookies(r)[SESSION_COOKIE][1])

    fresh = anon(second)
    assert fresh.login("restart").status_code == 200
    assert fresh.user == api.user
    got = fresh.get(f"/programs/{program['id']}")
    assert got.status_code == 200 and got.get_json()["program"] == program


def test_restart_invalidates_the_old_csrf_token(make_app):
    first = make_app()
    api = first.user("restarttoken")
    second = make_app(db_path=first.db_path)
    fresh = anon(second)
    assert fresh.login("restarttoken").status_code == 200
    r = fresh.post("/programs", {"name": "p", "source": "1"}, csrf=api.csrf_token)
    assert_error(r, 403, "csrf_failed")


# ------------------------------------------- item 4: rejection is uniform

REJECT_KINDS = [
    "missing", "empty", "malformed-short", "malformed-long", "malformed-chars", "unknown",
    "expired", "revoked", "superseded-by-sign-in", "superseded-by-password-change",
]


def presented_cookie(t, clock, kind):
    """Return the session cookie value for a rejected-session scenario (None = no cookie)."""
    if kind == "missing":
        return None
    if kind == "empty":
        return ""
    if kind == "malformed-short":
        return "a" * 42
    if kind == "malformed-long":
        return "a" * 44
    if kind == "malformed-chars":
        return "!" * 43
    if kind == "unknown":
        return secrets.token_urlsafe(32)
    api = t.user()
    sid = api.cookie()
    if kind == "expired":
        clock.advance(1800)
    elif kind == "revoked":
        assert api.post("/auth/logout").status_code == 204
    elif kind == "superseded-by-sign-in":
        assert api.login(api.user["username"]).status_code == 200
    elif kind == "superseded-by-password-change":
        assert change_password(api, PW, PW2).status_code == 200
    return sid


@pytest.mark.parametrize("kind", REJECT_KINDS)
def test_rejected_sessions_all_get_the_identical_401(make_app, kind):
    clock = FakeMonotonic()  # TEST-ONLY HELPER (for the "expired" case)
    t = make_app(auth_clock=clock)
    reference = t.client().get("/auth/me")
    assert_error(reference, 401, "authentication_required")
    assert not reference.headers.getlist("Set-Cookie")
    reference_body = reference.get_data()

    sid = presented_cookie(t, clock, kind)
    requests = [
        ("GET", "/auth/me", None),
        ("GET", "/programs", None),
        ("GET", "/collections/col_0000000000000000", None),
        ("POST", "/programs", {"name": "p", "source": "1"}),
        ("PUT", "/programs/prg_0000000000000000", {"name": "p", "source": "1"}),
        ("DELETE", "/collections/col_0000000000000000", None),
        ("POST", "/auth/logout", None),
        ("PUT", "/auth/password", {"current_password": PW, "new_password": PW2}),
    ]
    for method, path, body in requests:
        api = with_cookie(t, sid)
        api.csrf_token = secrets.token_urlsafe(32)
        r = api.request(method, path, body)
        assert r.status_code == 401, (kind, method, path, r.get_data(as_text=True))
        assert r.mimetype == JSON
        assert r.get_data() == reference_body, (kind, method, path)
        assert "Location" not in r.headers            # never a redirect to a page
        cookies = parse_set_cookies(r)
        if sid is None:
            assert cookies == {}
        else:
            value, attrs, _ = cookies[SESSION_COOKIE]
            assert value == "" and is_clearing(attrs) and attrs.get("path") == "/"
            assert api.cookie() is None


def test_csrf_bootstrap_with_an_invalid_session_cookie_clears_it(test_app):
    api = with_cookie(test_app, secrets.token_urlsafe(32))
    r = api.get("/auth/csrf")
    assert r.status_code == 200
    assert r.get_json()["scope"] == "anonymous"
    cookies = parse_set_cookies(r)
    assert is_clearing(cookies[SESSION_COOKIE][1])
    assert cookies[CSRF_COOKIE][0]


# ---------------------------------------- item 4: nothing secret is disclosed

def test_me_returns_exactly_id_and_username(test_app):
    api = test_app.user("Exact_Name")
    r = api.get("/auth/me")
    assert r.status_code == 200
    body = r.get_json()
    assert body == {"user": {"id": api.user["id"], "username": "Exact_Name"}}
    assert set(body) == {"user"} and set(body["user"]) == {"id", "username"}
    assert not r.headers.getlist("Set-Cookie")
    assert r.headers.get("Cache-Control") == "no-store, no-transform"


def test_no_auth_response_discloses_passwords_verifiers_session_ids_or_context_ids(test_app):
    seen = []   # (label, response)

    def rec(label, resp):
        seen.append((label, resp))
        return resp

    wrong = make_password("wrong")
    bad_new = "scanner scanner 2026!"        # blocklisted (username)
    passwords = [PW, PW2, wrong, bad_new, "short secret!", "scanner2 scanner2!"]

    api = test_app.client()
    rec("csrf-anon", api.get("/auth/csrf"))
    api.csrf_token = seen[-1][1].get_json()["csrf_token"]
    rec("register", api.post("/auth/register", {"username": "scanner", "password": PW}))
    rec("register-dup", api.post("/auth/register", {"username": "SCANNER", "password": PW2}))
    rec("register-short", api.post("/auth/register",
                                   {"username": "other", "password": "short secret!"}))
    rec("register-blocked", api.post("/auth/register",
                                     {"username": "scanner2", "password": "scanner2 scanner2!"}))
    rec("login-wrong", api.post("/auth/login", {"username": "scanner", "password": wrong}))
    rec("login-unknown", api.post("/auth/login", {"username": "ghost", "password": wrong}))
    rec("login-csrf-fail", api.post("/auth/login", {"username": "scanner", "password": PW},
                                    csrf=None))
    r = rec("login", api.post("/auth/login", {"username": "scanner", "password": PW}))
    api.csrf_token = r.get_json()["csrf_token"]
    rec("csrf-session", api.get("/auth/csrf"))
    rec("me", api.get("/auth/me"))
    rec("pw-wrong-current", api.put("/auth/password",
                                    {"current_password": wrong, "new_password": PW2}))
    rec("pw-blocked", api.put("/auth/password",
                              {"current_password": PW, "new_password": bad_new}))
    rec("pw-csrf-fail", api.put("/auth/password",
                                {"current_password": PW, "new_password": PW2}, csrf=None))
    old_sid = api.cookie()
    r = rec("pw-change", api.put("/auth/password",
                                 {"current_password": PW, "new_password": PW2}))
    api.csrf_token = r.get_json()["csrf_token"]
    stale = with_cookie(test_app, old_sid)
    rec("me-stale", stale.get("/auth/me"))
    rec("logout-csrf-fail", api.post("/auth/logout", csrf=None))
    rec("logout", api.post("/auth/logout"))
    rec("me-after-logout", api.get("/auth/me"))

    # Collect every secret value that crossed the wire or was stored.
    session_ids, context_ids, tokens = set(), set(), set()
    for _, resp in seen:
        for name, (value, _, _) in parse_set_cookies(resp).items():
            if value:
                (session_ids if name == SESSION_COOKIE else context_ids).add(value)
        body = resp.get_json(silent=True) or {}
        if isinstance(body, dict) and "csrf_token" in body:
            tokens.add(body["csrf_token"])
    conn = sqlite3.connect(str(test_app.db_path))
    try:
        verifiers = [v for (v,) in conn.execute("SELECT verifier FROM accounts")]
    finally:
        conn.close()
    assert len(session_ids) == 2 and context_ids and len(tokens) >= 3 and verifiers

    token_routes = {"csrf-anon", "csrf-session", "login", "pw-change"}
    for label, resp in seen:
        text = resp.get_data(as_text=True)
        headers = "\n".join(f"{k}: {v}" for k, v in resp.headers.items()
                            if k.lower() != "set-cookie")
        for secret in [*passwords, *verifiers, *session_ids, *context_ids]:
            assert secret not in text, (label, "body")
            assert secret not in headers, (label, "headers")
        assert "$argon2" not in text and "argon2" not in text.lower(), label
        # CSRF tokens appear only as the csrf_token member of the issuing routes.
        body = resp.get_json(silent=True)
        if label in token_routes:
            assert set(body) <= {"csrf_token", "scope", "expires_in", "user"}
            text = text.replace(body["csrf_token"], "")
        for token in tokens:
            assert token not in text, (label, "token")
            assert token not in headers, (label, "token header")
        # Each Set-Cookie carries only its own cookie's value.
        for name, (value, _, raw) in parse_set_cookies(resp).items():
            for secret in session_ids | context_ids | tokens:
                if secret != value:
                    assert secret not in raw, (label, name)
