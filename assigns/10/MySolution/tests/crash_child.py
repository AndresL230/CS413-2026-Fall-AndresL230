"""Crash-injection child process for tests/test_23_crash_recovery.py, plus
small read-only SQL helpers shared by the T3 test modules (test_20 to test_24).

TEST-ONLY HELPER. This file is not a test module (pytest does not collect it).

Run as a separate process:

    python tests/crash_child.py DB_PATH OWNER_ID SCENARIO POINT [COLLECTION_ID]

It opens DB_PATH through the real studio_db.sqlite_store.Database, the real
SQLiteStore and the real DatabaseService (same pragmas, same transactions as
the server), then runs one real mutation for OWNER_ID. A crash is injected by
wrapping each SQLite connection the Database opens (schema.connect is
monkeypatched inside this child only). The wrapper is transparent until the
mutation starts ("armed"); then, depending on POINT, it calls os._exit(1):

    mid_rows       inside the case-row INSERT: half of the rows are written,
                   then the process exits (no COMMIT ever runs)
    before_commit  every write of the mutation is done; the process exits
                   instead of executing COMMIT
    after_commit   COMMIT has returned; the process exits before the service
                   method returns (that is, before any HTTP response)
    none           no crash: the mutation completes and the child prints the
                   resulting collection JSON (used on a copy of the database
                   to compute the expected "complete new state")

Before a pre-commit exit the child prints one JSON line describing what was
written inside the open transaction, so the parent can prove the crash really
happened mid-mutation (rows written, uncommitted frames in the WAL file).

To make the crash meaningful, the child sets `PRAGMA cache_size=1`, so the
uncommitted pages spill into the -wal file before the exit; SQLite recovery
must then ignore those uncommitted frames.

IDs and timestamps are made deterministic (fixed clock, fixed token_hex) so a
`none` run on a copy produces byte-identical rows to an `after_commit` run.

SCENARIO "loop" ignores POINT: it adds cases forever (starting a new
collection every LOOP_CASES cases) and prints "<collection_id> <revision>"
after each committed mutation. The parent kills it with SIGKILL.
"""

import json
import os
import sqlite3
import sys
from pathlib import Path

FIXED_NOW = "2026-12-01T09:30:00.000Z"
FIXED_HEX = "00000000c0ffee00"
LOOP_CASES = 25
BIG = 3000  # characters per case source in the crash scenarios


# ------------------------------------------------------- shared SQL helpers

def db_state(path):
    """Every row of every table, by table, in a stable order (read through a
    separate plain connection; closed before returning)."""
    conn = sqlite3.connect(str(path), isolation_level=None)
    try:
        out = {}
        for table, order in (("accounts", "id"), ("programs", "seq"),
                             ("collections", "seq"), ("cases", "collection_id, position")):
            out[table] = conn.execute(f"SELECT * FROM {table} ORDER BY {order}").fetchall()
        out["user_version"] = conn.execute("PRAGMA user_version").fetchone()[0]
        return out
    finally:
        conn.close()


def sqlite_checks(path):
    """(integrity_check rows, foreign_key_check rows)."""
    conn = sqlite3.connect(str(path), isolation_level=None)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        integrity = [r[0] for r in conn.execute("PRAGMA integrity_check").fetchall()]
        fks = conn.execute("PRAGMA foreign_key_check").fetchall()
        return integrity, fks
    finally:
        conn.close()


def big_source(tag):
    """A valid LAMBDA3-ish source of about BIG characters."""
    body = " + ".join(["1"] * (BIG // 4))
    return f"{body} + 0 # {tag}"[:BIG]


# ---------------------------------------------------------------- the child

class _Crash:
    armed = False
    point = "none"


def _exit_now(info=None):
    if info is not None:
        sys.stdout.write(json.dumps(info) + "\n")
        sys.stdout.flush()
    os._exit(1)


class CrashConnection:
    """Transparent wrapper over sqlite3.Connection with crash points."""

    def __init__(self, conn, db_path):
        self._conn = conn
        self._db_path = db_path
        self._writing = False  # inside BEGIN IMMEDIATE (read transactions never crash)

    def _evidence(self, where):
        wal = Path(self._db_path + "-wal")
        return {
            "crashed_at": where,
            "in_transaction": self._conn.in_transaction,
            "wal_bytes": wal.stat().st_size if wal.exists() else 0,
        }

    def execute(self, sql, params=()):
        if sql == "BEGIN IMMEDIATE":
            self._writing = True
        crash_here = _Crash.armed and self._writing and sql == "COMMIT"
        if crash_here and _Crash.point == "before_commit":
            _exit_now(self._evidence("before_commit"))
        result = self._conn.execute(sql, params)
        if sql in ("COMMIT", "ROLLBACK"):
            self._writing = False
        if crash_here and _Crash.point == "after_commit":
            _exit_now()
        return result

    def executemany(self, sql, seq):
        if _Crash.armed and _Crash.point == "mid_rows" and sql.startswith("INSERT INTO cases"):
            rows = list(seq)
            half = rows[: max(1, len(rows) // 2)]
            self._conn.executemany(sql, half)
            info = self._evidence("mid_rows")
            info["rows_written"] = len(half)
            info["rows_intended"] = len(rows)
            _exit_now(info)
        return self._conn.executemany(sql, seq)

    def __getattr__(self, name):
        return getattr(self._conn, name)


def _open(db_path, limits=None):
    from studio_db import schema, service as service_mod, sqlite_store
    from studio_db.service import DatabaseService
    from studio_db.sqlite_store import Database, SQLiteStore

    real_connect = schema.connect

    def connect(path, **kw):
        conn = real_connect(path, **kw)
        conn.execute("PRAGMA cache_size=1")  # spill uncommitted pages into the WAL
        return CrashConnection(conn, str(path))

    sqlite_store.schema.connect = connect  # TEST-ONLY HELPER: monkeypatch in the child
    service_mod.secrets.token_hex = lambda n=8: FIXED_HEX  # deterministic new IDs
    db = Database(db_path)
    svc = DatabaseService(SQLiteStore(db), limits=limits, clock=lambda: FIXED_NOW)
    return db, svc


def _rev(svc, owner, cid):
    return f'"{svc.get_collection(owner, cid).revision}"'


def _mutate(svc, owner, scenario, cid):
    if scenario == "add_case":
        body = {"name": "added", "source": big_source("added"),
                "expected": {"kind": "value", "value": "999"}}
        return svc.add_case(owner, cid, _rev(svc, owner, cid), body)
    if scenario == "update_case":
        coll = svc.get_collection(owner, cid)
        target = coll.cases[len(coll.cases) // 2]
        body = {"name": target.name + "-edited", "source": big_source("edited"),
                "expected": {"kind": "error", "category": "type"}, "description": "edited"}
        return svc.update_case(owner, cid, target.id, f'"{coll.revision}"', body)
    if scenario == "delete_case":
        coll = svc.get_collection(owner, cid)
        return svc.delete_case(owner, cid, coll.cases[1].id, f'"{coll.revision}"')
    if scenario == "update_collection":
        return svc.update_collection(owner, cid, _rev(svc, owner, cid),
                                     {"name": "renamed", "description": "after"})
    if scenario == "delete_collection":
        svc.delete_collection(owner, cid, _rev(svc, owner, cid))
        return None
    raise SystemExit(f"unknown scenario {scenario}")


def _loop(svc, owner):
    while True:
        items, _ = svc.list_collections(owner, {"limit": ["100"]})
        mine = [c for c in items if c.name.startswith("loop")]
        coll = mine[-1] if mine else None
        if coll is None or len(coll.cases) >= LOOP_CASES:
            coll = svc.create_collection(owner, {"name": f"loop{len(mine)}"})
        k = len(coll.cases)
        coll = svc.add_case(owner, coll.id, f'"{coll.revision}"',
                            {"name": f"c{k}", "source": f"{k} + 0",
                             "expected": {"kind": "value", "value": str(k)}})
        sys.stdout.write(f"{coll.id} {coll.revision}\n")
        sys.stdout.flush()


def main(argv):
    db_path, owner, scenario, point = argv[:4]
    cid = argv[4] if len(argv) > 4 else None
    if scenario == "loop":
        # No crash wrapper and real random IDs: the parent kills this process.
        from studio_db.service import DatabaseService
        from studio_db.sqlite_store import Database, SQLiteStore
        db = Database(db_path)
        svc = DatabaseService(SQLiteStore(db))
        _loop(svc, owner)
        return 0
    db, svc = _open(db_path)
    _Crash.point = point
    _Crash.armed = True
    result = _mutate(svc, owner, scenario, cid)
    _Crash.armed = False
    if point != "none":
        # The crash point was never reached: report it and fail loudly.
        sys.stdout.write(json.dumps({"crashed_at": None}) + "\n")
        sys.stdout.flush()
        return 3
    sys.stdout.write(json.dumps({"result": None if result is None else result.to_json()}) + "\n")
    sys.stdout.flush()
    db.close()
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    sys.exit(main(sys.argv[1:]))
