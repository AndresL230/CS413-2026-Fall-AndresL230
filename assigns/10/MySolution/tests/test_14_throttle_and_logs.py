"""Task 4 item 9 (throttling) and the logging half of item 4 (no password,
verifier, session ID, or CSRF token in any log record) (API.md §5.4, §9).

Throttle tests run against the real app through HTTP; time is moved with a
FakeMonotonic auth clock, and client addresses are set per request with the
test client's `environ_base={"REMOTE_ADDR": ...}`.

Test-only helpers used in this file (see TEST_ONLY_HELPERS):
- FakeMonotonic (conftest) as `auth_clock`: every throttle test.
- Direct SQL UPDATE of a verifier, and monkeypatch of a service method to
  raise: the log-capture test (to drive the malformed-verifier and
  unexpected-exception paths).
- studio_db.logsafety unit tests use a private in-memory logging handler.
"""

import json
import logging
import sqlite3

import pytest

from conftest import (
    DEFAULT_PASSWORD,
    SESSION_COOKIE,
    FakeMonotonic,
    assert_error,
)
from studio_auth import AuthConfig
from studio_db import logsafety

TEST_ONLY_HELPERS = [
    # FakeMonotonic auth_clock
    "test_login_blocks_after_five_failures_per_account_and_address",
    "test_correct_password_while_blocked_still_gets_429",
    "test_unknown_usernames_are_throttled_identically",
    "test_block_expires_when_retry_after_has_passed",
    "test_block_doubles_per_failure_and_is_capped_at_900_seconds",
    "test_rejected_429_requests_are_not_counted_and_do_not_extend_the_block",
    "test_failures_from_one_address_never_block_the_account_from_another",
    "test_successful_sign_in_clears_only_the_account_key",
    "test_client_address_key_blocks_after_20_failures_and_success_does_not_reset_it",
    "test_register_account_key_blocks_after_five_attempts",
    "test_register_address_key_blocks_after_ten_attempts",
    "test_register_policy_failures_count_but_shape_errors_do_not",
    "test_password_change_blocks_after_five_wrong_current_passwords",
    "test_password_change_policy_errors_are_not_counted",
    "test_password_change_account_key_is_per_client_address",
    "test_password_change_address_key_blocks_after_20_failures",
    "test_unauthenticated_attack_never_locks_the_account_permanently",
    # FakeMonotonic + SQL UPDATE of a verifier + monkeypatch of a service method
    "test_logs_never_contain_passwords_verifiers_session_ids_or_csrf_tokens",
]

PW = DEFAULT_PASSWORD
PW2 = "harbor lantern quiet violet 58"
WRONG = "definitely not the password 9"
HOME = "127.0.0.1"          # the test client's default REMOTE_ADDR
ATTACKER = "10.0.0.66"
VICTIM_IP = "10.0.0.2"
RATE_LIMITED = "Too many attempts. Try again later."


# ------------------------------------------------------------------ helpers

@pytest.fixture
def clock():
    return FakeMonotonic()  # TEST-ONLY HELPER


@pytest.fixture
def tapp(make_app, clock):
    # TEST-ONLY HELPER: every test that takes `tapp` runs on the FakeMonotonic clock.
    return make_app(auth_clock=clock)


def anon(t):
    api = t.client()
    api.bootstrap_csrf()
    return api


def at(ip):
    return {"environ_base": {"REMOTE_ADDR": ip}}


def login(t, username, password=PW, ip=HOME):
    return anon(t).post("/auth/login", {"username": username, "password": password}, **at(ip))


def register(t, username, password=PW, ip=HOME, **extra):
    body = {"username": username, "password": password, **extra}
    return anon(t).post("/auth/register", body, **at(ip))


def change(api, current, new, ip=HOME):
    r = api.put("/auth/password", {"current_password": current, "new_password": new}, **at(ip))
    if r.status_code == 200:
        api.csrf_token = r.get_json()["csrf_token"]
    return r


def make_account(t, username):
    # Registered from a throwaway address so register throttling never interferes.
    r = register(t, username, ip="192.0.2.1")
    assert r.status_code == 202, r.get_json()


def assert_429(r, retry_after=None):
    err = assert_error(r, 429, "rate_limited")
    assert err["message"] == RATE_LIMITED
    seconds = int(r.headers["Retry-After"])
    assert r.headers["Retry-After"] == str(seconds)
    assert err["details"] == {"retry_after": seconds}
    assert 0 < seconds <= 900
    if retry_after is not None:
        assert seconds == retry_after, seconds
    assert not any(h.startswith(SESSION_COOKIE + "=") for h in r.headers.getlist("Set-Cookie"))
    return seconds


def fail_login(t, username, times, ip=HOME):
    for _ in range(times):
        r = login(t, username, WRONG, ip)
        assert_error(r, 401, "invalid_credentials")


# ------------------------------------------------------------ sign-in

def test_login_blocks_after_five_failures_per_account_and_address(tapp):
    make_account(tapp, "victim")
    fail_login(tapp, "victim", 5)
    assert_429(login(tapp, "victim", WRONG), retry_after=30)


def test_correct_password_while_blocked_still_gets_429(tapp):
    make_account(tapp, "victim")
    fail_login(tapp, "victim", 5)
    assert_429(login(tapp, "victim", PW), retry_after=30)


def test_unknown_usernames_are_throttled_identically(tapp):
    fail_login(tapp, "ghost", 5)
    assert_429(login(tapp, "ghost", WRONG), retry_after=30)


def test_block_expires_when_retry_after_has_passed(tapp, clock):
    make_account(tapp, "victim")
    fail_login(tapp, "victim", 5)
    clock.advance(29)
    assert_429(login(tapp, "victim", PW), retry_after=1)
    clock.advance(1)
    assert login(tapp, "victim", PW).status_code == 200


def test_block_doubles_per_failure_and_is_capped_at_900_seconds(tapp, clock):
    make_account(tapp, "victim")
    fail_login(tapp, "victim", 5)
    block = assert_429(login(tapp, "victim", PW), retry_after=30)
    for expected in (60, 120, 240, 480, 900):
        clock.advance(block)
        fail_login(tapp, "victim", 1)                 # counted: n grows by one
        block = assert_429(login(tapp, "victim", PW), retry_after=expected)
    # n - T = 5 is the cap: 30 * 2**5 = 960 would exceed it, 900 is used.
    assert block == 900
    clock.advance(899)
    assert_429(login(tapp, "victim", PW), retry_after=1)
    clock.advance(1)
    # The longest block ends 900 s after the last counted failure; the key is forgotten.
    assert login(tapp, "victim", PW).status_code == 200
    fail_login(tapp, "victim", 4)
    assert login(tapp, "victim", PW).status_code == 200


def test_rejected_429_requests_are_not_counted_and_do_not_extend_the_block(tapp, clock):
    make_account(tapp, "victim")
    fail_login(tapp, "victim", 5)                      # blocked until t0 + 30
    for wait, remaining in ((10, 20), (10, 10), (5, 5)):
        clock.advance(wait)
        for _ in range(5):
            assert_429(login(tapp, "victim", WRONG), retry_after=remaining)
    clock.advance(5)                                   # t0 + 30: the original end
    fail_login(tapp, "victim", 1)                      # counted: n = 6, not 6 + 15
    assert_429(login(tapp, "victim", PW), retry_after=60)


def test_failures_from_one_address_never_block_the_account_from_another(tapp):
    make_account(tapp, "victim")
    fail_login(tapp, "victim", 5, ip=ATTACKER)
    assert_429(login(tapp, "victim", PW, ip=ATTACKER))
    # The real owner, elsewhere, is unaffected, and so are their own failures' counts.
    assert login(tapp, "victim", PW, ip=VICTIM_IP).status_code == 200
    assert_error(login(tapp, "victim", WRONG, ip=VICTIM_IP), 401, "invalid_credentials")
    assert login(tapp, "victim", PW, ip=VICTIM_IP).status_code == 200
    assert_429(login(tapp, "victim", PW, ip=ATTACKER))


def test_successful_sign_in_clears_only_the_account_key(tapp):
    make_account(tapp, "victim")
    fail_login(tapp, "victim", 4)
    assert login(tapp, "victim", PW).status_code == 200     # clears (victim, ip)
    fail_login(tapp, "victim", 4)                           # n = 4 again: not blocked
    assert login(tapp, "victim", PW).status_code == 200


def test_client_address_key_blocks_after_20_failures_and_success_does_not_reset_it(tapp):
    make_account(tapp, "mine")
    make_account(tapp, "theirs")
    for i in range(19):                    # 19 different names: account keys stay at 1
        assert_error(login(tapp, f"guess{i}", WRONG, ATTACKER), 401, "invalid_credentials")
    # Signing in to one's own account does not reset the address counter.
    assert login(tapp, "mine", PW, ATTACKER).status_code == 200
    assert_error(login(tapp, "guess19", WRONG, ATTACKER), 401, "invalid_credentials")
    # 20 failures: every account is now blocked from this address only.
    assert_429(login(tapp, "theirs", PW, ATTACKER), retry_after=30)
    assert_429(login(tapp, "mine", PW, ATTACKER), retry_after=30)
    assert login(tapp, "theirs", PW, VICTIM_IP).status_code == 200


# ---------------------------------------------------------- registration

def test_register_account_key_blocks_after_five_attempts(tapp):
    for _ in range(5):                      # first creates, the rest are "taken"
        assert register(tapp, "regflood").status_code == 202
    assert_429(register(tapp, "regflood"), retry_after=30)
    assert_429(register(tapp, "REGFLOOD "), retry_after=30)   # same trimmed lowercase key
    assert register(tapp, "regflood", ip=VICTIM_IP).status_code == 202
    assert register(tapp, "different").status_code == 202


def test_register_address_key_blocks_after_ten_attempts(tapp, clock):
    for i in range(10):
        assert register(tapp, f"name{i}").status_code == 202
    assert_429(register(tapp, "name10"), retry_after=30)
    assert register(tapp, "name10", ip=VICTIM_IP).status_code == 202
    clock.advance(30)
    assert register(tapp, "name11").status_code == 202


def test_register_policy_failures_count_but_shape_errors_do_not(tapp):
    for _ in range(12):                     # body-shape errors come before the throttle
        r = register(tapp, "shapes", extra_field="x")
        assert_error(r, 400, "invalid_request", problem="unknown_field")
    assert register(tapp, "shapes").status_code == 202
    for _ in range(4):                      # policy errors come after it and count
        r = register(tapp, "policy", "too short")
        assert_error(r, 400, "invalid_request", problem="too_short")
    assert register(tapp, "policy").status_code == 202      # 5th counted attempt
    assert_429(register(tapp, "policy"))


# ------------------------------------------------------- password change

def test_password_change_blocks_after_five_wrong_current_passwords(tapp, clock):
    api = tapp.user("changer")
    for _ in range(5):
        r = change(api, WRONG, PW2)
        assert_error(r, 400, "invalid_request", field="current_password", problem="incorrect")
    assert_429(change(api, PW, PW2), retry_after=30)
    assert api.get("/auth/me").status_code == 200       # still signed in
    assert login(tapp, "changer", PW, VICTIM_IP).status_code == 200   # unchanged
    clock.advance(30)
    assert change(api, PW, PW2).status_code == 200


def test_password_change_policy_errors_are_not_counted(tapp):
    api = tapp.user("policy")
    for _ in range(8):
        r = change(api, PW, "correct horse battery staple")
        assert_error(r, 400, "invalid_request", field="new_password", problem="blocklisted")
    assert change(api, PW, PW2).status_code == 200


def test_password_change_account_key_is_per_client_address(tapp):
    api = tapp.user("roamer")
    for _ in range(5):
        assert change(api, WRONG, PW2, ip=ATTACKER).status_code == 400
    assert_429(change(api, PW, PW2, ip=ATTACKER))
    assert change(api, PW, PW2, ip=VICTIM_IP).status_code == 200


def test_password_change_address_key_blocks_after_20_failures(tapp):
    users = [tapp.user(f"pw{i}") for i in range(6)]
    for api in users[:5]:
        for _ in range(4):                  # 4 per account: account keys stay below 5
            assert change(api, WRONG, PW2, ip=ATTACKER).status_code == 400
    assert_429(change(users[5], PW, PW2, ip=ATTACKER), retry_after=30)
    assert change(users[5], PW, PW2, ip=VICTIM_IP).status_code == 200


# ------------------------------------------------- no permanent lockout

def test_unauthenticated_attack_never_locks_the_account_permanently(tapp, clock):
    make_account(tapp, "victim")
    longest = 0
    statuses = set()
    # Three hours of a guess every 15 seconds from one address.
    for step in range(720):
        r = login(tapp, "victim", WRONG, ATTACKER)
        statuses.add(r.status_code)
        if r.status_code == 429:
            longest = max(longest, assert_429(r))
        else:
            assert_error(r, 401, "invalid_credentials")
        if step % 120 == 0:                 # every 30 minutes the owner signs in elsewhere
            assert login(tapp, "victim", PW, VICTIM_IP).status_code == 200
        clock.advance(15)
    assert statuses == {401, 429}
    # Bounded by 900 s; the first probe after the 900 s block starts lands 15 s in.
    assert 885 <= longest <= 900
    # Once the attacker stops, even the attacker's address recovers within 900 s.
    clock.advance(900)
    assert login(tapp, "victim", PW, ATTACKER).status_code == 200


# ------------------------------------------------------------------- logs

SECRET_LOGGERS = ("", "werkzeug", "studio_auth", "studio_db", "studio_db.routes", "flask.app")


def record_texts(records):
    fmt = logging.Formatter("%(name)s %(levelname)s %(message)s")
    for rec in records:
        yield fmt.format(rec) + "\n" + repr(rec.msg) + "\n" + repr(rec.args)


class Secrets:
    """Collects every credential value seen in responses or storage."""

    def __init__(self):
        self.values = set()

    def track(self, resp):
        for header in resp.headers.getlist("Set-Cookie"):
            value = header.split(";", 1)[0].partition("=")[2]
            if value:
                self.values.add(value)
        body = resp.get_json(silent=True)
        if isinstance(body, dict) and body.get("csrf_token"):
            self.values.add(body["csrf_token"])
        return resp

    def add_verifiers(self, t):
        conn = sqlite3.connect(str(t.db_path))
        try:
            self.values.update(v for (v,) in conn.execute("SELECT verifier FROM accounts"))
        finally:
            conn.close()


def test_logs_never_contain_passwords_verifiers_session_ids_or_csrf_tokens(
        make_app, clock, caplog, monkeypatch):
    caplog.set_level(logging.DEBUG)
    for name in SECRET_LOGGERS[1:]:
        caplog.set_level(logging.DEBUG, logger=name)
    t = make_app(auth_clock=clock)
    s = Secrets()
    passwords = [PW, PW2, WRONG, "too short pw!", "correct horse battery staple"]

    # register, login, failed login, CSRF failures, password change
    api = t.client()
    s.track(api.bootstrap_csrf())
    s.track(api.register("logger"))
    s.track(api.register("logger", PW2))                         # duplicate
    s.track(api.register("other", "too short pw!"))
    s.track(api.post("/auth/login", {"username": "logger", "password": WRONG}))
    s.track(api.post("/auth/login", {"username": "ghost", "password": WRONG}))
    s.track(api.post("/auth/login", {"username": "logger", "password": PW}, csrf=None))
    s.track(api.post("/auth/login", {"username": "logger", "password": PW},
                     origin="http://evil.example"))
    s.track(api.login("logger"))
    s.add_verifiers(t)
    s.track(api.post("/programs", {"name": "p", "source": "1"}, csrf="x" * 43))
    s.track(api.post("/programs", {"name": "p", "source": "1"}, csrf=None))
    s.track(api.put("/auth/password", {"current_password": WRONG, "new_password": PW2}))
    s.track(api.put("/auth/password", {"current_password": PW,
                                       "new_password": "correct horse battery staple"}))
    r = s.track(api.put("/auth/password", {"current_password": PW, "new_password": PW2}))
    assert r.status_code == 200
    api.csrf_token = r.get_json()["csrf_token"]
    s.add_verifiers(t)

    # rate limiting
    for _ in range(6):
        s.track(api.post("/auth/login", {"username": "logger", "password": WRONG},
                         environ_base={"REMOTE_ADDR": ATTACKER}))

    # malformed verifier (TEST-ONLY HELPER: SQL UPDATE)
    assert anon(t).register("broken").status_code == 202
    s.add_verifiers(t)
    tampered = "$argon2id$v=19$m=19456,t=2,p=1$dHJ1bmNhdGVk"
    conn = sqlite3.connect(str(t.db_path))
    with conn:
        conn.execute("UPDATE accounts SET verifier = ? WHERE username_key = 'broken'",
                     (tampered,))
    conn.close()
    s.values.add(tampered)
    assert_error(s.track(anon(t).login("broken")), 401, "invalid_credentials")
    warnings = [rec for rec in caplog.records
                if rec.levelno >= logging.WARNING and rec.name == "studio_auth"]
    assert warnings, "the malformed verifier must be logged (without the verifier)"

    # re-hash on sign-in with stronger parameters (same database, "restart")
    stronger = make_app(db_path=t.db_path, auth_clock=clock,
                        auth_config=AuthConfig(argon2_time_cost=3))
    fresh = stronger.client()
    s.track(fresh.bootstrap_csrf())
    s.track(fresh.login("logger", PW2))
    s.add_verifiers(stronger)
    assert any("re-hashed" in rec.getMessage() for rec in caplog.records)

    # an unexpected exception inside a request (TEST-ONLY HELPER: monkeypatch)
    sid, token = api.cookie(), api.csrf_token

    def explode(*args, **kwargs):
        raise RuntimeError("boom " + " ".join([PW, PW2, sid, token, tampered]))

    service = t.app.extensions["studio_db.service"]
    monkeypatch.setattr(service, "create_program", explode)
    r = s.track(api.post("/programs", {"name": "p", "source": "1", "description": PW}))
    assert_error(r, 500, "internal_error")
    assert "boom" not in r.get_data(as_text=True)
    assert any(rec.levelno >= logging.ERROR and "RuntimeError" in rec.getMessage()
               for rec in caplog.records)

    s.track(api.post("/auth/logout"))
    s.values.add(sid)

    # Check every captured record.
    assert len(s.values) >= 8
    texts = list(record_texts(caplog.records))
    assert texts
    for text in texts:
        for secret in [*passwords, *s.values]:
            assert secret not in text, text[:200]
        assert "$argon2" not in text and "argon2id$" not in text, text[:200]


# ----------------------------------------------- studio_db.logsafety.redact

@pytest.mark.parametrize("text, secret, expected_fragment", [
    ("sent lambda_session=SECRETSESSIONVALUE to /api", "SECRETSESSIONVALUE",
     "lambda_session=[redacted]"),
    ("cookie pair lambda_csrf=CTXSECRET; Path=/", "CTXSECRET", "lambda_csrf=[redacted]"),
    ("https mode __Host-session=HOSTSECRET", "HOSTSECRET", "__Host-session=[redacted]"),
    ("https mode __Host-csrf=HOSTCSRF", "HOSTCSRF", "__Host-csrf=[redacted]"),
    ("Cookie: lambda_session=abc; other=1", "abc; other=1", "Cookie: [redacted]"),
    ("Set-Cookie: lambda_session=abcdef; HttpOnly", "abcdef", "Set-Cookie: [redacted]"),
    ("X-CSRF-Token: TOKENVALUE123", "TOKENVALUE123", "X-CSRF-Token: [redacted]"),
    ("x-csrf-token=TOKENVALUE123", "TOKENVALUE123", "x-csrf-token=[redacted]"),
    ("Authorization: Bearer abc.def", "abc.def", "Authorization: [redacted]"),
    ('{"username": "ann", "password": "hunter2 pass"}', "hunter2 pass",
     '"password": "[redacted]"'),
    ('{"current_password": "old one", "new_password": "new one"}', "old one",
     '"current_password": "[redacted]"'),
    ('{"current_password": "old one", "new_password": "new one"}', "new one",
     '"new_password": "[redacted]"'),
    ('{"csrf_token": "tok-123"}', "tok-123", '"csrf_token": "[redacted]"'),
    ('{"verifier": "v-123"}', "v-123", '"verifier": "[redacted]"'),
    ('{"session_id": "s-123"}', "s-123", '"session_id": "[redacted]"'),
    ('{"password": "with \\"escaped\\" quotes"}', "escaped", '"password": "[redacted]"'),
    ("verifier $argon2id$v=19$m=19456,t=2,p=1$c2FsdA$aGFzaA end",
     "c2FsdA$aGFzaA", "$argon2[redacted] end"),
    ("old $argon2i$v=19$m=4096,t=3,p=1$c2FsdA$aGFzaA", "c2FsdA", "$argon2[redacted]"),
    ("old $argon2d$v=19$m=4096,t=3,p=1$c2FsdA$aGFzaA", "c2FsdA", "$argon2[redacted]"),
])
def test_redact_removes_credentials(text, secret, expected_fragment):
    out = logsafety.redact(text)
    assert secret not in out
    assert expected_fragment in out


@pytest.mark.parametrize("text", [
    "POST /api/v1/auth/login 401",
    "unexpected RuntimeError while handling POST /api/v1/programs",
    '{"username": "ann", "name": "prog"}',
    "password verification for account usr_0123456789abcdef failed",
    "",
])
def test_redact_leaves_ordinary_text_alone(text):
    assert logsafety.redact(text) == text


def test_redact_keeps_non_secret_json_members():
    text = json.dumps({"username": "ann", "password": "pw-secret-value", "source": "1 + 2"})
    out = logsafety.redact(text)
    assert "pw-secret-value" not in out
    assert '"username": "ann"' in out and '"source": "1 + 2"' in out


def _record(msg, *args, exc=None):
    exc_info = None
    if exc is not None:
        try:
            raise exc
        except type(exc):
            import sys
            exc_info = sys.exc_info()
    return logging.LogRecord("test_14", logging.ERROR, __file__, 1, msg, args or None, exc_info)


def test_redacting_filter_cleans_message_and_args():
    rec = _record("request body %s", '{"password": "pw-secret-value"}')
    assert logsafety.RedactingFilter().filter(rec) is True
    assert "pw-secret-value" not in rec.getMessage()
    assert rec.args is None
    assert rec.getMessage() == 'request body {"password": "[redacted]"}'


def test_redacting_filter_drops_exception_text_but_keeps_its_type():
    rec = _record("failed for %s", "usr_0123456789abcdef",
                  exc=ValueError("echoed input lambda_session=SESSIONSECRET"))
    assert logsafety.RedactingFilter().filter(rec) is True
    assert rec.exc_info is None and rec.exc_text is None
    assert rec.getMessage() == "failed for usr_0123456789abcdef [ValueError]"
    assert "SESSIONSECRET" not in logging.Formatter().format(rec)


def test_redacting_filter_leaves_clean_records_untouched():
    rec = _record("plain message %d", 3)
    assert logsafety.RedactingFilter().filter(rec) is True
    assert rec.getMessage() == "plain message 3"


def test_install_attaches_one_filter_to_every_handler():
    logger = logging.Logger("test_14.install")      # standalone, not in the manager
    handlers = [logging.NullHandler(), logging.NullHandler()]
    for h in handlers:
        logger.addHandler(h)
    flt = logsafety.install(logger)
    logsafety.install(logger)                       # idempotent
    for h in handlers:
        assert [f for f in h.filters if isinstance(f, logsafety.RedactingFilter)] == [flt]
