"""SQLite schema, connection settings, and migrations (API.md §19).

The schema version lives in `PRAGMA user_version`. `migrate()` applies every
step whose version is above the stored one, each step in its own
`BEGIN IMMEDIATE` transaction together with the `user_version` bump, so a
database is always at exactly one version.

Rules the schema does NOT enforce (they belong to the service, because the
limits are configurable): field lengths, capacities, and name trimming.
The UNIQUE constraints on names are a backstop behind the service's own
SELECT checks.
"""

import sqlite3

SCHEMA_VERSION = 1

EXPECTED_TABLES = ("accounts", "programs", "collections", "cases")

# Applied to every connection, in this order. journal_mode cannot change inside
# a transaction, so connect() runs these before anything else.
PRAGMAS = (
    "PRAGMA foreign_keys=ON",
    "PRAGMA journal_mode=WAL",
    "PRAGMA synchronous=FULL",
    "PRAGMA busy_timeout=5000",
)

_V1 = (
    """
    CREATE TABLE accounts (
        id           TEXT NOT NULL PRIMARY KEY,
        username     TEXT NOT NULL,
        username_key TEXT NOT NULL UNIQUE,
        verifier     TEXT NOT NULL,
        created_at   TEXT NOT NULL
    ) STRICT
    """,
    """
    CREATE TABLE programs (
        seq         INTEGER PRIMARY KEY AUTOINCREMENT,
        id          TEXT NOT NULL UNIQUE,
        owner_id    TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        name        TEXT NOT NULL,
        source      TEXT NOT NULL,
        description TEXT NOT NULL,
        created_at  TEXT NOT NULL,
        updated_at  TEXT NOT NULL,
        revision    INTEGER NOT NULL CHECK (revision >= 1),
        UNIQUE (owner_id, name)
    ) STRICT
    """,
    "CREATE INDEX programs_owner_seq ON programs(owner_id, seq)",
    """
    CREATE TABLE collections (
        seq         INTEGER PRIMARY KEY AUTOINCREMENT,
        id          TEXT NOT NULL UNIQUE,
        owner_id    TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        name        TEXT NOT NULL,
        description TEXT NOT NULL,
        created_at  TEXT NOT NULL,
        updated_at  TEXT NOT NULL,
        revision    INTEGER NOT NULL CHECK (revision >= 1),
        UNIQUE (owner_id, name)
    ) STRICT
    """,
    "CREATE INDEX collections_owner_seq ON collections(owner_id, seq)",
    """
    CREATE TABLE cases (
        collection_id     TEXT NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
        id                TEXT NOT NULL,
        position          INTEGER NOT NULL CHECK (position >= 0),
        name              TEXT NOT NULL,
        source            TEXT NOT NULL,
        expected_kind     TEXT NOT NULL CHECK (expected_kind IN ('value', 'error')),
        expected_value    TEXT,
        expected_category TEXT,
        description       TEXT NOT NULL,
        PRIMARY KEY (collection_id, id),
        UNIQUE (collection_id, name),
        UNIQUE (collection_id, position),
        CHECK (
            (expected_kind = 'value' AND expected_value IS NOT NULL
                AND expected_category IS NULL)
            OR
            (expected_kind = 'error' AND expected_value IS NULL
                AND expected_category IN ('syntax', 'type'))
        )
    ) STRICT
    """,
    # Case IDs are checked for global uniqueness when generated (API.md §10.4).
    "CREATE INDEX cases_id ON cases(id)",
)

# (version, statements), ascending. Append new steps; never edit old ones.
MIGRATIONS = ((1, _V1),)


def connect(path, *, check_same_thread=True):
    """Open a connection with the required pragmas applied.

    The connection is in autocommit mode (isolation_level=None): callers start
    transactions explicitly with BEGIN / BEGIN IMMEDIATE.
    """
    conn = sqlite3.connect(
        str(path), timeout=5.0, isolation_level=None, check_same_thread=check_same_thread
    )
    try:
        for pragma in PRAGMAS:
            row = conn.execute(pragma).fetchone()
            if pragma.startswith("PRAGMA journal_mode") and str(path) != ":memory:":
                if row is None or str(row[0]).lower() != "wal":
                    raise sqlite3.OperationalError(
                        f"could not enable WAL journal mode (got {row[0] if row else None!r})"
                    )
    except BaseException:
        conn.close()
        raise
    return conn


def user_version(conn):
    return conn.execute("PRAGMA user_version").fetchone()[0]


def migrate(conn):
    """Bring the database to SCHEMA_VERSION. Idempotent.

    Refuses a database whose version is newer than this code knows.
    """
    current = user_version(conn)
    if current > SCHEMA_VERSION:
        raise RuntimeError(
            f"database schema version {current} is newer than supported version {SCHEMA_VERSION}"
        )
    for version, statements in MIGRATIONS:
        if version <= current:
            continue
        conn.execute("BEGIN IMMEDIATE")
        try:
            # Another process may have migrated while we waited for the lock.
            if user_version(conn) >= version:
                conn.execute("COMMIT")
                continue
            for statement in statements:
                conn.execute(statement)
            # PRAGMA takes no parameters; `version` is a constant from MIGRATIONS.
            conn.execute(f"PRAGMA user_version = {int(version)}")
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        current = version
