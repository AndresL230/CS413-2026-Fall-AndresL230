"""Public-deployment settings (Assign10 bonus; API.md §3, §6.3, §7.4, §9).

The public site runs server.py on 127.0.0.1 behind a Cloudflare named tunnel,
in HTTPS mode, with STUDIO_CLIENT_IP_HEADER=CF-Connecting-IP. Behind the
tunnel every request arrives from 127.0.0.1, so without that header every
visitor would share one throttle client key, and 20 failed sign-ins from
anyone would block sign-in for everyone.

Covered here:
- STUDIO_CLIENT_IP_HEADER: off by default (a spoofed header is ignored);
  when on, trusted only from a loopback peer, and only when it holds exactly
  one IP address; header names are validated at startup.
- HTTPS deployment settings together: __Host- cookies with Secure, the exact
  public origin accepted, any other origin rejected, bad origin lists refused.
- The real server.py: served by waitress (no Werkzeug development server),
  answers /api/v1/health, refuses a non-loopback host without secure cookies
  and a bad header name (exit 2), and stops promptly on SIGTERM.

Throttle tests go through the real app over HTTP with the real clock: every
assertion happens within the first 30 s block, so no fake clock is needed.
Client addresses are set with `environ_base={"REMOTE_ADDR": ...}`.

TEST_ONLY_HELPERS (test harness, not mocks of the application):
- free_port() and the `server` helper below start and stop the real
  server.py as a subprocess with a temporary database.
"""

import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from conftest import DEFAULT_PASSWORD, assert_error, make_password
from studio_db import routes
from studio_db.config import ConfigError, Settings

TEST_ONLY_HELPERS = [
    # free_port() + real server.py subprocess
    "test_server_py_is_served_by_waitress_and_stops_on_sigterm",
    "test_server_py_exits_2_on_configuration_errors",
]

HERE = Path(__file__).resolve().parent
SOLUTION = HERE.parent
LAMBDA3_DIR = Path(os.environ.get("LAMBDA3_DIR",
                                  SOLUTION.parent.parent / "07" / "LAMBDA3")).resolve()

HEADER = "CF-Connecting-IP"
PUBLIC_ORIGIN = "https://lambda.andresl.dev"
LOOPBACK = "127.0.0.1"         # cloudflared's address as the app sees it
REMOTE = "10.0.0.5"            # a non-loopback peer
IP_A = "203.0.113.7"           # visitor addresses (documentation ranges)
IP_B = "198.51.100.23"
IP_C = "192.0.2.44"
PW = DEFAULT_PASSWORD
WRONG = make_password("wrong")
ON = {"STUDIO_CLIENT_IP_HEADER": HEADER}


# ------------------------------------------------------------------ helpers

def login(t, username, password, *, peer=LOOPBACK, client_ip=None, origin=...):
    """One sign-in attempt from a fresh browser.

    `peer` is the TCP peer (REMOTE_ADDR); `client_ip` is sent as CF-Connecting-IP.
    """
    api = t.client()
    api.bootstrap_csrf()
    headers = {} if client_ip is None else {HEADER: client_ip}
    return api.post("/auth/login", {"username": username, "password": password},
                    headers=headers, origin=origin,
                    environ_base={"REMOTE_ADDR": peer})


def make_account(t, username):
    # Registered from a throwaway address so register throttling never interferes.
    api = t.client()
    api.bootstrap_csrf()
    r = api.post("/auth/register", {"username": username, "password": PW},
                 environ_base={"REMOTE_ADDR": "192.0.2.250"})
    assert r.status_code == 202, r.get_json()


def fail_many(t, count, *, peer=LOOPBACK, client_ips=(None,), prefix="nobody"):
    """`count` failed sign-ins with distinct unknown usernames (so the 5-failure
    account+client key never blocks first), cycling through `client_ips`."""
    for i in range(count):
        ip = client_ips[i % len(client_ips)]
        r = login(t, f"{prefix}{i}", WRONG, peer=peer, client_ip=ip)
        assert_error(r, 401, "invalid_credentials")


def client_ip_for(app, header_name, peer, headers):
    """_client_ip() for one request with this peer address and these headers."""
    with app.test_request_context("/", environ_base={"REMOTE_ADDR": peer},
                                  headers=headers):
        return routes._client_ip(header_name)


# ------------------------------------------------ setting off (the default)

def test_client_ip_header_is_off_by_default(make_app):
    t = make_app()
    assert t.settings.client_ip_header == ""
    assert Settings.from_env({}).client_ip_header == ""
    assert Settings.from_env({"STUDIO_CLIENT_IP_HEADER": "  "}).client_ip_header == ""


def test_off_by_default_a_spoofed_header_is_ignored(make_app):
    t = make_app()
    make_account(t, "victim")
    # 20 failures "from" 20 different header addresses, all from one peer:
    # they share the peer's client key, which is now blocked.
    spoofed = [f"203.0.113.{i}" for i in range(1, 21)]
    fail_many(t, 20, client_ips=spoofed)
    for ip in (IP_B, "203.0.113.200", None):
        r = login(t, "victim", PW, client_ip=ip)
        assert_error(r, 429, "rate_limited")
    # A different peer is not affected.
    assert login(t, "victim", PW, peer="10.9.9.9").status_code == 200


def test_off_by_default_x_forwarded_for_is_not_trusted(make_app):
    t = make_app()
    make_account(t, "victim")
    for i in range(20):
        api = t.client()
        api.bootstrap_csrf()
        r = api.post("/auth/login", {"username": f"x{i}", "password": WRONG},
                     headers={"X-Forwarded-For": f"203.0.113.{i + 1}"})
        assert_error(r, 401, "invalid_credentials")
    assert_error(login(t, "victim", PW), 429, "rate_limited")


# ------------------------------------------- setting on, loopback peer

def test_on_each_header_address_gets_its_own_client_key(make_app):
    t = make_app(settings_env=ON)
    make_account(t, "victim")
    # An attacker behind the tunnel: 20 failures from header address A.
    fail_many(t, 20, client_ips=[IP_A])
    # A is blocked for every account (client key) ...
    assert_error(login(t, "victim", PW, client_ip=IP_A), 429, "rate_limited")
    assert_error(login(t, "someone-else", WRONG, client_ip=IP_A), 429, "rate_limited")
    # ... but a visitor at B, arriving over the same tunnel connection
    # address, is not: wrong passwords are 401, and the owner signs in.
    assert_error(login(t, "someone-else", WRONG, client_ip=IP_B), 401,
                 "invalid_credentials")
    assert login(t, "victim", PW, client_ip=IP_B).status_code == 200
    # Requests without the header fall back to the peer key, which is separate too.
    assert login(t, "victim", PW).status_code == 200


def test_on_attacker_at_a_cannot_lock_victim_at_b_out_of_sign_in(make_app):
    t = make_app(settings_env=ON)
    make_account(t, "victim")
    # The attacker aims at the victim's account and at the client-address key.
    for _ in range(5):
        assert_error(login(t, "victim", WRONG, client_ip=IP_A), 401, "invalid_credentials")
    assert_error(login(t, "victim", WRONG, client_ip=IP_A), 429, "rate_limited")
    fail_many(t, 15, client_ips=[IP_A], prefix="spray")
    assert_error(login(t, "unrelated", WRONG, client_ip=IP_A), 429, "rate_limited")
    # The victim, from B, signs in normally.
    r = login(t, "victim", PW, client_ip=IP_B)
    assert r.status_code == 200, r.get_json()


def test_on_account_plus_client_blocking_still_works_per_header_address(make_app):
    t = make_app(settings_env=ON)
    make_account(t, "victim")
    for _ in range(5):
        assert_error(login(t, "victim", WRONG, client_ip=IP_A), 401, "invalid_credentials")
    # (victim, A) is blocked, even for the correct password.
    assert_error(login(t, "victim", PW, client_ip=IP_A), 429, "rate_limited")
    # (victim, C) is a separate key: four more failures are still 401 ...
    for _ in range(4):
        assert_error(login(t, "victim", WRONG, client_ip=IP_C), 401, "invalid_credentials")
    # ... and the fifth blocks (victim, C) too, while B is unaffected.
    assert_error(login(t, "victim", WRONG, client_ip=IP_C), 401, "invalid_credentials")
    assert_error(login(t, "victim", PW, client_ip=IP_C), 429, "rate_limited")
    assert login(t, "victim", PW, client_ip=IP_B).status_code == 200
    # A's block on another account does not exist: only (victim, A) was blocked.
    make_account(t, "other")
    assert login(t, "other", PW, client_ip=IP_A).status_code == 200


def test_on_header_is_trusted_from_ipv6_loopback_peer(make_app):
    t = make_app(settings_env=ON)
    make_account(t, "victim")
    fail_many(t, 20, peer="::1", client_ips=[IP_A])
    assert_error(login(t, "victim", PW, peer="::1", client_ip=IP_A), 429, "rate_limited")
    assert login(t, "victim", PW, peer="::1", client_ip=IP_B).status_code == 200


# --------------------------------------- setting on, non-loopback peer

def test_on_header_is_ignored_from_a_non_loopback_peer(make_app):
    t = make_app(settings_env=ON)
    make_account(t, "victim")
    # A remote peer cannot spread its failures over invented addresses ...
    spoofed = [f"203.0.113.{i}" for i in range(1, 21)]
    fail_many(t, 20, peer=REMOTE, client_ips=spoofed)
    # ... nor escape its own block by claiming another address.
    for ip in (IP_B, IP_C, LOOPBACK, None):
        assert_error(login(t, "victim", PW, peer=REMOTE, client_ip=ip), 429, "rate_limited")
    # Traffic through the tunnel is not affected by the remote peer's block.
    assert login(t, "victim", PW, client_ip=IP_B).status_code == 200


@pytest.mark.parametrize("peer", [REMOTE, "192.168.1.20", "2001:db8::5", "unknown"])
def test_client_ip_from_non_loopback_peers_is_the_peer(make_app, peer):
    t = make_app(settings_env=ON)
    assert client_ip_for(t.app, HEADER, peer, {HEADER: IP_A}) == peer


# ------------------------------------------------------- header values

@pytest.mark.parametrize("headers", [
    {},                                         # missing
    {HEADER: ""},                               # empty
    {HEADER: "   "},                            # blank
    {HEADER: "1.2.3.4, 5.6.7.8"},               # a list
    {HEADER: "1.2.3.4,5.6.7.8"},
    {HEADER: "1.2.3.4,"},
    [(HEADER, "1.2.3.4"), (HEADER, "5.6.7.8")],  # repeated header (joined with ", ")
    {HEADER: "not-an-ip"},
    {HEADER: "1.2.3"},
    {HEADER: "256.1.1.1"},
    {HEADER: "1.2.3.4:5678"},                   # address with port
    {HEADER: "[2001:db8::1]"},                  # bracketed IPv6
    {HEADER: "[2001:db8::1]:443"},
    {HEADER: "2001:db8::1/64"},                 # a network, not an address
    {HEADER: "example.com"},
    {"X-Forwarded-For": "1.2.3.4"},             # other proxy headers stay untrusted
    {"X-Real-IP": "1.2.3.4"},
    {"Forwarded": "for=1.2.3.4"},
], ids=lambda h: repr(h))
@pytest.mark.parametrize("peer", [LOOPBACK, "::1", "127.0.0.2"])
def test_malformed_or_missing_header_falls_back_to_the_peer(make_app, headers, peer):
    t = make_app(settings_env=ON)
    assert client_ip_for(t.app, HEADER, peer, headers) == peer


@pytest.mark.parametrize("value, expected", [
    ("203.0.113.7", "203.0.113.7"),
    (" 203.0.113.7 ", "203.0.113.7"),
    ("2001:db8::1", "2001:db8::1"),
    ("2001:DB8:0:0:0:0:0:1", "2001:db8::1"),        # one address, one key
    ("2001:0db8::0001", "2001:db8::1"),
    ("::ffff:203.0.113.7", "203.0.113.7"),          # IPv4-mapped IPv6 -> IPv4
    ("::1", "::1"),                                 # a valid single address
    ("127.0.0.1", "127.0.0.1"),
])
def test_single_ip_values_are_used_in_canonical_form(make_app, value, expected):
    t = make_app(settings_env=ON)
    assert client_ip_for(t.app, HEADER, LOOPBACK, {HEADER: value}) == expected


def test_header_name_is_matched_case_insensitively(make_app):
    t = make_app(settings_env={"STUDIO_CLIENT_IP_HEADER": "cf-connecting-ip"})
    assert client_ip_for(t.app, "cf-connecting-ip", LOOPBACK, {HEADER: IP_A}) == IP_A


def test_malformed_header_value_shares_the_peer_key_over_http(make_app):
    t = make_app(settings_env=ON)
    make_account(t, "victim")
    fail_many(t, 20, client_ips=["1.2.3.4, 5.6.7.8", "not-an-ip", "", None])
    # All 20 landed on the peer key (127.0.0.1); real header addresses did not.
    assert_error(login(t, "victim", PW, client_ip="bogus"), 429, "rate_limited")
    assert_error(login(t, "victim", PW), 429, "rate_limited")
    assert login(t, "victim", PW, client_ip=IP_A).status_code == 200


# ------------------------------------------------------- header name

@pytest.mark.parametrize("name", [
    "Bad:Name", "a b", "CF_Connecting_IP", "CF-Connecting-IP:", "X\tIp", "ÄB", "a,b", "a;b",
])
def test_bad_header_name_is_a_config_error(name):
    with pytest.raises(ConfigError, match="STUDIO_CLIENT_IP_HEADER"):
        Settings.from_env({"STUDIO_CLIENT_IP_HEADER": name})


@pytest.mark.parametrize("name", ["CF-Connecting-IP", "X-Real-IP", "True-Client-IP", "x1"])
def test_good_header_names_are_accepted(name):
    assert Settings.from_env({"STUDIO_CLIENT_IP_HEADER": f" {name} "}).client_ip_header == name


def test_bad_header_name_given_as_an_override_is_refused():
    with pytest.raises(ConfigError, match="STUDIO_CLIENT_IP_HEADER"):
        Settings.from_env({}, client_ip_header="Bad:Name")


# ------------------------------------------- HTTPS deployment settings

HTTPS_ENV = {"STUDIO_SECURE_COOKIES": "1", "STUDIO_ALLOWED_ORIGINS": PUBLIC_ORIGIN, **ON}


def test_https_deployment_settings_work_together(make_app):
    t = make_app(settings_env=HTTPS_ENV)
    assert t.settings.allowed_origins == frozenset({PUBLIC_ORIGIN})
    assert t.settings.session_cookie == "__Host-session"

    api = t.client()
    api.bootstrap_csrf()
    body = {"username": "public", "password": PW}
    r = api.post("/auth/register", body, origin=PUBLIC_ORIGIN, headers={HEADER: IP_A})
    assert r.status_code == 202, r.get_json()

    r = api.post("/auth/login", body, origin=PUBLIC_ORIGIN, headers={HEADER: IP_A})
    assert r.status_code == 200, r.get_json()
    api.csrf_token = r.get_json()["csrf_token"]
    session = [h for h in r.headers.getlist("Set-Cookie") if h.startswith("__Host-session=")]
    assert len(session) == 1
    attrs = [a.strip().lower() for a in session[0].split(";")[1:]]
    assert "secure" in attrs and "httponly" in attrs and "path=/" in attrs
    assert "samesite=strict" in attrs and not any(a.startswith("domain") for a in attrs)
    assert not any(h.startswith("lambda_session=") for h in r.headers.getlist("Set-Cookie"))

    # The public origin with the token: accepted.
    r = api.post("/programs", {"name": "hello", "source": "1 + 2"}, origin=PUBLIC_ORIGIN)
    assert r.status_code == 201, r.get_json()

    # The loopback development origin is not allowed in this deployment.
    r = api.post("/programs", {"name": "nope", "source": "1"}, origin="http://127.0.0.1:8000")
    assert_error(r, 403, "origin_rejected")
    r = api.post("/programs", {"name": "nope", "source": "1"}, origin="http://lambda.andresl.dev")
    assert_error(r, 403, "origin_rejected")
    # Nothing was created by the rejected requests.
    names = [p["name"] for p in api.get("/programs").get_json()["items"]]
    assert names == ["hello"]

    # Sign-in from the loopback origin is rejected too.
    other = t.client()
    other.bootstrap_csrf()
    r = other.post("/auth/login", body, origin="http://127.0.0.1:8000")
    assert_error(r, 403, "origin_rejected")


@pytest.mark.parametrize("origins", [
    "https://lambda.andresl.dev/",
    "*",
    "https://*.andresl.dev",
    "https://lambda.andresl.dev,*",
    "lambda.andresl.dev",
])
def test_bad_public_origin_lists_are_refused(origins):
    with pytest.raises(ConfigError, match="STUDIO_ALLOWED_ORIGINS"):
        Settings.from_env({"STUDIO_SECURE_COOKIES": "1", "STUDIO_ALLOWED_ORIGINS": origins})


# ---------------------------------------------------- real server.py

def free_port():  # TEST-ONLY HELPER
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def server_env(tmp_path, **extra):
    return {
        **os.environ,
        "PYTHONDONTWRITEBYTECODE": "1",
        "STUDIO_HOST": "127.0.0.1",
        "STUDIO_DB_PATH": str(tmp_path / "studio.sqlite3"),
        "STUDIO_ALLOWED_ORIGINS": "",
        "STUDIO_SECURE_COOKIES": "",
        "STUDIO_CLIENT_IP_HEADER": "",
        "LAMBDA3_DIR": str(LAMBDA3_DIR),
        **extra,
    }


@pytest.mark.skipif(not (LAMBDA3_DIR / "lambda3.py").is_file(),
                    reason=f"LAMBDA3 (lambda3.py) not found in {LAMBDA3_DIR}")
def test_server_py_is_served_by_waitress_and_stops_on_sigterm(tmp_path):
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    log_path = tmp_path / "server.log"
    env = server_env(tmp_path, STUDIO_PORT=str(port), STUDIO_CLIENT_IP_HEADER=HEADER)
    with open(log_path, "w") as log:
        proc = subprocess.Popen([sys.executable, str(SOLUTION / "server.py")], cwd=SOLUTION,
                                env=env, stdout=log, stderr=subprocess.STDOUT,
                                start_new_session=True)
    try:
        deadline = time.monotonic() + 30
        while True:
            assert proc.poll() is None, f"server.py exited early:\n{log_path.read_text()}"
            try:
                with urllib.request.urlopen(base + "/api/v1/health", timeout=2) as resp:
                    status, server_header = resp.status, resp.headers.get("Server", "")
                break
            except (OSError, urllib.error.URLError):
                pass
            assert time.monotonic() < deadline, f"no answer on {base}:\n{log_path.read_text()}"
            time.sleep(0.1)
        assert status == 200
        assert "Werkzeug" not in server_header

        started = time.monotonic()
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=10) == 0
        assert time.monotonic() - started < 6
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
        try:
            os.killpg(proc.pid, signal.SIGKILL)  # anything left in its group
        except ProcessLookupError:
            pass

    text = log_path.read_text()
    assert "development server" not in text.lower(), text
    assert "Running on" not in text and "Debugger" not in text, text
    assert "INFO waitress: Serving on" in text, text
    assert "LAMBDA-studio listening on" in text
    assert f"{HEADER} header, trusted from loopback peers only" in text
    assert "LAMBDA-studio stopped" in text
    assert "GET /api/v1/health" not in text  # no access log


@pytest.mark.parametrize("extra, message", [
    ({"STUDIO_HOST": "0.0.0.0"}, "STUDIO_SECURE_COOKIES"),
    ({"STUDIO_CLIENT_IP_HEADER": "Bad:Name"}, "STUDIO_CLIENT_IP_HEADER"),
    ({"STUDIO_CLIENT_IP_HEADER": "a b"}, "STUDIO_CLIENT_IP_HEADER"),
    ({"STUDIO_SECURE_COOKIES": "1", "STUDIO_ALLOWED_ORIGINS": PUBLIC_ORIGIN + "/"},
     "STUDIO_ALLOWED_ORIGINS"),
])
def test_server_py_exits_2_on_configuration_errors(tmp_path, extra, message):
    env = server_env(tmp_path, STUDIO_PORT=str(free_port()), **extra)
    proc = subprocess.run([sys.executable, str(SOLUTION / "server.py")], cwd=SOLUTION,
                          env=env, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "configuration error" in proc.stderr and message in proc.stderr
    assert "Serving on" not in proc.stdout + proc.stderr
    assert not (tmp_path / "studio.sqlite3").exists()
