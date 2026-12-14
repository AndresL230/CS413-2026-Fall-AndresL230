"""Spec test item 10 ("backup, restore, and integrity checks work as
documented") and durability demonstrations 3 and 4: a backup is created and
restored with the documented commands, a restore is validated before it
replaces live data, and the backup is stored outside the live database file
and holds no secrets or raw session IDs. Also the private file modes of the
live database (API.md §19, README backup/restore section).

The CLI is run exactly as documented, as a separate process:
`python -m studio_db.admin {init,check,backup,restore} --db PATH`, from
MySolution/, always with an explicit --db (and --out) under a temp dir.
"""

import hashlib
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import SESSION_COOKIE, TestApp, assert_error
from crash_child import big_source, db_state
from studio_db import admin
from studio_db.config import Settings
from studio_db.routes import create_app

TEST_ONLY_HELPERS = [
    "byte-level corruption and direct SQL edits of COPIES of a database",
    "direct SQL reads (crash_child.db_state, sqlite3) of live DB and backups",
    "os.umask(0) in a child process to show the modes do not depend on the umask",
]

MYSOLUTION = Path(__file__).resolve().parent.parent
TABLES = {"accounts", "programs", "collections", "cases"}


def run_admin(*args):
    return subprocess.run([sys.executable, "-m", "studio_db.admin", *map(str, args)],
                          cwd=MYSOLUTION, capture_output=True, text=True, timeout=120)


def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def user_tables(path):
    conn = sqlite3.connect(str(path))
    try:
        rows = conn.execute("SELECT name, type FROM sqlite_schema "
                            "WHERE type IN ('table', 'view')").fetchall()
    finally:
        conn.close()
    return {name for name, _ in rows if not name.startswith("sqlite_")}


class Live:
    """A running app (open DB) with two users and some records."""

    def __init__(self, root):
        self.root = root
        self.db = root / "live" / "studio.sqlite3"
        self.app = TestApp(self.db)
        self.a = self.app.user("admin_a")
        self.b = self.app.user("admin_b")
        self.prog = self.a.create_program("keep", "1 + 2")
        self.doomed = self.a.create_program("doomed", "3")
        coll = self.a.create_collection("suite")
        for i in range(6):
            coll = self.a.add_case(coll["id"], coll["revision"], name=f"k{i}",
                                   source=big_source(f"k{i}"))
        self.coll = coll
        self.b.create_program("other", "4")

    def close(self):
        self.app.close()


@pytest.fixture
def live(tmp_path):
    w = Live(tmp_path)
    yield w
    w.close()


def corrupt(src, dest, how):
    """Make a damaged COPY of a closed database. TEST-ONLY HELPER."""
    shutil.copy2(src, dest)
    if how in ("page", "truncate", "header"):
        data = bytearray(dest.read_bytes())
        if how == "page":
            data[4096 * 3:4096 * 4] = b"\xff" * 4096
        elif how == "truncate":
            data = data[: len(data) // 2]
        else:
            data[0:16] = b"not sqlite!!!!!!"
        dest.write_bytes(bytes(data))
        return dest
    conn = sqlite3.connect(str(dest), isolation_level=None)
    try:
        if how == "orphan_case":  # a case whose collection does not exist
            conn.execute("PRAGMA foreign_keys=OFF")
            conn.execute("INSERT INTO cases (collection_id, id, position, name, source,"
                         " expected_kind, expected_value, expected_category, description)"
                         " VALUES ('col_missing', 'case_x', 0, 'x', '1', 'value', '1', NULL, '')")
        elif how == "sessions_table":  # an extra table, e.g. leaked session storage
            conn.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, user_id TEXT)")
        elif how.startswith("user_version="):
            conn.execute(f"PRAGMA user_version = {int(how.split('=')[1])}")
        else:
            raise ValueError(how)
    finally:
        conn.close()
    return dest


CORRUPTIONS = ["page", "truncate", "header", "orphan_case", "sessions_table"]


# --------------------------------------------------------------------- check

def test_check_is_ok_on_a_good_database_even_while_the_app_runs(live):
    r = run_admin("check", "--db", live.db)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "result: OK" in r.stdout
    assert "schema version: 1" in r.stdout and "journal mode: wal" in r.stdout
    assert "accounts=2" in r.stdout and "programs=3" in r.stdout and "cases=6" in r.stdout
    # Counts only: no usernames, verifiers, or row contents.
    for secret in ("$argon2", "admin_a", "admin_b", "keep", "doomed"):
        assert secret not in r.stdout + r.stderr
    assert admin.check_database(live.db).ok


@pytest.mark.parametrize("how", CORRUPTIONS)
def test_check_fails_nonzero_on_a_damaged_copy(live, how):
    live.close()
    bad = corrupt(live.db, live.root / f"bad-{how}.sqlite3", how)  # uses TEST-ONLY HELPER
    r = run_admin("check", "--db", bad)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "result: FAILED" in r.stdout
    assert not admin.check_database(bad).ok
    assert run_admin("check", "--db", live.db).returncode == 0  # original untouched


def test_check_of_a_missing_file_fails_and_creates_nothing(tmp_path):
    missing = tmp_path / "nope" / "studio.sqlite3"
    r = run_admin("check", "--db", missing)
    assert r.returncode == 2
    assert not missing.exists() and not missing.parent.exists()


# -------------------------------------------------------------------- backup

def test_backup_while_the_app_is_running(live):
    # A session exists (cookie in the browser jar) and a write just happened.
    cookie = live.a.cookie()
    csrf = live.a.csrf_token
    assert cookie and csrf
    live.a.create_program("just-before-backup", "5")
    out = live.root / "backups" / "b1.sqlite3"
    r = run_admin("backup", "--db", live.db, "--out", out)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "result: OK" in r.stdout
    assert "$argon2" not in r.stdout + r.stderr

    # Private file in a private directory, outside the live database files.
    assert out.is_file()
    assert mode(out) == 0o600
    assert mode(out.parent) == 0o700
    live_files = {live.db.resolve(), *(Path(str(live.db) + s).resolve()
                                      for s in ("-wal", "-shm", "-journal"))}
    assert out.resolve() not in live_files
    assert out.parent.resolve() != live.db.parent.resolve()
    # Self-contained: rollback-journal mode, no -wal/-shm needed beside it.
    assert not Path(str(out) + "-wal").exists()
    assert admin.check_database(out).ok
    assert admin.check_database(out).journal_mode == "delete"

    # Exactly the four tables: no session table, no session IDs, no CSRF tokens.
    assert user_tables(out) == TABLES
    blob = out.read_bytes()
    for secret in (cookie, csrf):
        assert secret.encode() not in blob
        assert hashlib.sha256(secret.encode()).hexdigest().encode() not in blob
        assert hashlib.sha256(secret.encode()).digest() not in blob
    # And it holds the committed library, including the last write.
    assert db_state(out) == db_state(live.db)
    # The app kept working during and after the backup.
    assert live.a.get("/programs").status_code == 200
    assert live.a.create_program("after-backup", "6")["name"] == "after-backup"


def test_backup_refuses_to_overwrite_the_live_database_or_an_existing_file(live):
    before = db_state(live.db)
    for dest in (live.db, Path(str(live.db) + "-wal")):
        r = run_admin("backup", "--db", live.db, "--out", dest)
        assert r.returncode == 2, r.stdout + r.stderr
    out = live.root / "backups" / "b.sqlite3"
    assert run_admin("backup", "--db", live.db, "--out", out).returncode == 0
    first = out.read_bytes()
    assert run_admin("backup", "--db", live.db, "--out", out).returncode == 2
    assert out.read_bytes() == first
    assert db_state(live.db) == before
    assert admin.check_database(live.db).ok


# ------------------------------------------------------------------- restore

def _backup(live, name="good.sqlite3"):
    out = live.root / "backups" / name
    r = run_admin("backup", "--db", live.db, "--out", out)
    assert r.returncode == 0, r.stderr
    return out


def _safety_copies(live):
    return sorted(live.db.parent.glob(live.db.name + ".pre-restore-*"))


@pytest.mark.parametrize("how", CORRUPTIONS)
def test_restore_refuses_a_damaged_backup_and_leaves_live_data_untouched(live, how):
    good = _backup(live)
    bad = corrupt(good, live.root / f"bad-{how}.sqlite3", how)  # uses TEST-ONLY HELPER
    live.close()
    before = db_state(live.db)
    before_bytes = live.db.read_bytes()
    r = run_admin("restore", bad, "--db", live.db, "--yes")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "backup failed validation" in r.stderr
    assert "live database was not touched" in r.stderr
    assert live.db.read_bytes() == before_bytes
    assert db_state(live.db) == before
    assert _safety_copies(live) == []


@pytest.mark.parametrize("version", [0, 2])
def test_restore_refuses_a_backup_with_the_wrong_schema_version(live, version):
    good = _backup(live)
    wrong = corrupt(good, live.root / f"v{version}.sqlite3", f"user_version={version}")
    live.close()
    before = db_state(live.db)
    r = run_admin("restore", wrong, "--db", live.db, "--yes")
    assert r.returncode == 1, r.stdout + r.stderr
    assert f"schema version is {version}, expected 1" in r.stderr
    assert db_state(live.db) == before
    assert _safety_copies(live) == []


def test_restore_refuses_while_the_server_has_the_database_open(live):
    good = _backup(live)
    before = db_state(live.db)
    # live.app (this pytest process) holds open connections: "the server".
    r = run_admin("restore", good, "--db", live.db, "--yes")
    assert r.returncode == 2, r.stdout + r.stderr
    assert "stop the server first" in r.stderr
    assert db_state(live.db) == before
    assert _safety_copies(live) == []
    # The running app is unaffected.
    assert live.a.get(f"/programs/{live.prog['id']}").status_code == 200
    assert live.a.create_program("still-writable", "1")["revision"] == 1


def test_restore_function_also_refuses_while_open(live):
    good = _backup(live)
    with pytest.raises(admin.ServerRunning):
        admin.restore_database(good, live.db, assume_yes=True)


def test_restore_without_yes_and_without_confirmation_changes_nothing(live):
    good = _backup(live)
    live.a.delete(f"/programs/{live.doomed['id']}", if_match='"1"')
    live.close()
    before = db_state(live.db)
    r = subprocess.run([sys.executable, "-m", "studio_db.admin", "restore", str(good),
                        "--db", str(live.db)], cwd=MYSOLUTION, input="no\n",
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 2
    assert db_state(live.db) == before


def test_restore_brings_back_deleted_data(live, make_app):
    good = _backup(live)
    backup_rows = db_state(good)
    old_cookie = live.a.cookie()
    # After the backup: delete records, add one, change a revision.
    a = live.a
    assert a.delete(f"/programs/{live.doomed['id']}", if_match='"1"').status_code == 204
    assert a.delete(f"/collections/{live.coll['id']}",
                    if_match=f'"{live.coll["revision"]}"').status_code == 204
    a.create_program("post-backup", "9")
    assert a.put(f"/programs/{live.prog['id']}", {"name": "keep", "source": "0"},
                 if_match='"1"').status_code == 200
    after_delete_rows = db_state(live.db)
    live.close()  # stop the server

    r = run_admin("restore", good, "--db", live.db, "--yes")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "result: OK" in r.stdout
    assert "$argon2" not in r.stdout + r.stderr
    assert db_state(live.db) == backup_rows
    assert run_admin("check", "--db", live.db).returncode == 0
    assert mode(live.db) == 0o600
    # A safety copy of the replaced database was kept, private.
    (safety,) = _safety_copies(live)
    assert mode(safety) == 0o600
    assert db_state(safety) == after_delete_rows

    # The restarted app serves the restored records; sessions were not revived.
    app2 = make_app(db_path=live.db)
    stale = app2.client()
    stale.client.set_cookie(SESSION_COOKIE, old_cookie)
    assert_error(stale.get("/programs"), 401, "authentication_required")
    a2 = app2.client()
    assert a2.login("admin_a").status_code == 200
    names = [p["name"] for p in a2.get("/programs").get_json()["items"]]
    assert names == ["keep", "doomed"]
    assert a2.get(f"/programs/{live.prog['id']}").get_json()["program"] == live.prog
    assert a2.get(f"/collections/{live.coll['id']}").get_json()["collection"] == live.coll


def test_backup_and_restore_functions_round_trip(live, tmp_path):
    """The importable functions behave like the CLI (same code path)."""
    dest = tmp_path / "fn-backups" / "b.sqlite3"
    assert admin.backup_database(live.db, dest) == dest.resolve()
    assert admin.check_database(dest).ok
    live.a.delete(f"/programs/{live.doomed['id']}", if_match='"1"')
    live.close()
    result = admin.restore_database(dest, live.db, assume_yes=True)
    assert result.report.ok and result.safety_copy is not None
    assert db_state(live.db) == db_state(dest)


# ---------------------------------------------------------------- file modes

def test_server_creates_the_live_database_0600_in_a_0700_directory(tmp_path):
    db = tmp_path / "fresh" / "data" / "studio.sqlite3"
    settings = Settings.from_env({"STUDIO_DB_PATH": str(db)})
    app = create_app(settings, rpc_app=None)  # the server's own default wiring
    try:
        client = app.test_client()
        assert client.get("/api/v1/health").status_code == 200
        assert db.is_file()
        assert mode(db) == 0o600
        assert mode(db.parent) == 0o700
        for side in ("-wal", "-shm"):
            p = Path(str(db) + side)
            if p.exists():
                assert mode(p) & 0o077 == 0, (side, oct(mode(p)))
    finally:
        app.extensions["studio_db.db"].close()


def test_live_database_modes_do_not_depend_on_the_umask(tmp_path):
    db = tmp_path / "umask0" / "studio.sqlite3"
    code = ("import os, sys; os.umask(0); sys.path.insert(0, '.');"
            "from studio_db.sqlite_store import Database;"
            f"d = Database({str(db)!r}); d.close()")
    r = subprocess.run([sys.executable, "-c", code], cwd=MYSOLUTION, capture_output=True,
                       text=True, timeout=60)  # uses TEST-ONLY HELPER: umask 0 child
    assert r.returncode == 0, r.stderr
    assert mode(db) == 0o600
    assert mode(db.parent) == 0o700


def test_an_existing_loose_database_file_is_tightened_to_0600(tmp_path):
    db = tmp_path / "loose" / "studio.sqlite3"
    TestApp(db).close()
    os.chmod(db, 0o644)
    assert any("chmod 600" in w for w in admin.check_database(db).warnings)
    TestApp(db).close()
    assert mode(db) == 0o600


def test_init_command_creates_a_private_database(tmp_path):
    db = tmp_path / "init" / "studio.sqlite3"
    r = run_admin("init", "--db", db)
    assert r.returncode == 0, r.stderr
    assert "schema version: 1" in r.stdout
    assert mode(db) == 0o600 and mode(db.parent) == 0o700
    assert user_tables(db) == TABLES
    assert run_admin("check", "--db", db).returncode == 0
