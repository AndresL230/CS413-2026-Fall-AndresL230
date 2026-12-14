"""Task 4 item 2: correct-password sign-in, generic equivalent failures for a
wrong password and an unknown username, fail-closed handling of malformed
verifier data, and re-hashing on sign-in (API.md §5.4, §8.3).

Test-only helpers used in this file (see TEST_ONLY_HELPERS):
- direct SQL UPDATE of accounts.verifier to inject malformed verifier data
  (the only way to create such data; no endpoint writes a verifier as given).
"""

import re
import sqlite3

import pytest
from argon2 import PasswordHasher

from conftest import DEFAULT_PASSWORD, JSON, SESSION_COOKIE, assert_error, make_password
from studio_auth import AuthConfig

TEST_ONLY_HELPERS = [
    "test_malformed_verifier_fails_closed_with_the_generic_401",          # SQL UPDATE
    "test_malformed_verifier_401_is_byte_identical_to_unknown_username",  # SQL UPDATE
]

PW = DEFAULT_PASSWORD
WRONG = make_password("wrong")
GENERIC_401 = {"error": {"code": "invalid_credentials",
                         "message": "Username or password is incorrect."}}
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{43}")


def rows(test_app, sql, params=()):
    conn = sqlite3.connect(str(test_app.db_path))
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def verifier(test_app, key):
    return rows(test_app, "SELECT verifier FROM accounts WHERE username_key = ?", (key,))[0][0]


def set_verifier(test_app, key, value):
    # TEST-ONLY HELPER: direct SQL tampering at the persistence boundary.
    conn = sqlite3.connect(str(test_app.db_path))
    try:
        with conn:
            cur = conn.execute("UPDATE accounts SET verifier = ? WHERE username_key = ?",
                               (value, key))
            assert cur.rowcount == 1
    finally:
        conn.close()


def anon(test_app):
    api = test_app.client()
    api.bootstrap_csrf()
    return api


def registered(test_app, username, password=PW):
    r = anon(test_app).register(username, password)
    assert r.status_code == 202, r.get_json()


def attempt(test_app, username, password, **kw):
    api = anon(test_app)
    return api.post("/auth/login", {"username": username, "password": password}, **kw)


def comparable(r):
    """Status, headers apart from Date, and the exact body bytes."""
    headers = sorted((k, v) for k, v in r.headers.items() if k.lower() != "date")
    return r.status_code, headers, r.get_data()


def session_cookie_set(r):
    return any(h.startswith(SESSION_COOKIE + "=") and not h.startswith(SESSION_COOKIE + "=;")
               for h in r.headers.getlist("Set-Cookie"))


# ---------------------------------------------------------------- success

def test_correct_password_signs_in(test_app):
    registered(test_app, "Grace")
    api = anon(test_app)
    r = api.login("grace", PW)
    assert r.status_code == 200
    assert r.mimetype == JSON
    body = r.get_json()
    assert set(body) == {"user", "csrf_token"}
    assert set(body["user"]) == {"id", "username"}
    assert re.fullmatch(r"usr_[0-9a-f]{16}", body["user"]["id"])
    assert body["user"]["username"] == "Grace"
    assert TOKEN_RE.fullmatch(body["csrf_token"])
    assert TOKEN_RE.fullmatch(api.cookie())
    assert api.get("/auth/me").get_json() == {"user": body["user"]}


def test_each_sign_in_gets_a_new_session_id_and_token(test_app):
    registered(test_app, "twice")
    a, b = anon(test_app), anon(test_app)
    ra, rb = a.login("twice"), b.login("twice")
    assert ra.status_code == rb.status_code == 200
    assert a.cookie() != b.cookie()
    assert ra.get_json()["csrf_token"] != rb.get_json()["csrf_token"]
    assert ra.get_json()["user"] == rb.get_json()["user"]


# ------------------------------------------------------- generic failures

def test_wrong_password_and_unknown_username_give_identical_401s(test_app):
    registered(test_app, "grace")
    wrong = attempt(test_app, "grace", WRONG)
    unknown = attempt(test_app, "nosuchuser", WRONG)
    assert wrong.status_code == 401
    assert wrong.mimetype == JSON
    assert wrong.get_json() == GENERIC_401
    assert comparable(wrong) == comparable(unknown)
    assert not session_cookie_set(wrong)


# Explicit ids: the passwords are generated per run and must not end up in test ids.
@pytest.mark.parametrize("username, password", [
    pytest.param("grace", WRONG, id="wrong-password"),
    pytest.param("GRACE", WRONG, id="existing-other-case"),
    pytest.param("  grace ", WRONG, id="existing-padded"),
    pytest.param("nosuchuser", WRONG, id="unknown"),
    pytest.param("nosuchuser", PW, id="unknown-with-someone-elses-password"),
    pytest.param("x!", PW, id="invalid-username-format"),
    pytest.param("", PW, id="empty-username"),
    pytest.param("a" * 200, PW, id="absurdly-long-username"),
    pytest.param("grace", PW + " ", id="one-extra-space"),
    pytest.param("grace", PW.upper(), id="password-other-case"),
])
def test_every_credential_failure_is_the_same_generic_401(test_app, username, password):
    registered(test_app, "grace")
    reference = attempt(test_app, "nosuchuser", WRONG)
    r = attempt(test_app, username, password)
    assert r.get_json() == GENERIC_401
    assert comparable(r) == comparable(reference)


def test_failed_sign_in_does_not_consume_the_anonymous_token(test_app):
    registered(test_app, "retry")
    api = anon(test_app)
    token = api.csrf_token
    assert api.post("/auth/login", {"username": "retry", "password": WRONG}).status_code == 401
    assert api.csrf_token == token
    assert api.post("/auth/login", {"username": "retry", "password": PW}).status_code == 200


@pytest.mark.parametrize("body, field, problem", [
    ({"password": PW}, "username", "required"),
    ({"username": "grace"}, "password", "required"),
    ({"username": ["grace"], "password": PW}, "username", "type"),
    ({"username": "grace", "password": 12345678901234567}, "password", "type"),
    ({"username": "grace", "password": PW, "remember_me": True}, "remember_me",
     "unknown_field"),
    ({"username": "grace", "password": PW, "user_id": "usr_0000000000000000"}, "user_id",
     "unknown_field"),
])
def test_login_only_shape_errors_are_400(test_app, body, field, problem):
    registered(test_app, "grace")
    r = anon(test_app).post("/auth/login", body)
    assert_error(r, 400, "invalid_request", location="body", field=field, problem=problem)
    assert not session_cookie_set(r)


# ------------------------------------------------- malformed verifier data

MALFORMED = [
    pytest.param("garbage", id="garbage"),
    pytest.param("", id="empty"),
    pytest.param("TRUNCATED", id="truncated-real-verifier"),
    pytest.param("$argon2id$v=19$m=19456,t=2,p=1$", id="argon2id-prefix-only"),
    pytest.param("$argon2id$v=19$m=19456,t=2,p=1$c2FsdHNhbHRzYWx0c2FsdA$", id="no-hash"),
    pytest.param("$argon2id$v=19$m=19456,t=2,p=1$c2FsdHNhbHQ$!!!notbase64!!!", id="bad-b64"),
    pytest.param("$argon2id$v=99$m=19456,t=2,p=1$c2FsdHNhbHQ$aGFzaGhhc2g", id="bad-version"),
    pytest.param("$2b$12$KIXQJxNqzq7a1ZpC5d1O4eN1e3vX8Gk4Zl3G2z0Yq6vHq1n9u3bS2",
                 id="bcrypt-unsupported"),
    pytest.param(PW, id="plaintext-password"),
]


@pytest.mark.parametrize("bad", MALFORMED)
def test_malformed_verifier_fails_closed_with_the_generic_401(test_app, bad):
    # TEST-ONLY HELPER: SQL UPDATE of the stored verifier.
    registered(test_app, "victim")
    if bad == "TRUNCATED":
        real = verifier(test_app, "victim")
        bad = real[: len(real) - 20]
    set_verifier(test_app, "victim", bad)

    r = attempt(test_app, "victim", PW)           # the correct password
    assert r.status_code == 401, r.get_data(as_text=True)
    assert r.get_json() == GENERIC_401
    assert not session_cookie_set(r)
    # Nothing was "repaired" or re-hashed from the malformed data.
    assert verifier(test_app, "victim") == bad
    # The app keeps working for other accounts.
    registered(test_app, "bystander")
    assert attempt(test_app, "bystander", PW).status_code == 200


def test_malformed_verifier_401_is_byte_identical_to_unknown_username(test_app):
    # TEST-ONLY HELPER: SQL UPDATE of the stored verifier.
    registered(test_app, "victim")
    set_verifier(test_app, "victim", "garbage")
    broken = attempt(test_app, "victim", PW)
    unknown = attempt(test_app, "nosuchuser", PW)
    assert comparable(broken) == comparable(unknown)


# ------------------------------------------------------------------ rehash

def test_sign_in_rehashes_a_verifier_made_with_older_parameters(make_app):
    old = make_app()
    registered(old, "rehash")
    v1 = verifier(old, "rehash")
    assert v1.startswith("$argon2id$v=19$m=19456,t=2,p=1$")

    # Same database, stronger configuration (a "restart" with new parameters).
    new = make_app(db_path=old.db_path,
                   auth_config=AuthConfig(argon2_time_cost=3, argon2_memory_kib=24576))

    # A failed sign-in never re-hashes.
    assert attempt(new, "rehash", WRONG).status_code == 401
    assert verifier(new, "rehash") == v1

    # A successful sign-in upgrades and saves the verifier in the same request.
    assert attempt(new, "rehash", PW).status_code == 200
    v2 = verifier(new, "rehash")
    assert v2 != v1
    assert v2.startswith("$argon2id$v=19$m=24576,t=3,p=1$")
    assert PasswordHasher().verify(v2, PW)

    # Already current: the next sign-in leaves it alone.
    assert attempt(new, "rehash", PW).status_code == 200
    assert verifier(new, "rehash") == v2


def test_current_parameters_are_not_rehashed_on_sign_in(test_app):
    registered(test_app, "steady")
    v1 = verifier(test_app, "steady")
    assert attempt(test_app, "steady", PW).status_code == 200
    assert verifier(test_app, "steady") == v1


# ---------------------------------------------------- session-bound token

def test_signed_in_browser_may_sign_in_again_with_its_session_token(test_app):
    registered(test_app, "first")
    registered(test_app, "second")
    api = anon(test_app)
    assert api.login("first").status_code == 200
    # The session-bound token plus its valid session cookie is accepted (§7.3 b).
    r = api.login("second")
    assert r.status_code == 200, r.get_json()
    assert api.get("/auth/me").get_json()["user"]["username"] == "second"
