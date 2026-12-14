#!/usr/bin/env python3
"""Outside checks for the public LAMBDA-studio deployment (Assign10).

Runs the spec's outside checks against a running deployment over the public
URL, the way a browser would reach it, and prints one PASS/FAIL/SKIP line per
check with the HTTP status codes seen. Standard library only.

Usage
-----
    python deploy/public_check.py https://lambda.andresl.dev
    python deploy/public_check.py https://lambda.andresl.dev --cleanup
    python deploy/public_check.py https://lambda.andresl.dev --save-state
    #   ... restart deploy/run-public.sh (Ctrl-C, start it again) ...
    python deploy/public_check.py https://lambda.andresl.dev --after-restart

    # local test only: plain HTTP on loopback
    python deploy/public_check.py http://127.0.0.1:8765 --allow-http

Checks (a full run)
-------------------
 1. TLS: the handshake succeeds and the certificate verifies for the host
    (urllib and ssl verify by default). GET / (redirects followed), /signin
    and /presentation are 200 HTML over HTTPS. The / -> /signin step for a
    signed-out visitor is done by the studio's script, not by an HTTP
    redirect, so the check confirms both pages are served.
 2. GET /api/v1/health is 200.
 3. Two throwaway accounts (chk_<hex>, random passwords) register (202 each)
    and sign in (200 each). The session cookie must be __Host-session with
    Secure, HttpOnly, SameSite=Strict, Path=/, no Domain and no expiry; the
    anonymous CSRF cookie must be __Host-csrf with the same flags.
 4. Account A creates a program (201), reads it back (200, ETag equal to
    "<revision>"), and lists programs (200, the program is listed).
 5. With no cookie, GET /api/v1/programs is 401 authentication_required.
 6. Account B gets 404 for A's program ID, with a body byte-identical to its
    404 for a made-up ID; B's DELETE of A's program is 404 and changes nothing.
 7. A's POST /api/v1/programs with a wrong CSRF token, with no token, with a
    foreign Origin and with no Origin are all 403 (csrf_failed /
    origin_rejected), and A's list shows that nothing was created.
 8. Persistence across a restart, in two phases (see below).
 9. --cleanup deletes the program this run created.
10. Both sessions sign out (204) and the signed-out cookie then gets 401.

Persistence across a restart (two phases)
-----------------------------------------
Phase 1, ``--save-state [FILE]``: a full run that keeps account A signed in
and keeps its program, then writes FILE (default ~/lambda-studio/check-state.json)
with mode 600: the base URL, A's username and password, the program's ID,
revision and source, and A's session cookie. This is the one place the script
writes a credential, because phase 2 must sign in again as A. FILE must be
outside the git repository and must not exist yet. Only its path is printed.

Then restart the deployment: Ctrl-C deploy/run-public.sh and start it again.

Phase 2, ``--after-restart [FILE]``: checks health; checks that A's OLD
session cookie now gets 401 (sessions live in server memory and end on every
restart); signs in again as A; checks that the program is still there with the
same revision and source; deletes it (204, then 404); and removes FILE. If the
server is unreachable, throttled, or the sign-in fails, FILE is kept so phase 2
can be run again.

What it never does
------------------
It takes no credentials as input and never prints or logs a password, session
ID, CSRF token or cookie value: only cookie names and flags. Every secret it
handles is also registered with a scrubber that replaces it in every printed
line as a backstop.

Throttling and leftovers
------------------------
Registration is throttled per client address: every attempt counts, 10 per
15 minutes per address. A full run registers 2 accounts, so run it at most
about 4 times in 15 minutes from one address; a 429 is reported with its
Retry-After. Failing CSRF/Origin requests and 401s are not throttled. There is
no account-deletion endpoint, so the chk_* accounts stay in the database; an
operator can recognise them by the chk_ prefix.

Exit code: 0 if no check failed, 1 if any check failed, 2 on a usage error.
"""

import argparse
import gzip
import json
import os
import secrets
import socket
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API = "/api/v1"
USER_AGENT = "lambda-studio-public-check/1.0 (+deploy/public_check.py)"
TIMEOUT = 30
DEFAULT_STATE = Path.home() / "lambda-studio" / "check-state.json"
FOREIGN_ORIGIN = "https://csrf-check.invalid"
CLOUDFLARE_ORIGIN_DOWN = {502, 503, 504, 520, 521, 522, 523, 524, 530}

# ------------------------------------------------------------------ secrets

_SECRETS = set()


def secret(value):
    """Register a value that must never appear in output; return it."""
    if value:
        _SECRETS.add(str(value))
    return value


def scrub(text):
    for value in sorted(_SECRETS, key=len, reverse=True):
        if value in text:
            text = text.replace(value, "[redacted]")
    return text


# ------------------------------------------------------------------ report

class Stop(Exception):
    """A prerequisite failed; the remaining checks cannot run."""


class Report:
    COLS = "{:<6} {:<4} {:<58} {:<15} {}"

    def __init__(self):
        self.counts = {"PASS": 0, "FAIL": 0, "SKIP": 0}
        self.notes = []  # printed after the table

    def note(self, text):
        self.notes.append(text)

    def header(self, title):
        print(scrub(title))
        print(self.COLS.format("RESULT", "#", "CHECK", "STATUS", "DETAIL"))
        print(self.COLS.format("-" * 6, "-" * 4, "-" * 58, "-" * 15, "-" * 30))
        sys.stdout.flush()

    def line(self, result, num, name, status="-", detail=""):
        self.counts[result] += 1
        print(scrub(self.COLS.format(result, num, name, status, detail)))
        sys.stdout.flush()

    def check(self, ok, num, name, status="-", detail=""):
        self.line("PASS" if ok else "FAIL", num, name, status, detail)
        return ok

    def summary(self):
        c = self.counts
        print(f"\nsummary: {c['PASS']} PASS, {c['FAIL']} FAIL, {c['SKIP']} SKIP")
        for text in self.notes:
            print(scrub(text))
        return 1 if c["FAIL"] else 0


# ------------------------------------------------------------------- HTTP

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # API calls never follow redirects: a 3xx is reported as is


_API_OPENER = urllib.request.build_opener(_NoRedirect())
_PAGE_OPENER = urllib.request.build_opener()  # follows redirects, like a browser


class Resp:
    def __init__(self, status, headers, body, url):
        self.status = status
        self.headers = headers
        self.body = body
        self.url = url

    def json(self):
        try:
            return json.loads(self.body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None

    @property
    def error_code(self):
        data = self.json()
        if isinstance(data, dict) and isinstance(data.get("error"), dict):
            return data["error"].get("code")
        return None

    def set_cookies(self):
        return [parse_set_cookie(v) for v in (self.headers.get_all("Set-Cookie") or [])]

    def hint(self):
        """A short explanation for statuses that come from Cloudflare, not the app."""
        server = (self.headers.get("Server") or "").lower()
        if self.status in CLOUDFLARE_ORIGIN_DOWN and "cloudflare" in server:
            return " (Cloudflare could not reach the app: is deploy/run-public.sh running?)"
        if self.status == 429:
            return f" (rate limited; Retry-After {self.headers.get('Retry-After')} s)"
        if self.status == 403 and "cloudflare" in server and self.error_code is None:
            return " (403 from Cloudflare itself, not the app: a WAF/bot rule?)"
        return ""


def parse_set_cookie(line):
    """-> (name, value, {attribute-lowercase: value}). Values are registered as secrets."""
    parts = [p.strip() for p in line.split(";")]
    name, _, value = parts[0].partition("=")
    attrs = {}
    for part in parts[1:]:
        key, _, val = part.partition("=")
        if key:
            attrs[key.strip().lower()] = val.strip()
    secret(value)
    return name.strip(), value, attrs


def _do(opener, req):
    try:
        with opener.open(req, timeout=TIMEOUT) as r:
            status, headers, body, url = r.status, r.headers, r.read(), r.geturl()
    except urllib.error.HTTPError as e:
        status, headers, url = e.code, e.headers, e.geturl()
        try:
            body = e.read()
        except OSError:
            body = b""
    except urllib.error.URLError as e:
        raise Stop(f"cannot reach {req.full_url}: {e.reason}") from None
    except (socket.timeout, TimeoutError, ConnectionError, ssl.SSLError) as e:
        raise Stop(f"cannot reach {req.full_url}: {e}") from None
    if (headers.get("Content-Encoding") or "").lower() == "gzip":
        body = gzip.decompress(body)
    return Resp(status, headers, body, url)


class Client:
    """One browser-like visitor: its own cookie jar and CSRF token."""

    def __init__(self, base, label):
        self.base = base
        self.label = label
        self.cookies = {}
        self.csrf = None

    def cookie_header(self):
        return "; ".join(f"{k}={v}" for k, v in self.cookies.items())

    def absorb(self, resp):
        for name, value, attrs in resp.set_cookies():
            if value == "" or attrs.get("max-age") == "0":
                self.cookies.pop(name, None)
            else:
                self.cookies[name] = value

    def request(self, method, path, body=None, *, csrf="session", origin="base",
                headers=None, page=False):
        url = self.base + path
        data = None
        h = {"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"}
        h["Accept"] = "text/html" if page else "application/json"
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            h["Content-Type"] = "application/json"
        if method not in ("GET", "HEAD"):
            # Browsers send Origin on every unsafe request; the app requires it.
            if origin == "base":
                h["Origin"] = self.base
            elif origin is not None:
                h["Origin"] = origin
            token = self.csrf if csrf == "session" else csrf
            if token:
                h["X-CSRF-Token"] = token
        if self.cookies:
            h["Cookie"] = self.cookie_header()
        h.update(headers or {})
        req = urllib.request.Request(url, data=data, headers=h, method=method)
        resp = _do(_PAGE_OPENER if page else _API_OPENER, req)
        self.absorb(resp)
        return resp

    def get(self, path, **kw):
        return self.request("GET", path, **kw)


# --------------------------------------------------------------- helpers

def cookie_flags(attrs):
    flags = []
    for key, label in (("secure", "Secure"), ("httponly", "HttpOnly")):
        if key in attrs:
            flags.append(label)
    for key, label in (("samesite", "SameSite"), ("path", "Path"), ("domain", "Domain"),
                       ("max-age", "Max-Age"), ("expires", "Expires")):
        if key in attrs:
            # Max-Age is a lifetime, not a secret; Expires is a date.
            flags.append(f"{label}={attrs[key]}" if key in ("samesite", "path", "max-age")
                         else label)
    return "; ".join(flags)


def check_cookie(rep, num, what, resp, https_name, http_name, allow_http, *,
                 max_age=None):
    """Find the cookie among resp's Set-Cookie headers and check its attributes."""
    found = [(n, a) for n, v, a in resp.set_cookies() if n in (https_name, http_name) and v]
    if not found:
        names = ", ".join(n for n, _, _ in resp.set_cookies()) or "none"
        return rep.check(False, num, f"{what} cookie attributes", str(resp.status),
                         f"no {https_name} cookie set (Set-Cookie names: {names})")
    name, attrs = found[0]
    problems = []
    if name == http_name:
        if not allow_http:
            problems.append(f"name is {http_name}, expected {https_name} (HTTPS mode off?)")
    elif "secure" not in attrs:
        problems.append("__Host- cookie without Secure")
    if "httponly" not in attrs:
        problems.append("no HttpOnly")
    if attrs.get("samesite", "").lower() != "strict":
        problems.append("SameSite is not Strict")
    if attrs.get("path") != "/":
        problems.append("Path is not /")
    if "domain" in attrs:
        problems.append("has a Domain attribute")
    if max_age is None:
        if "max-age" in attrs or "expires" in attrs:
            problems.append("has an expiry (expected a browser-session cookie)")
    elif attrs.get("max-age") != str(max_age):
        problems.append(f"Max-Age is not {max_age}")
    detail = f"{name}: {cookie_flags(attrs)}"
    if name == http_name and allow_http and not problems:
        detail += " [loopback HTTP mode, accepted only with --allow-http]"
    if problems:
        detail += " -- " + "; ".join(problems)
    return rep.check(not problems, num, f"{what} cookie attributes", str(resp.status), detail)


def need(rep, ok, num, name, resp, detail=""):
    """Record a check that later checks depend on; stop the run if it failed."""
    status = str(resp.status) if resp is not None else "-"
    if resp is not None and not ok:
        detail = (detail + resp.hint()).strip()
        if resp.error_code:
            detail = f"{detail} error={resp.error_code}".strip()
    if not rep.check(ok, num, name, status, detail):
        raise Stop(f"check {num} failed; later checks depend on it")


def list_program_ids(client):
    """All program IDs of the signed-in account (follows cursors) -> (ids, statuses)."""
    ids, statuses, cursor = [], [], None
    for _ in range(50):
        path = f"{API}/programs?limit=100"
        if cursor:
            path += "&cursor=" + urllib.parse.quote(cursor, safe="")
        r = client.get(path)
        statuses.append(r.status)
        data = r.json()
        if r.status != 200 or not isinstance(data, dict):
            return None, statuses, r
        ids += [item.get("id") for item in data.get("items", [])]
        cursor = data.get("next_cursor")
        if not cursor:
            break
    return ids, statuses, r


def join_statuses(statuses):
    return "/".join(str(s) for s in statuses)


def new_account():
    username = "chk_" + secrets.token_hex(6)           # 16 chars, ^[A-Za-z0-9][A-Za-z0-9_-]{2,31}$
    password = secret(secrets.token_urlsafe(24))       # 32 random characters
    return username, password


def bootstrap_csrf(client):
    r = client.get(f"{API}/auth/csrf")
    data = r.json() or {}
    client.csrf = secret(data.get("csrf_token"))
    return r, data


def sign_in(client, username, password):
    """Anonymous CSRF bootstrap, then login. -> (csrf_resp, login_resp)."""
    r_csrf, _ = bootstrap_csrf(client)
    r = client.request("POST", f"{API}/auth/login",
                       {"username": username, "password": password})
    data = r.json() or {}
    if r.status == 200:
        client.csrf = secret(data.get("csrf_token"))
    return r_csrf, r


# --------------------------------------------------------------- phases

def tls_check(rep, base):
    parts = urllib.parse.urlsplit(base)
    host, port = parts.hostname, parts.port or 443
    ctx = ssl.create_default_context()  # verifies the chain and the host name
    try:
        with socket.create_connection((host, port), timeout=TIMEOUT) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as tls:
                version = tls.version()
                cert = tls.getpeercert()
    except ssl.SSLCertVerificationError as e:
        rep.check(False, "1a", "TLS handshake, certificate verified", "-",
                  f"certificate did not verify: {e.verify_message}")
        raise Stop("TLS failed") from None
    except OSError as e:
        rep.check(False, "1a", "TLS handshake, certificate verified", "-", str(e))
        raise Stop("TLS failed") from None
    issuer = dict(x[0] for x in cert.get("issuer", ()))
    rep.check(True, "1a", "TLS handshake, certificate verified", "-",
              f"{version}; cert valid for {host}; issuer "
              f"{issuer.get('organizationName', '?')}; expires {cert.get('notAfter', '?')}")


def page_checks(rep, base, allow_http):
    scheme = urllib.parse.urlsplit(base).scheme
    visitor = Client(base, "visitor")
    for num, path, what in (("1b", "/", "GET / (redirects followed): HTML"),
                            ("1c", "/signin", "GET /signin: HTML"),
                            ("1d", "/presentation", "GET /presentation (public): HTML")):
        r = visitor.get(path, page=True)
        ctype = (r.headers.get("Content-Type") or "").split(";")[0]
        final = urllib.parse.urlsplit(r.url)
        ok = r.status == 200 and ctype == "text/html"
        if not allow_http:
            ok = ok and final.scheme == "https"
        detail = f"{ctype or 'no content type'}; final URL {r.url}"
        if path == "/":
            detail += " (signed out: the page's script sends the browser to /signin)"
        rep.check(ok, num, what, str(r.status), detail + ("" if ok else r.hint()))
    if scheme == "https":
        return
    rep.line("SKIP", "1e", "HTTPS scheme", "-",
             "plain HTTP allowed by --allow-http (local test only, never for the public URL)")


def health_check(rep, base, num="2"):
    r = Client(base, "health").get(f"{API}/health")
    data = r.json() or {}
    need(rep, r.status == 200 and data.get("status") == "ok", num, "GET /api/v1/health",
         r, f"body status={data.get('status')!r} version={data.get('version')!r}")


def accounts_phase(rep, base, allow_http):
    accounts = {}
    for label in ("A", "B"):
        client = Client(base, label)
        username, password = new_account()
        r_csrf, data = bootstrap_csrf(client)
        ok = r_csrf.status == 200 and data.get("scope") == "anonymous" and bool(client.csrf)
        need(rep, ok, f"3{label.lower()}1", f"{label}: GET /auth/csrf (anonymous token)", r_csrf,
             f"scope={data.get('scope')!r}")
        if label == "A":
            check_cookie(rep, "3a2", "Anonymous CSRF", r_csrf, "__Host-csrf", "lambda_csrf",
                         allow_http, max_age=900)
        r = client.request("POST", f"{API}/auth/register",
                           {"username": username, "password": password})
        need(rep, r.status == 202, f"3{label.lower()}3", f"{label}: POST /auth/register {username}",
             r, (r.json() or {}).get("status", ""))
        r_csrf, r = sign_in(client, username, password)
        user = (r.json() or {}).get("user") or {}
        ok = r.status == 200 and user.get("username") == username and bool(client.csrf)
        need(rep, ok, f"3{label.lower()}4", f"{label}: POST /auth/login", r,
             f"user id {user.get('id', '?')}; new session-bound CSRF token received"
             if ok else "")
        check_cookie(rep, f"3{label.lower()}5", f"{label}: session", r, "__Host-session",
                     "lambda_session", allow_http)
        me = client.get(f"{API}/auth/me")
        me_user = (me.json() or {}).get("user") or {}
        need(rep, me.status == 200 and me_user.get("username") == username,
             f"3{label.lower()}6", f"{label}: GET /auth/me with the session", me,
             f"signed in as {me_user.get('username', '?')}")
        accounts[label] = {"client": client, "username": username, "password": password}
    return accounts


def library_phase(rep, a):
    client = a["client"]
    name = "chk-" + secrets.token_hex(4)
    source = "20 + 22"
    r = client.request("POST", f"{API}/programs", {
        "name": name, "source": source,
        "description": "Created by deploy/public_check.py; safe to delete."})
    prog = (r.json() or {}).get("program") or {}
    need(rep, r.status == 201 and prog.get("revision") == 1, "4a",
         "A: POST /api/v1/programs (create)", r, f"id {prog.get('id')} revision {prog.get('revision')}")
    pid = prog["id"]
    r = client.get(f"{API}/programs/{pid}")
    got = (r.json() or {}).get("program") or {}
    need(rep, r.status == 200 and got.get("source") == source and got.get("revision") == 1,
         "4b", "A: GET /api/v1/programs/{id} (read back)", r, "same source and revision 1")
    etag = r.headers.get("ETag")
    rep.check(etag == '"1"', "4c", "A: ETag is strong and equals the revision", str(r.status),
              f"ETag {etag}" + ("" if etag == '"1"' else
                                " -- the studio rejects any other ETag; a proxy or CDN that"
                                " compresses the response (Accept-Encoding: gzip was sent)"
                                " may have weakened it"))
    ids, statuses, last = list_program_ids(client)
    need(rep, ids is not None and pid in ids, "4d", "A: GET /api/v1/programs (list)",
         last, f"{len(ids or [])} program(s), includes {pid}")
    return {"id": pid, "name": name, "source": source, "revision": 1, "ids": ids}


def unauth_check(rep, base, pid):
    anon = Client(base, "anonymous")
    r1 = anon.get(f"{API}/programs")
    r2 = anon.get(f"{API}/programs/{pid}")
    ok = all(r.status == 401 and r.error_code == "authentication_required" for r in (r1, r2))
    rep.check(ok, "5", "No cookie: GET /programs and /programs/{id}",
              join_statuses([r1.status, r2.status]),
              f"error={r1.error_code}/{r2.error_code}")


def cross_account_checks(rep, a, b, prog):
    pid, bc = prog["id"], b["client"]
    made_up = "prg_" + secrets.token_hex(8)
    r_foreign = bc.get(f"{API}/programs/{pid}")
    r_unknown = bc.get(f"{API}/programs/{made_up}")
    same = r_foreign.body == r_unknown.body
    rep.check(r_foreign.status == 404 and r_unknown.status == 404 and same, "6a",
              "B: GET A's program vs a made-up ID",
              join_statuses([r_foreign.status, r_unknown.status]),
              f"error={r_foreign.error_code}; bodies byte-identical: {same}")
    ids, _, _ = list_program_ids(bc)
    rep.check(ids is not None and pid not in ids, "6b", "B: list does not show A's program",
              "200" if ids is not None else "-", f"B has {len(ids or [])} program(s)")
    r_del = bc.request("DELETE", f"{API}/programs/{pid}", headers={"If-Match": '"1"'})
    r_still = a["client"].get(f"{API}/programs/{pid}")
    rep.check(r_del.status == 404 and r_still.status == 200, "6c",
              "B: DELETE A's program -> 404; A still reads it",
              join_statuses([r_del.status, r_still.status]), f"error={r_del.error_code}")


def csrf_checks(rep, a, prog):
    client = a["client"]
    attempts = (
        ("7a", "A: POST /programs with a wrong CSRF token", {"csrf": secrets.token_urlsafe(32)},
         "csrf_failed"),
        ("7b", "A: POST /programs with no CSRF token", {"csrf": None}, "csrf_failed"),
        ("7c", "A: POST /programs with a foreign Origin", {"origin": FOREIGN_ORIGIN},
         "origin_rejected"),
        ("7d", "A: POST /programs with no Origin", {"origin": None}, "origin_rejected"),
    )
    for num, what, kw, code in attempts:
        name = "chk-csrf-" + secrets.token_hex(4)
        r = client.request("POST", f"{API}/programs", {"name": name, "source": "1"}, **kw)
        rep.check(r.status == 403 and r.error_code == code, num, what, str(r.status),
                  f"error={r.error_code} (expected {code})" + ("" if r.status == 403 else r.hint()))
    ids, _, last = list_program_ids(client)
    ok = ids is not None and sorted(ids) == sorted(prog["ids"])
    rep.check(ok, "7e", "A: list afterwards shows nothing was created",
              str(last.status) if last is not None else "-",
              f"{len(ids or [])} program(s), unchanged: {ok}")


def sign_out(rep, num, label, client):
    before = dict(client.cookies)
    r = client.request("POST", f"{API}/auth/logout")
    # Send the cookie the server just cleared once more: the session must be
    # revoked on the server, not only removed from the browser.
    client.cookies = before
    after = client.get(f"{API}/auth/me")
    rep.check(r.status == 204 and after.status == 401, num,
              f"{label}: POST /auth/logout, then the old cookie",
              join_statuses([r.status, after.status]), f"error={after.error_code}")


def delete_program(client, prog):
    return client.request("DELETE", f"{API}/programs/{prog['id']}",
                          headers={"If-Match": f'"{prog["revision"]}"'})


# ------------------------------------------------------------- state file

def usage_error(message):
    print(f"error: {message}", file=sys.stderr)
    sys.exit(2)


def repo_root():
    here = Path(__file__).resolve().parent
    for p in (here, *here.parents):
        if (p / ".git").exists():
            return p
    return here.parent  # MySolution/ at least


def checked_state_path(path):
    path = Path(path).expanduser().resolve()
    root = repo_root()
    if path == root or root in path.parents:
        usage_error(f"state file {path} is inside the repository ({root}); "
                         "it holds a password, keep it outside (default "
                         f"{DEFAULT_STATE})")
    return path


def write_state(path, state):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        os.fchmod(f.fileno(), 0o600)
        json.dump(state, f)
        f.write("\n")


def read_state(path):
    mode = path.stat().st_mode & 0o777
    if mode & 0o077:
        print(f"warning: {path} has mode {mode:o}; it should be 600", file=sys.stderr)
    with open(path, encoding="utf-8") as f:
        state = json.load(f)
    secret(state.get("password"))
    secret((state.get("session_cookie") or {}).get("value"))
    return state


# ------------------------------------------------------------------ runs

def full_run(rep, args, base):
    if urllib.parse.urlsplit(base).scheme == "https":
        tls_check(rep, base)
    page_checks(rep, base, args.allow_http)
    health_check(rep, base)
    accounts = accounts_phase(rep, base, args.allow_http)
    a, b = accounts["A"], accounts["B"]
    prog = library_phase(rep, a)
    unauth_check(rep, base, prog["id"])
    cross_account_checks(rep, a, b, prog)
    csrf_checks(rep, a, prog)

    if args.save_state:
        session_name = next((n for n in a["client"].cookies if n.endswith("session")), None)
        state = {
            "base": base,
            "username": a["username"],
            "password": a["password"],
            "program": {k: prog[k] for k in ("id", "name", "source", "revision")},
            "session_cookie": {"name": session_name,
                               "value": a["client"].cookies.get(session_name)},
            "saved_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        write_state(args.save_state, state)
        rep.line("SKIP", "8", "Persistence across a restart: phase 1 done", "-",
                 f"state saved to {args.save_state} (mode 600); A stays signed in")
        rep.note(f"next: restart deploy/run-public.sh (Ctrl-C, then start it again), then run\n"
                 f"  python deploy/public_check.py {base} --after-restart {args.save_state}"
                 + (" --allow-http" if args.allow_http else ""))
    else:
        rep.line("SKIP", "8", "Persistence across a restart", "-",
                 "run with --save-state, restart, then --after-restart")

    if args.cleanup:
        r = delete_program(a["client"], prog)
        gone = a["client"].get(f"{API}/programs/{prog['id']}")
        rep.check(r.status == 204 and gone.status == 404, "9",
                  "--cleanup: DELETE the test program", join_statuses([r.status, gone.status]),
                  f"deleted {prog['id']}")
    elif not args.save_state:
        rep.line("SKIP", "9", "Cleanup", "-",
                 f"program {prog['id']} left in account {a['username']}; use --cleanup")

    if not args.save_state:
        sign_out(rep, "10a", "A", a["client"])
    sign_out(rep, "10b", "B", b["client"])
    rep.note(f"note: throwaway accounts {a['username']} and {b['username']} remain "
             "(there is no account-deletion endpoint).")


def after_restart_run(rep, args, base):
    path = args.after_restart
    state = read_state(path)
    if state.get("base") != base:
        usage_error(f"{path} was saved for {state.get('base')}, not {base}")
    prog = state["program"]
    keep_reason, finished = None, False
    try:
        health_check(rep, base, "8a")

        old = Client(base, "old session")
        cookie = state.get("session_cookie") or {}
        if cookie.get("name") and cookie.get("value"):
            old.cookies[cookie["name"]] = cookie["value"]
            r = old.get(f"{API}/programs")
            rep.check(r.status == 401 and r.error_code == "authentication_required", "8b",
                      "A's OLD session cookie after the restart", str(r.status),
                      f"error={r.error_code} (sessions end on restart)")
        else:
            rep.line("SKIP", "8b", "A's OLD session cookie after the restart", "-",
                     "no session cookie in the state file")

        client = Client(base, "A")
        _, r = sign_in(client, state["username"], state["password"])
        if r.status != 200:
            keep_reason = "sign-in failed"
        need(rep, r.status == 200, "8c", f"A: sign in again as {state['username']}", r,
             "new session" if r.status == 200 else "")

        r = client.get(f"{API}/programs/{prog['id']}")
        got = (r.json() or {}).get("program") or {}
        same = (got.get("revision") == prog["revision"] and got.get("source") == prog["source"]
                and got.get("name") == prog["name"])
        rep.check(r.status == 200 and same, "8d", "A: program survived the restart", str(r.status),
                  f"{prog['id']} revision {got.get('revision')} (saved {prog['revision']}); "
                  f"same name and source: {same}")
        if r.status == 200:
            r_del = delete_program(client, prog)
            gone = client.get(f"{API}/programs/{prog['id']}")
            rep.check(r_del.status == 204 and gone.status == 404, "8e",
                      "A: DELETE the test program", join_statuses([r_del.status, gone.status]),
                      f"deleted {prog['id']}")
        sign_out(rep, "8f", "A", client)
        finished = True
    except Stop:
        keep_reason = keep_reason or "the deployment was not reachable"
        raise
    finally:
        if not finished:
            rep.note(f"state file kept ({keep_reason or 'the run did not finish'}): {path}")
        else:
            path.unlink(missing_ok=True)
            rep.note(f"state file removed: {path}")
            rep.note(f"note: throwaway account {state['username']} remains "
                     "(there is no account-deletion endpoint).")


def normalize_base(raw, allow_http):
    parts = urllib.parse.urlsplit(raw.strip())
    if parts.scheme not in ("https", "http") or not parts.netloc:
        usage_error("give the base URL, e.g. https://lambda.andresl.dev")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        usage_error("the base URL must be an origin only, without a path")
    if parts.scheme == "http" and not allow_http:
        usage_error("the public URL must be https:// "
                         "(--allow-http is for a local loopback test only)")
    return f"{parts.scheme}://{parts.netloc.lower()}"


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Outside checks for a LAMBDA-studio deployment. Prints PASS/FAIL "
                    "lines; never prints passwords, session IDs, CSRF tokens or cookie values.")
    ap.add_argument("base", help="deployment origin, e.g. https://lambda.andresl.dev")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--save-state", nargs="?", const=str(DEFAULT_STATE), metavar="FILE",
                      help="phase 1 of the restart check: keep account A and its program and "
                           f"save them to FILE (mode 600, default {DEFAULT_STATE})")
    mode.add_argument("--after-restart", nargs="?", const=str(DEFAULT_STATE), metavar="FILE",
                      help="phase 2, after restarting the deployment: verify the program "
                           "survived and the old session ended, then delete it and FILE")
    mode.add_argument("--cleanup", action="store_true",
                      help="delete the program this run created (accounts remain: "
                           "there is no account-deletion endpoint)")
    ap.add_argument("--allow-http", action="store_true",
                    help="LOCAL TESTING ONLY: accept http:// and the loopback cookie names "
                         "without Secure (lambda_session / lambda_csrf)")
    args = ap.parse_args(argv)
    base = normalize_base(args.base, args.allow_http)

    if args.save_state:
        args.save_state = checked_state_path(args.save_state)
        if args.save_state.exists():
            usage_error(f"{args.save_state} exists; run --after-restart with it, "
                             "or delete it first")
    if args.after_restart:
        args.after_restart = checked_state_path(args.after_restart)
        if not args.after_restart.exists():
            usage_error(f"no state file {args.after_restart}; run --save-state first")

    rep = Report()
    phase = ("after restart (phase 2)" if args.after_restart else
             "full run + save state (phase 1)" if args.save_state else "full run")
    rep.header(f"LAMBDA-studio outside check: {base}  "
               f"[{phase}{', --allow-http' if args.allow_http else ''}]  "
               f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}\n")
    try:
        if args.after_restart:
            after_restart_run(rep, args, base)
        else:
            full_run(rep, args, base)
    except Stop as e:
        rep.line("FAIL", "--", "run stopped", "-", str(e))
    return rep.summary()


if __name__ == "__main__":
    sys.exit(main())
