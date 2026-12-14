"""SQLite backend: connections, transactions, the record store, and accounts.

`Database` owns one connection per thread (threading.local). Each connection
gets the pragmas in schema.PRAGMAS. A thread's connection is closed when the
thread ends (its thread-local holder is collected) or when Database.close()
runs.

Transactions are explicit: `BEGIN IMMEDIATE` for writes, `BEGIN` for reads.
A nested transaction() on the same thread joins the outer one. COMMIT
failures are raised, never swallowed; any exception rolls back.

All SQL is parameterized. Request values never become SQL text.
"""

import os
import sqlite3
import threading
import weakref
from contextlib import contextmanager
from pathlib import Path

from . import schema
from .models import Account, Collection, Expected, Program, TestCase
from .store import CASES, COLLECTIONS, PROGRAMS, NameTaken, Store


class _Holder:
    """Per-thread connection state. When the owning thread ends, the
    thread-local drops the holder and its finalizer closes the connection."""

    __slots__ = ("conn", "depth", "write", "__weakref__")

    def __init__(self, conn):
        self.conn = conn
        self.depth = 0
        self.write = False


def _prepare_private_file(path):
    """Create the database directory (0700) and file (0600) if missing.

    The file holds password verifiers, so it must not be readable by other
    local users. SQLite gives its -wal/-shm files the main file's mode.
    An existing database file is tightened to 0600.
    """
    parent = path.parent
    if not parent.exists():
        parent.mkdir(parents=True, mode=0o700)
        os.chmod(parent, 0o700)  # mkdir's mode is reduced by the umask
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
    except FileExistsError:
        pass
    os.chmod(path, 0o600)


class Database:
    def __init__(self, path):
        self.path = str(path)
        if self.path == ":memory:" or self.path.startswith("file:"):
            raise ValueError("Database needs a file path (one shared file for all threads)")
        _prepare_private_file(Path(self.path))
        self._local = threading.local()
        self._lock = threading.Lock()
        self._finalizers = []
        self._closed = False
        schema.migrate(self.connection())

    # ----------------------------------------------------------- connections

    def connection(self):
        """This thread's connection, opened on first use."""
        holder = getattr(self._local, "holder", None)
        if holder is not None and holder.conn is not None:
            return holder.conn
        with self._lock:
            if self._closed:
                raise RuntimeError("database is closed")
            # check_same_thread=False only so close() and finalizers may close
            # it from another thread; each connection is used by one thread.
            conn = schema.connect(self.path, check_same_thread=False)
            holder = _Holder(conn)
            self._finalizers = [f for f in self._finalizers if f.alive]
            self._finalizers.append(weakref.finalize(holder, conn.close))
        self._local.holder = holder
        return conn

    def _discard_connection(self):
        holder = getattr(self._local, "holder", None)
        if holder is not None:
            self._local.holder = None
            try:
                holder.conn.close()
            except sqlite3.Error:
                pass

    def close(self):
        """Close every connection this Database opened."""
        with self._lock:
            self._closed = True
            finalizers, self._finalizers = self._finalizers, []
        for finalizer in finalizers:
            finalizer()
        self._local = threading.local()

    def open_connection_count(self):
        """Connections still open (for diagnostics and checks)."""
        with self._lock:
            return sum(1 for f in self._finalizers if f.alive)

    # ---------------------------------------------------------- transactions

    @contextmanager
    def transaction(self, write):
        """One transaction on this thread's connection; yields the connection."""
        conn = self.connection()
        holder = self._local.holder
        if holder.depth > 0:
            if write and not holder.write:
                raise RuntimeError("cannot start a write transaction inside a read transaction")
            holder.depth += 1
            try:
                yield conn
            finally:
                holder.depth -= 1
            return

        conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        holder.depth, holder.write = 1, write
        try:
            yield conn
        except BaseException:
            holder.depth = 0
            self._rollback(conn)
            raise
        holder.depth = 0
        try:
            conn.execute("COMMIT")
        except BaseException:
            self._rollback(conn)
            raise

    def _rollback(self, conn):
        if not conn.in_transaction:
            return
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            # The connection is in an unknown state: drop it so the next use
            # on this thread opens a fresh one. The original error propagates.
            self._discard_connection()


def _is_unique_violation(exc, *columns):
    """True if exc is a UNIQUE failure on exactly these table.column names."""
    if getattr(exc, "sqlite_errorname", None) not in (None, "SQLITE_CONSTRAINT_UNIQUE"):
        return False
    text = str(exc)
    return text.startswith("UNIQUE constraint failed: ") and \
        text[len("UNIQUE constraint failed: "):] == ", ".join(columns)


# ---------------------------------------------------------------- row mapping

_PROGRAM_COLS = "id, name, source, description, created_at, updated_at, revision"
_COLLECTION_COLS = "id, name, description, created_at, updated_at, revision"
_CASE_COLS = ("id, name, source, expected_kind, expected_value, expected_category, "
              "description")


def _program(row):
    return Program(id=row[0], name=row[1], source=row[2], description=row[3],
                   created_at=row[4], updated_at=row[5], revision=row[6])


def _case(row):
    kind, value, category = row[3], row[4], row[5]
    expected = (Expected(kind="value", value=value) if kind == "value"
                else Expected(kind="error", category=category))
    return TestCase(id=row[0], name=row[1], source=row[2], expected=expected,
                    description=row[6])


def _collection(row, cases):
    return Collection(id=row[0], name=row[1], description=row[2], created_at=row[3],
                      updated_at=row[4], revision=row[5], cases=tuple(cases))


def _case_params(collection_id, position, case):
    exp = case.expected
    return (collection_id, case.id, position, case.name, case.source, exp.kind,
            exp.value if exp.kind == "value" else None,
            exp.category if exp.kind == "error" else None,
            case.description)


_TABLES = {PROGRAMS: "programs", COLLECTIONS: "collections", CASES: "cases"}


def _table(kind):
    try:
        return _TABLES[kind]
    except KeyError:
        raise ValueError(f"unknown kind {kind!r}") from None


# ---------------------------------------------------------------------- store

class SQLiteStore(Store):
    def __init__(self, db):
        self._db = db

    def transaction(self, write):
        return self._db.transaction(write)

    def _conn(self):
        return self._db.connection()

    def id_exists(self, kind, record_id):
        table = _table(kind)  # fixed identifier from _TABLES, never request data
        row = self._conn().execute(f"SELECT 1 FROM {table} WHERE id = ? LIMIT 1",
                                   (record_id,)).fetchone()
        return row is not None

    def _cases_of(self, collection_id):
        rows = self._conn().execute(
            f"SELECT {_CASE_COLS} FROM cases WHERE collection_id = ? ORDER BY position",
            (collection_id,),
        ).fetchall()
        return [_case(r) for r in rows]

    def get(self, kind, owner_id, record_id):
        conn = self._conn()
        if kind == PROGRAMS:
            row = conn.execute(
                f"SELECT {_PROGRAM_COLS} FROM programs WHERE id = ? AND owner_id = ?",
                (record_id, owner_id),
            ).fetchone()
            return _program(row) if row else None
        if kind == COLLECTIONS:
            row = conn.execute(
                f"SELECT {_COLLECTION_COLS} FROM collections WHERE id = ? AND owner_id = ?",
                (record_id, owner_id),
            ).fetchone()
            return _collection(row, self._cases_of(row[0])) if row else None
        raise ValueError(f"unknown kind {kind!r}")

    def list(self, kind, owner_id):
        conn = self._conn()
        if kind == PROGRAMS:
            rows = conn.execute(
                f"SELECT {_PROGRAM_COLS} FROM programs WHERE owner_id = ? ORDER BY seq",
                (owner_id,),
            ).fetchall()
            return [_program(r) for r in rows]
        if kind == COLLECTIONS:
            rows = conn.execute(
                f"SELECT {_COLLECTION_COLS} FROM collections WHERE owner_id = ? ORDER BY seq",
                (owner_id,),
            ).fetchall()
            by_collection = {r[0]: [] for r in rows}
            case_rows = conn.execute(
                "SELECT c.collection_id, "
                + ", ".join(f"c.{col.strip()}" for col in _CASE_COLS.split(","))
                + " FROM cases AS c JOIN collections AS k ON k.id = c.collection_id"
                  " WHERE k.owner_id = ? ORDER BY c.collection_id, c.position",
                (owner_id,),
            ).fetchall()
            for r in case_rows:
                by_collection[r[0]].append(_case(r[1:]))
            return [_collection(r, by_collection[r[0]]) for r in rows]
        raise ValueError(f"unknown kind {kind!r}")

    def count(self, kind, owner_id):
        if kind not in (PROGRAMS, COLLECTIONS):
            raise ValueError(f"unknown kind {kind!r}")
        table = _table(kind)
        return self._conn().execute(f"SELECT COUNT(*) FROM {table} WHERE owner_id = ?",
                                    (owner_id,)).fetchone()[0]

    def count_cases(self, owner_id):
        return self._conn().execute(
            "SELECT COUNT(*) FROM cases AS c JOIN collections AS k ON k.id = c.collection_id"
            " WHERE k.owner_id = ?",
            (owner_id,),
        ).fetchone()[0]

    def name_taken(self, kind, owner_id, name, exclude_id=None):
        if kind not in (PROGRAMS, COLLECTIONS):
            raise ValueError(f"unknown kind {kind!r}")
        table = _table(kind)
        # `=` on TEXT uses BINARY collation: exact, case-sensitive (API.md §11).
        row = self._conn().execute(
            f"SELECT 1 FROM {table} WHERE owner_id = ? AND name = ? AND id IS NOT ? LIMIT 1",
            (owner_id, name, exclude_id),
        ).fetchone()
        return row is not None

    def _write_cases(self, collection):
        conn = self._conn()
        conn.execute("DELETE FROM cases WHERE collection_id = ?", (collection.id,))
        self._insert_cases(collection)

    def _insert_cases(self, collection):
        try:
            self._conn().executemany(
                "INSERT INTO cases (collection_id, id, position, name, source, expected_kind,"
                " expected_value, expected_category, description)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [_case_params(collection.id, i, c) for i, c in enumerate(collection.cases)],
            )
        except sqlite3.IntegrityError as exc:
            if _is_unique_violation(exc, "cases.collection_id", "cases.name"):
                raise NameTaken(CASES) from exc
            raise

    def insert(self, kind, owner_id, record):
        conn = self._conn()
        try:
            if kind == PROGRAMS:
                conn.execute(
                    "INSERT INTO programs (id, owner_id, name, source, description,"
                    " created_at, updated_at, revision) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (record.id, owner_id, record.name, record.source, record.description,
                     record.created_at, record.updated_at, record.revision),
                )
            elif kind == COLLECTIONS:
                conn.execute(
                    "INSERT INTO collections (id, owner_id, name, description,"
                    " created_at, updated_at, revision) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (record.id, owner_id, record.name, record.description,
                     record.created_at, record.updated_at, record.revision),
                )
            else:
                raise ValueError(f"unknown kind {kind!r}")
        except sqlite3.IntegrityError as exc:
            table = _table(kind)
            if _is_unique_violation(exc, f"{table}.owner_id", f"{table}.name"):
                raise NameTaken(kind) from exc
            raise
        if kind == COLLECTIONS and record.cases:
            self._insert_cases(record)

    def put(self, kind, owner_id, record):
        conn = self._conn()
        try:
            if kind == PROGRAMS:
                cur = conn.execute(
                    "UPDATE programs SET name = ?, source = ?, description = ?,"
                    " updated_at = ?, revision = ? WHERE id = ? AND owner_id = ?",
                    (record.name, record.source, record.description, record.updated_at,
                     record.revision, record.id, owner_id),
                )
            elif kind == COLLECTIONS:
                cur = conn.execute(
                    "UPDATE collections SET name = ?, description = ?,"
                    " updated_at = ?, revision = ? WHERE id = ? AND owner_id = ?",
                    (record.name, record.description, record.updated_at, record.revision,
                     record.id, owner_id),
                )
            else:
                raise ValueError(f"unknown kind {kind!r}")
        except sqlite3.IntegrityError as exc:
            table = _table(kind)
            if _is_unique_violation(exc, f"{table}.owner_id", f"{table}.name"):
                raise NameTaken(kind) from exc
            raise
        if cur.rowcount != 1:
            raise LookupError(f"{kind} {record.id!r} not found for this owner")
        if kind == COLLECTIONS:
            self._write_cases(record)

    def delete(self, kind, owner_id, record_id):
        if kind not in (PROGRAMS, COLLECTIONS):
            raise ValueError(f"unknown kind {kind!r}")
        table = _table(kind)
        cur = self._conn().execute(f"DELETE FROM {table} WHERE id = ? AND owner_id = ?",
                                   (record_id, owner_id))
        if cur.rowcount != 1:
            raise LookupError(f"{kind} {record_id!r} not found for this owner")


# ------------------------------------------------------------------- accounts

_ACCOUNT_COLS = "id, username, username_key, verifier, created_at"


def _account(row):
    return Account(id=row[0], username=row[1], username_key=row[2], verifier=row[3],
                   created_at=row[4])


class SQLiteAccountRepository:
    def __init__(self, db):
        self._db = db

    def create_account(self, account):
        """Insert atomically. False if the username_key is already taken."""
        try:
            with self._db.transaction(write=True) as conn:
                conn.execute(
                    f"INSERT INTO accounts ({_ACCOUNT_COLS}) VALUES (?, ?, ?, ?, ?)",
                    (account.id, account.username, account.username_key, account.verifier,
                     account.created_at),
                )
        except sqlite3.IntegrityError as exc:
            if _is_unique_violation(exc, "accounts.username_key"):
                return False
            raise
        return True

    def find_by_username_key(self, username_key):
        with self._db.transaction(write=False) as conn:
            row = conn.execute(f"SELECT {_ACCOUNT_COLS} FROM accounts WHERE username_key = ?",
                               (username_key,)).fetchone()
        return _account(row) if row else None

    def get_account(self, user_id):
        with self._db.transaction(write=False) as conn:
            row = conn.execute(f"SELECT {_ACCOUNT_COLS} FROM accounts WHERE id = ?",
                               (user_id,)).fetchone()
        return _account(row) if row else None

    def update_verifier(self, user_id, verifier):
        """Replace the stored verifier; committed when this returns.
        Raises LookupError if the account does not exist."""
        with self._db.transaction(write=True) as conn:
            cur = conn.execute("UPDATE accounts SET verifier = ? WHERE id = ?",
                               (verifier, user_id))
            if cur.rowcount != 1:
                raise LookupError("account not found")
