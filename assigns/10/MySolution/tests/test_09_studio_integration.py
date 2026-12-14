"""Item 9: studio-level integration demonstration against the real services.

Starts three real processes on free local ports:

  - the LAMBDA3 JSON-RPC service from Assign07 (not a mock),
  - this database service,
  - the studio server (static client + proxy for /api/v1 and /rpc),

then runs tests/studio_demo.mjs with Node. That script uses the studio's own
storage adapter, LAMBDA3 adapter and test runner, through the studio server,
the same way the browser page does. It saves and reloads a program, creates
a collection with one expected-value case and one expected-type-error case,
runs the collection through LAMBDA3, and prints a JSON report checked here.

Needs Node 18+ on PATH and Assign07 at ../../07/MySolution (or the path in
the LAMBDA3_DIR environment variable). The test is skipped, with the reason,
if either is missing or Node is too old.
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
SOLUTION = HERE.parent
LAMBDA3_DIR = Path(os.environ.get("LAMBDA3_DIR", SOLUTION.parent.parent / "07" / "MySolution")).resolve()
NODE = shutil.which("node")
MIN_NODE = 18  # first version with a built-in fetch, which the studio adapters use


def node_major():
    try:
        out = subprocess.run([NODE, "--version"], capture_output=True, text=True, timeout=10).stdout
        return int(out.strip().lstrip("v").split(".")[0])
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0


pytestmark = [
    pytest.mark.skipif(NODE is None, reason="Node.js is needed to run the studio's JavaScript modules"),
    pytest.mark.skipif(NODE is not None and node_major() < MIN_NODE,
                       reason=f"Node.js {MIN_NODE} or later is needed (built-in fetch)"),
    pytest.mark.skipif(not (LAMBDA3_DIR / "lambda_rpc").is_dir(),
                       reason=f"LAMBDA3 service (Assign07) not found at {LAMBDA3_DIR}"),
]

# Each service is started through its own create_app() so the port can be
# chosen here; the default ports (8000-8002) may be in use by a manual run.
LAMBDA3_CMD = ("import sys; sys.path.insert(0, {dir!r}); "
               "from lambda_rpc.transport import create_app; "
               "create_app().run(host='127.0.0.1', port={port}, threaded=True)")
DATABASE_CMD = ("import sys; sys.path.insert(0, {dir!r}); "
                "from studio_db.routes import create_app; "
                "create_app().run(host='127.0.0.1', port={port}, threaded=True)")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for_port(port, proc, name, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"{name} exited early:\n{proc.stdout.read()}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError(f"{name} did not open port {port} within {timeout} s")


@pytest.fixture(scope="module")
def stack():
    ports = {"lambda3": free_port(), "database": free_port(), "studio": free_port()}
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    commands = {
        "lambda3": ([sys.executable, "-c", LAMBDA3_CMD.format(dir=str(LAMBDA3_DIR), port=ports["lambda3"])],
                    LAMBDA3_DIR, env),
        "database": ([sys.executable, "-c", DATABASE_CMD.format(dir=str(SOLUTION), port=ports["database"])],
                     SOLUTION, env),
        "studio": ([sys.executable, str(SOLUTION / "studio_server.py")], SOLUTION, {
            **env,
            "STUDIO_PORT": str(ports["studio"]),
            "STUDIO_DB_URL": f"http://127.0.0.1:{ports['database']}",
            "STUDIO_LAMBDA_URL": f"http://127.0.0.1:{ports['lambda3']}",
        }),
    }
    procs = {}
    try:
        for name, (cmd, cwd, proc_env) in commands.items():
            procs[name] = subprocess.Popen(cmd, cwd=cwd, env=proc_env, text=True,
                                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            wait_for_port(ports[name], procs[name], name)
        yield {name: f"http://127.0.0.1:{port}" for name, port in ports.items()}
    finally:
        for proc in procs.values():
            proc.terminate()
        for proc in procs.values():
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()


@pytest.fixture(scope="module")
def report(stack):
    done = subprocess.run([NODE, str(HERE / "studio_demo.mjs"), stack["studio"]],
                          cwd=SOLUTION, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, f"studio demo failed:\n{done.stderr}"
    return json.loads(done.stdout.strip().splitlines()[-1])


def db_get(stack, path):
    """Read the database service directly, bypassing the studio, to confirm storage."""
    with urllib.request.urlopen(f"{stack['database']}/api/v1{path}", timeout=10) as resp:
        return resp.status, resp.headers.get("ETag"), json.loads(resp.read())


def test_studio_page_and_both_backends_are_reachable_through_the_studio_server(stack):
    with urllib.request.urlopen(stack["studio"] + "/", timeout=10) as resp:
        assert resp.status == 200
        assert "text/html" in resp.headers["Content-Type"]
    with urllib.request.urlopen(stack["studio"] + "/api/v1/health", timeout=10) as resp:
        assert json.loads(resp.read()) == {"status": "ok", "version": "1.0"}
    rpc = urllib.request.Request(
        stack["studio"] + "/rpc", method="POST",
        data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "lambda.interpret",
                         "params": {"source": "20 + 22"}}).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(rpc, timeout=30) as resp:
        assert json.loads(resp.read())["result"]["value"] == "42"


def test_program_is_saved_and_reloaded_in_a_later_session(stack, report):
    assert report["saved"]["createdRevision"] == 1
    assert report["saved"]["revision"] == 2
    reloaded = report["reloaded"]
    assert reloaded["id"] == report["saved"]["id"]
    assert reloaded["revision"] == 2
    assert reloaded["sourceMatches"] is True
    assert reloaded["description"] == "item 9 demo"

    status, etag, body = db_get(stack, f"/programs/{reloaded['id']}")
    assert status == 200 and etag == '"2"'
    assert "fact(6)" in body["program"]["source"]


def test_collection_is_stored_with_both_cases_in_order(stack, report):
    coll = report["collection"]
    assert coll["revision"] == 3  # created at 1, two case additions
    assert [c["name"] for c in coll["cases"]] == ["factorial of 6", "bool plus int"]
    assert coll["cases"][0]["expected"] == {"kind": "value", "value": "720"}
    assert coll["cases"][1]["expected"] == {"kind": "error", "category": "type"}

    _, etag, body = db_get(stack, f"/collections/{coll['id']}")
    assert etag == '"3"'
    assert [c["id"] for c in body["collection"]["cases"]] == [c["id"] for c in coll["cases"]]


def test_expected_value_case_passes_through_lambda3(report):
    value_case = report["results"][0]
    assert value_case["caseName"] == "factorial of 6"
    assert value_case["caseId"] == report["collection"]["cases"][0]["id"]
    assert value_case["outcome"]["status"] == "value"
    assert value_case["outcome"]["value"] == "720"
    assert value_case["verdict"] == "pass", value_case["reason"]


def test_expected_type_error_case_passes_through_lambda3(report):
    error_case = report["results"][1]
    assert error_case["caseName"] == "bool plus int"
    assert error_case["caseId"] == report["collection"]["cases"][1]["id"]
    assert error_case["source"] == "1 + true"
    assert error_case["outcome"]["status"] == "type_error"
    assert error_case["verdict"] == "pass", error_case["reason"]


def test_run_summary_reports_both_cases_passing(report):
    assert report["summary"]["total"] == 2
    assert report["summary"]["pass"] == 2
    assert all(report["summary"][k] == 0
               for k in ("fail", "error", "timeout", "environment", "cancelled"))
