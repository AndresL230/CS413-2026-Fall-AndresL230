"""Spec test item 10 ("transaction interruption leaves consistent data") and
durability demonstration 2: fault injection and controlled process
termination around transaction commit never corrupt the database or expose
a partial mutation. API.md §18, §19, §20.

A real child process (tests/crash_child.py) opens the database through the
real Database/SQLiteStore/DatabaseService and dies with os._exit(1) at an
injected point of a real case or collection mutation:

  mid_rows       some case rows of the rewrite are written, no COMMIT
  before_commit  every write is done, COMMIT never runs
  after_commit   COMMIT returned, the process dies before any response

Then the parent reopens the database and checks: `PRAGMA integrity_check`
is ok, `PRAGMA foreign_key_check` is empty, `studio_db.admin.check_database`
is ok, and the WHOLE database (every row of every table) equals EXACTLY the
prior committed state (pre-commit crash) or EXACTLY the complete new state
(post-commit crash). The new state is computed by running the same
deterministic mutation without a crash on a copy of the prior database.
Finally the owner signs in over HTTP on the recovered database and reads the
full collection JSON (case order included).

A second test SIGKILLs a child at random moments while it loops through
committed mutations, several times on the same database.
"""

import json
import os
import random
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from conftest import VALUE_42, TestApp
from crash_child import LOOP_CASES, big_source, db_state, sqlite_checks
from studio_db.admin import check_database

TEST_ONLY_HELPERS = [
    "tests/crash_child.py: child process that monkeypatches schema.connect with a "
    "crash-injecting connection wrapper (os._exit at chosen points), PRAGMA cache_size=1, "
    "a fixed clock and fixed token_hex",
    "SIGKILL of a child process looping through committed mutations",
    "direct SQL reads (crash_child.db_state, sqlite_checks)",
]

MYSOLUTION = Path(__file__).resolve().parent.parent
CHILD = Path(__file__).resolve().parent / "crash_child.py"
N_CASES = 12
pytestmark = pytest.mark.skipif(not hasattr(os, "fork"), reason="needs POSIX processes")


def _run_child(db, owner, scenario, point, cid):
    return subprocess.run(
        [sys.executable, str(CHILD), str(db), owner, scenario, point, cid],
        cwd=MYSOLUTION, capture_output=True, text=True, timeout=120,
    )


@pytest.fixture
def prior(tmp_path):
    """A closed database with two accounts and a collection of N_CASES big cases."""
    db = tmp_path / "live" / "studio.sqlite3"
    app = TestApp(db)
    owner = app.user("crash_owner")
    other = app.user("bystander")
    owner.create_program("keep", "1 + 1")
    other.create_program("theirs", "2")
    coll = owner.create_collection("target", description="before")
    for i in range(N_CASES):
        coll = owner.add_case(coll["id"], coll["revision"], name=f"case{i:02d}",
                              source=big_source(f"case{i}"),
                              expected={"kind": "value", "value": str(i)})
    other_coll = owner.create_collection("untouched")
    owner.add_case(other_coll["id"], 1, name="solo")
    prior_json = owner.get(f"/collections/{coll['id']}").get_json()["collection"]
    app.close()  # last connection closed: WAL checkpointed, files at rest
    assert not Path(str(db) + "-wal").exists()
    return {"db": db, "owner": owner.user["id"], "cid": coll["id"],
            "rows": db_state(db), "json": prior_json, "tmp": tmp_path}


def _assert_healthy(db):
    report = check_database(db)
    assert report.ok, report.problems
    integrity, fks = sqlite_checks(db)
    assert integrity == ["ok"]
    assert fks == []


def _http_view(db, cid):
    """Recovered DB served over HTTP: (status, collection JSON) as the owner."""
    app = TestApp(db)
    try:
        api = app.client()
        assert api.login("crash_owner").status_code == 200
        r = api.get(f"/collections/{cid}")
        out = (r.status_code, r.get_json())
        # The recovered database accepts new writes.
        assert api.post("/programs", {"name": "after-recovery", "source": "1"}).status_code == 201
        return out
    finally:
        app.close()


def _expected_new_state(prior, scenario):
    """Run the same mutation, without a crash, on a copy of the prior DB."""
    copy = prior["tmp"] / "expected" / "studio.sqlite3"
    copy.parent.mkdir(mode=0o700)
    shutil.copy2(prior["db"], copy)
    done = _run_child(copy, prior["owner"], scenario, "none", prior["cid"])
    assert done.returncode == 0, done.stderr
    result = json.loads(done.stdout.strip().splitlines()[-1])["result"]
    return db_state(copy), result


CRASHES = [
    (scenario, point)
    for scenario in ("add_case", "update_case", "delete_case", "update_collection")
    for point in ("mid_rows", "before_commit", "after_commit")
] + [("delete_collection", "before_commit"), ("delete_collection", "after_commit")]


@pytest.mark.parametrize("scenario,point", CRASHES, ids=[f"{s}-{p}" for s, p in CRASHES])
def test_crash_leaves_exactly_prior_or_exactly_new_state(prior, scenario, point):
    # uses TEST-ONLY HELPER: crash_child.py injected crash point
    expected_rows, expected_json = (None, None)
    if point == "after_commit":
        expected_rows, expected_json = _expected_new_state(prior, scenario)
        assert expected_rows != prior["rows"]

    proc = _run_child(prior["db"], prior["owner"], scenario, point, prior["cid"])
    assert proc.returncode == 1, (proc.returncode, proc.stdout, proc.stderr)
    assert "Traceback" not in proc.stderr, proc.stderr
    if point != "after_commit":
        info = json.loads(proc.stdout.strip().splitlines()[-1])
        assert info["crashed_at"] == point
        assert info["in_transaction"] is True  # died inside the open write transaction
        # Uncommitted pages really reached the -wal file before the crash, so
        # recovery had to discard them (not just an untouched file).
        assert info["wal_bytes"] > 0
        if point == "mid_rows":
            assert 0 < info["rows_written"] < info["rows_intended"]
    # The crash left the WAL behind (no clean close).
    assert Path(str(prior["db"]) + "-wal").exists()

    _assert_healthy(prior["db"])
    rows = db_state(prior["db"])
    if point == "after_commit":
        assert rows == expected_rows  # EXACTLY the complete new state
    else:
        assert rows == prior["rows"]  # EXACTLY the prior committed state

    status, body = _http_view(prior["db"], prior["cid"])
    if scenario == "delete_collection" and point == "after_commit":
        assert status == 404
    elif point == "after_commit":
        assert status == 200 and body["collection"] == expected_json
        assert body["collection"]["revision"] == prior["json"]["revision"] + 1
    else:
        assert status == 200 and body["collection"] == prior["json"]
    _assert_healthy(prior["db"])


def test_new_state_examples_are_complete(prior):
    """Sanity check of the expected states used above (complete, not partial)."""
    _, added = _expected_new_state(prior, "add_case")
    assert [c["name"] for c in added["cases"]] == \
        [c["name"] for c in prior["json"]["cases"]] + ["added"]
    assert added["cases"][-1]["source"] == big_source("added")


# ------------------------------------------------------------------ SIGKILL

def _loop_invariants(db, owner):
    """Every collection of the loop is a complete committed version."""
    rows = db_state(db)
    colls = [r for r in rows["collections"] if r[2] == owner and r[3].startswith("loop")]
    by_coll = {}
    for case in rows["cases"]:
        by_coll.setdefault(case[0], []).append(case)
    revisions = {}
    for coll in colls:
        cid, revision = coll[1], coll[7]
        cases = sorted(by_coll.get(cid, []), key=lambda c: c[2])
        n = len(cases)
        assert revision == n + 1, (cid, revision, n)  # one revision per add
        assert n <= LOOP_CASES
        assert [c[2] for c in cases] == list(range(n))  # positions 0..n-1
        assert [c[3] for c in cases] == [f"c{k}" for k in range(n)]  # names in order
        assert [c[4] for c in cases] == [f"{k} + 0" for k in range(n)]
        assert [c[6] for c in cases] == [str(k) for k in range(n)]  # expected values
        revisions[cid] = revision
    return revisions


def test_sigkill_during_committed_mutation_loop_never_corrupts(prior):
    # uses TEST-ONLY HELPER: crash_child.py "loop" scenario killed with SIGKILL
    rng = random.Random(413)
    observed = {}
    total_observed = 0
    for _round in range(5):
        proc = subprocess.Popen(
            [sys.executable, str(CHILD), str(prior["db"]), prior["owner"], "loop", "-"],
            cwd=MYSOLUTION, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            want = rng.randint(15, 40)
            deadline = time.monotonic() + 60
            got = 0
            while got < want and time.monotonic() < deadline:
                line = proc.stdout.readline()
                if not line:
                    break
                cid, rev = line.split()
                observed[cid] = max(observed.get(cid, 0), int(rev))
                got += 1
            assert got == want, proc.stderr.read() if proc.poll() is not None else "timeout"
            time.sleep(rng.uniform(0, 0.02))  # land somewhere inside a later mutation
            os.kill(proc.pid, signal.SIGKILL)
            proc.wait(timeout=30)
            assert proc.returncode == -signal.SIGKILL
            for line in proc.stdout.read().splitlines():  # lines printed before the kill
                cid, rev = line.split()
                observed[cid] = max(observed.get(cid, 0), int(rev))
                got += 1
            total_observed += got
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            proc.stdout.close()
            proc.stderr.close()

        _assert_healthy(prior["db"])
        revisions = _loop_invariants(prior["db"], prior["owner"])
        # Durable: every mutation the child reported as committed is there.
        for cid, rev in observed.items():
            assert revisions[cid] >= rev, (cid, revisions[cid], rev)
        assert sum(r - 1 for r in revisions.values()) >= total_observed

    # The untouched parts of the prior state are still exactly as before.
    rows = db_state(prior["db"])
    assert rows["accounts"] == prior["rows"]["accounts"]
    assert rows["programs"] == prior["rows"]["programs"]
    status, body = _http_view(prior["db"], prior["cid"])
    assert status == 200 and body["collection"] == prior["json"]


def test_recovered_database_after_crash_serves_identical_records_over_http(prior):
    """Crash during an add, then a clean restart: the owner's lists match."""
    proc = _run_child(prior["db"], prior["owner"], "add_case", "before_commit", prior["cid"])
    assert proc.returncode == 1
    app = TestApp(prior["db"])
    try:
        api = app.client()
        assert api.login("crash_owner").status_code == 200
        colls = api.get("/collections").get_json()["items"]
        assert [c["name"] for c in colls] == ["target", "untouched"]
        assert colls[0] == prior["json"]
        r = api.post(f"/collections/{prior['cid']}/cases",
                     {"name": "retry", "source": "42", "expected": VALUE_42},
                     if_match=f'"{prior["json"]["revision"]}"')
        assert r.status_code == 201  # the client's retry with the old ETag works
    finally:
        app.close()
