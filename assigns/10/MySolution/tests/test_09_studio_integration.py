"""Test item 11: the studio demonstration against the REAL single-origin app.

Starts `server.py` as a subprocess on a free port, with its own temporary
SQLite database (STUDIO_DB_PATH). That one process serves the studio pages,
the authenticated REST API and POST /rpc, which is the real Assign07 LAMBDA3
service importing the instructor's lambda3.py (API.md §2.3). Nothing in the
app is mocked: real Argon2id password verification, real session and CSRF
checks, real LAMBDA3 worker processes.

Then it runs `node tests/studio_demo.mjs <base>`, which drives the studio's
own browser modules (auth.js, storage.js, lambda3.js, testing.js) and prints
a JSON report: register + sign in, save and reload a program, create a
collection with one expected value and one expected LAMBDA3 type error, run it
through /rpc, and recover from a 401 with an unsaved edit held in memory.

Skips (with the reason) when assigns/07/LAMBDA3/lambda3.py is missing, and
the Node part when `node` (18+, for built-in fetch) is missing.

TEST_ONLY_HELPERS (test harness, not mocks of the application):
- free_port(), the `app_server` fixture and `http()` below: start/stop the
  real server and make plain HTTP requests to it.
- tests/studio_demo.mjs `makeBrowser()`: an injected fetch with a cookie jar
  that does what the browser does for the studio (send cookies, add Origin).
- tests/studio_demo.mjs sign-in handlers: stand-ins for a person using the
  studio's sign-in dialog (Cancel, or typing the password).
- The demo account and password are throwaway values in the temporary DB.
"""

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from conftest import make_password

HERE = Path(__file__).resolve().parent
SOLUTION = HERE.parent
LAMBDA3_DIR = Path(os.environ.get("LAMBDA3_DIR",
                                  SOLUTION.parent.parent / "07" / "LAMBDA3")).resolve()
NODE = shutil.which("node")
MIN_NODE = 18  # first version with a built-in fetch, which the studio adapters use
# Generated per run and handed to studio_demo.mjs in its environment, so the
# log check below knows exactly which password to look for.
DEMO_PASSWORD = make_password("demo")

pytestmark = pytest.mark.skipif(
    not (LAMBDA3_DIR / "lambda3.py").is_file(),
    reason=f"LAMBDA3 (lambda3.py) not found in {LAMBDA3_DIR}; /rpc cannot run")


def node_major():
    try:
        out = subprocess.run([NODE, "--version"], capture_output=True, text=True,
                             timeout=10).stdout
        return int(out.strip().lstrip("v").split(".")[0])
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0


def free_port():  # TEST-ONLY HELPER
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def http(method, url, body=None, headers=None, timeout=30):  # TEST-ONLY HELPER
    """Plain HTTP exchange; returns (status, headers, body bytes). No cookies."""
    data = None if body is None else json.dumps(body).encode()
    hdrs = dict(headers or {})
    if body is not None:
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.headers, resp.read()
    except urllib.error.HTTPError as err:
        return err.code, err.headers, err.read()


@pytest.fixture(scope="module")
def app_server(tmp_path_factory):  # TEST-ONLY HELPER: real server.py, killed at the end
    tmp = tmp_path_factory.mktemp("studio_app")
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    log_path = tmp / "server.log"
    env = {
        **os.environ,
        "PYTHONDONTWRITEBYTECODE": "1",
        "STUDIO_HOST": "127.0.0.1",
        "STUDIO_PORT": str(port),
        "STUDIO_DB_PATH": str(tmp / "studio.sqlite3"),
        "STUDIO_ALLOWED_ORIGINS": "",  # default: http://127.0.0.1:<port>, http://localhost:<port>
        "LAMBDA3_DIR": str(LAMBDA3_DIR),
    }
    with open(log_path, "w") as log:
        # own process group, so LAMBDA3 worker processes are stopped with it
        proc = subprocess.Popen([sys.executable, str(SOLUTION / "server.py")], cwd=SOLUTION,
                                env=env, stdout=log, stderr=subprocess.STDOUT,
                                start_new_session=True)
    try:
        deadline = time.monotonic() + 30
        while True:
            if proc.poll() is not None:
                pytest.fail(f"server.py exited early ({proc.returncode}):\n{log_path.read_text()}")
            try:
                if http("GET", base + "/api/v1/health", timeout=2)[0] == 200:
                    break
            except OSError:
                pass
            if time.monotonic() > deadline:
                pytest.fail(f"server.py did not answer on {base}:\n{log_path.read_text()}")
            time.sleep(0.1)
        yield {"base": base, "port": port, "log": log_path, "db": tmp / "studio.sqlite3"}
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
        try:
            os.killpg(proc.pid, signal.SIGKILL)  # anything left in its group
        except ProcessLookupError:
            pass


@pytest.fixture(scope="module")
def report(app_server):
    if NODE is None:
        pytest.skip("Node.js is needed to run the studio's JavaScript modules (studio_demo.mjs)")
    if node_major() < MIN_NODE:
        pytest.skip(f"Node.js {MIN_NODE} or later is needed (built-in fetch)")
    done = subprocess.run([NODE, str(HERE / "studio_demo.mjs"), app_server["base"]],
                          cwd=SOLUTION, capture_output=True, text=True, timeout=120,
                          env={**os.environ, "DEMO_PASSWORD": DEMO_PASSWORD})
    assert done.returncode == 0, f"studio demo failed:\n{done.stderr}\n{done.stdout}"
    return json.loads(done.stdout.strip().splitlines()[-1])


# ------------------------------------------------------------ single origin

@pytest.mark.parametrize("path, content_type, marker", [
    ("/", "text/html", b"<"),
    ("/signin", "text/html", b"<"),
    ("/register", "text/html", b"<"),
    ("/studio/main.js", "text/javascript", b"import"),
    ("/studio/auth.js", "text/javascript", b"export class AuthAdapter"),
])
def test_studio_pages_and_modules_are_served_from_the_app_origin(app_server, path,
                                                                  content_type, marker):
    status, headers, body = http("GET", app_server["base"] + path)
    assert status == 200
    assert headers.get_content_type() == content_type
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert marker in body
    # public pages and assets set no cookie; HTML embeds no CSRF token (API.md §2.3, §7.2)
    assert headers.get("Set-Cookie") is None
    if content_type == "text/html":
        assert b"csrf" not in body.lower()


def test_rpc_runs_the_real_lambda3_on_the_same_origin(app_server):
    base = app_server["base"]
    status, headers, body = http(
        "POST", base + "/rpc",
        {"jsonrpc": "2.0", "id": 1, "method": "lambda.interpret", "params": {"source": "1 + 2"}},
        headers={"Origin": base})
    assert status == 200
    assert headers.get_content_type() == "application/json"
    reply = json.loads(body)
    assert reply["id"] == 1
    assert reply["result"]["value"] == "3"
    assert reply["result"]["type"] == "sint"
    assert headers.get("Access-Control-Allow-Origin") is None  # no CORS on one origin


def test_rpc_rejects_a_foreign_origin(app_server):
    status, _, body = http(
        "POST", app_server["base"] + "/rpc",
        {"jsonrpc": "2.0", "id": 1, "method": "lambda.interpret", "params": {"source": "1"}},
        headers={"Origin": "http://evil.example"})
    assert status == 403
    assert json.loads(body)["error"]["code"] == "origin_rejected"


def test_library_api_on_the_same_origin_requires_a_session(app_server):
    status, _, body = http("GET", app_server["base"] + "/api/v1/programs")
    assert status == 401
    assert json.loads(body)["error"]["code"] == "authentication_required"


# ------------------------------------------------------------ the Node demo

def test_demo_registers_and_signs_in_with_a_server_managed_cookie(report):
    s = report["signin"]
    assert s["bootstrapUser"] is None
    assert s["registerMessage"].startswith("If this username is available")
    assert s["username"] == report["user"]
    assert s["userIdShape"] is True
    # after sign-in only the session cookie is left (anonymous CSRF context cleared)
    assert s["cookieNames"] == ["lambda_session"]
    assert sorted(s["sessionCookieAttrs"]) == ["HttpOnly", "Path=/", "SameSite=Strict"]
    assert s["csrfTokenShape"] is True


def test_demo_saves_a_program_and_reloads_it_in_a_later_session(report):
    assert report["saved"]["createdRevision"] == 1
    assert report["saved"]["revision"] == 2
    r = report["reloaded"]
    assert r["bootstrapUser"] is None          # a new browser profile starts signed out
    assert r["beforeSignIn"]["status"] == 401  # and cannot read the library yet
    assert r["beforeSignIn"]["code"] == "authentication_required"
    assert r["listedNames"] == ["factorial"]
    assert r["id"] == report["saved"]["id"]
    assert r["revision"] == 2
    assert r["sourceMatches"] is True
    assert r["description"] == "item 11 demo"
    assert report["secondTabUser"] == report["user"]  # a new tab reuses the cookie


def test_demo_collection_has_one_value_case_and_one_lambda3_error_case(report):
    coll = report["collection"]
    assert coll["revision"] == 3  # created at 1, two case additions
    assert [c["name"] for c in coll["cases"]] == ["factorial of 6", "bool plus int"]
    assert coll["cases"][0]["expected"] == {"kind": "value", "value": "720"}
    assert coll["cases"][1]["expected"] == {"kind": "error", "category": "type"}
    assert all(c["id"].startswith("case_") for c in coll["cases"])


def test_demo_run_through_real_lambda3_reports_per_case_outcomes(report):
    run, cases = report["run"], report["collection"]["cases"]
    value, error = run["results"]

    assert value["caseId"] == cases[0]["id"]
    assert value["source"] == cases[0]["source"]
    assert value["outcome"] == {"status": "value", "type": "sint", "value": "720"}
    assert value["verdict"] == "pass", value["reason"]

    assert error["caseId"] == cases[1]["id"]
    assert error["source"] == "1 + true"
    assert error["outcome"]["status"] == "type_error"
    assert error["outcome"]["message"]  # LAMBDA3's own message, shown to the user
    assert error["verdict"] == "pass", error["reason"]

    assert run["summary"] == {"total": 2, "pass": 2, "fail": 0, "error": 0, "timeout": 0,
                              "environment": 0, "cancelled": 0}


def test_demo_results_keep_the_source_snapshot_when_a_case_is_edited_mid_run(report):
    run = report["run"]
    edit = run["editedDuringRun"]
    error_case = report["collection"]["cases"][1]
    # The edit was committed after case 1 was sent and before case 2 was sent ...
    assert edit["caseId"] == error_case["id"]
    assert edit["beforeCaseIndex"] == 1
    assert edit["revision"] == 4
    assert run["collectionAfter"]["cases"][1]["source"] == edit["newSource"] == "true + 1"
    # ... yet LAMBDA3 got, and the result records, the snapshot taken at the start.
    assert run["sentToLambda3"][1] == "1 + true"
    assert run["results"][1]["source"] == "1 + true"
    assert run["results"][1]["caseId"] == error_case["id"]
    assert [r["freshness"] for r in run["results"]] == ["current", "edited"]


def test_demo_unsaved_edit_survives_a_401_and_is_saved_after_signing_in_again(report):
    a = report["reauth"]
    # Another tab signed out: the cookie is gone but this tab still thinks it is signed in.
    assert a["afterRevoke"] == {"cookieNames": [], "tabStillThinksSignedIn": True}

    # First prompt: Cancel. Nothing is saved; the caller gets an "auth" error.
    assert a["prompts"][0]["answer"] == "cancel"
    assert a["cancelled"]["kind"] == "auth"
    assert a["cancelled"]["status"] == 401
    assert "unsaved edits are still in this page" in a["cancelled"]["message"]

    # Second prompt: password. The adapter re-signs in and retries the same PUT.
    assert a["prompts"][1]["answer"] == "password"
    assert len(a["prompts"]) == 2
    assert all(p["username"] == report["user"] for p in a["prompts"])
    assert a["prompts"][0]["pendingSource"] == a["prompts"][1]["pendingSource"]
    assert "fact(7)" in a["prompts"][1]["pendingSource"]  # the edit was held throughout
    assert a["saveError"] is None
    assert a["saved"] == {"id": report["saved"]["id"], "revision": 3,
                          "sourceIsPendingEdit": True}
    assert a["userAfter"] == report["user"] and a["sameAccount"] is True

    # A separate session sees exactly the pending edit at the next revision.
    assert a["stored"] == {"revision": 3, "sourceIsPendingEdit": True,
                           "description": "edited while signed out"}

    # Wire trace: 401, (cancel), 401, CSRF bootstrap, login, PUT 200, with no
    # extra write in between (the cancelled attempt committed nothing).
    puts = [r for r in a["requests"] if r["method"] == "PUT"]
    assert [r["status"] for r in puts] == [401, 401, 200]
    logins = [r for r in a["requests"] if r["path"] == "/api/v1/auth/login"]
    assert [r["status"] for r in logins] == [200]
    assert a["requests"][-1] == {"method": "PUT", "status": 200,
                                 "path": f"/api/v1/programs/{report['saved']['id']}"}


def test_server_log_has_no_demo_password_or_cookie_values(app_server, report):
    text = app_server["log"].read_text()
    assert DEMO_PASSWORD not in text
    assert "lambda_session=" not in text
    assert "csrf_token" not in text
