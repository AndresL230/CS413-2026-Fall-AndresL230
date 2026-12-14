"""Test item 11 in a real browser: runs tests/e2e_browser.mjs under pytest.

That script starts `server.py` itself (temporary DB, port E2E_PORT), drives
the real studio pages in headless Chromium through Playwright, restarts the
server mid-edit to cause a real session loss, and stops the server when done.
Real Argon2id verification and the real LAMBDA3 /rpc; nothing is mocked.

This wrapper picks a free port, points E2E_ARTIFACTS (screenshots, the
temporary DB) at tmp_path, checks the exit code, and asserts on specific
steps of the `E2E_RESULT {json}` line.

Skips cleanly when `node` is missing, when tests/node_modules/playwright-core
is missing (install with `npm ci --prefix tests`), when lambda3.py is missing,
or when the script itself exits 77 (no Chromium found).

TEST_ONLY_HELPERS: free_port() and this subprocess wrapper. The browser
script's account and password are throwaway values in its temporary DB.
"""

import json
import os
import shutil
import signal
import socket
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
SOLUTION = HERE.parent
SCRIPT = HERE / "e2e_browser.mjs"
LAMBDA3_DIR = Path(os.environ.get("LAMBDA3_DIR",
                                  SOLUTION.parent.parent / "07" / "LAMBDA3")).resolve()
NODE = shutil.which("node")
SKIP_EXIT = 77
TIMEOUT_S = 180  # a normal run takes about 15-20 s

pytestmark = [
    pytest.mark.skipif(NODE is None, reason="Node.js is needed to run tests/e2e_browser.mjs"),
    pytest.mark.skipif(not (HERE / "node_modules" / "playwright-core").is_dir(),
                       reason="playwright-core is not installed (run: npm ci --prefix tests)"),
    pytest.mark.skipif(not (LAMBDA3_DIR / "lambda3.py").is_file(),
                       reason=f"LAMBDA3 (lambda3.py) not found in {LAMBDA3_DIR}"),
]


def free_port():  # TEST-ONLY HELPER
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def e2e(tmp_path_factory):
    artifacts = tmp_path_factory.mktemp("e2e_artifacts")
    env = {**os.environ, "E2E_PORT": str(free_port()), "E2E_ARTIFACTS": str(artifacts),
           "LAMBDA3_DIR": str(LAMBDA3_DIR)}
    # start_new_session: on a timeout, kill the whole group (node, server.py,
    # Chromium, LAMBDA3 workers) so nothing outlives the test.
    proc = subprocess.Popen([NODE, str(SCRIPT)], cwd=SOLUTION, env=env, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            start_new_session=True)
    try:
        output, _ = proc.communicate(timeout=TIMEOUT_S)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        output, _ = proc.communicate()
        pytest.fail(f"e2e_browser.mjs did not finish in {TIMEOUT_S} s:\n{output}")
    finally:
        # Also reap anything the script left behind in its group (for example
        # server.py if the script crashed before its own cleanup ran).
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()
    if proc.returncode == SKIP_EXIT:
        pytest.skip("e2e_browser.mjs prerequisites missing: " + output.strip().splitlines()[-1])
    lines = [ln for ln in output.splitlines() if ln.startswith("E2E_RESULT ")]
    assert lines, f"no E2E_RESULT line (exit {proc.returncode}):\n{output}"
    result = json.loads(lines[-1][len("E2E_RESULT "):])
    return {"returncode": proc.returncode, "output": output, "result": result,
            "artifacts": artifacts}


def step(e2e, fragment):
    """The single step whose message contains `fragment`."""
    found = [s for s in e2e["result"]["steps"] if fragment in s["msg"]]
    assert len(found) == 1, f"expected one step matching {fragment!r}:\n{e2e['output']}"
    return found[0]


def test_browser_run_exits_0_with_every_step_passed(e2e):
    r = e2e["result"]
    assert e2e["returncode"] == 0, e2e["output"]
    assert r["passed"] == r["total"] and r["total"] >= 15, e2e["output"]
    assert all(s["ok"] for s in r["steps"]), e2e["output"]
    assert Path(r["artifacts"]) == e2e["artifacts"]


def test_browser_signs_in_with_an_httponly_cookie_and_no_client_storage(e2e):
    assert step(e2e, "sign in lands on the studio")["ok"]
    assert step(e2e, "session cookie is HttpOnly/SameSite=Strict/Path=/")["ok"]
    assert step(e2e, "localStorage and sessionStorage are empty")["ok"]


def test_browser_saves_and_reloads_a_program(e2e):
    assert step(e2e, "program saved (revision 1)")["ok"]
    assert step(e2e, "program run through real /rpc")["ok"]
    assert step(e2e, "after a page reload the saved program reloads")["ok"]


def test_browser_keeps_the_unsaved_edit_across_a_real_session_loss(e2e):
    assert step(e2e, "sign-in dialog opens, edit still in the editor")["ok"]
    assert step(e2e, "retried and committed")["ok"]


def test_browser_collection_run_passes_value_and_lambda3_error_cases(e2e):
    assert step(e2e, "value case and an expected-syntax-error case")["ok"]
    summary = step(e2e, "collection run summary")
    assert summary["ok"] and "2 passed" in summary["msg"], summary
    assert step(e2e, "collection is still listed after reload")["ok"]


def test_browser_sign_out_ends_the_session_and_logs_stay_clean(e2e):
    assert step(e2e, "sign out returns to /signin")["ok"]
    assert step(e2e, "GET /api/v1/programs -> 401")["ok"]
    assert step(e2e, "no unexpected page errors")["ok"]
    assert step(e2e, "server log has no password")["ok"]
    assert (e2e["artifacts"] / "e2e-03-collection-run.png").is_file()
