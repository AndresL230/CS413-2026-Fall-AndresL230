"""Database administration CLI: init, check, backup, restore (API.md §19, §20).

Run from the MySolution directory:

    python -m studio_db.admin init    [--db PATH]
    python -m studio_db.admin check   [--db PATH]
    python -m studio_db.admin backup  [--db PATH] [--out FILE | --dir DIR]
    python -m studio_db.admin restore BACKUP [--db PATH] [--yes]

`--db` defaults to Settings.from_env().db_path, so STUDIO_DB_PATH is honoured.

Exit codes: 0 ok, 1 a check failed (the database or backup is not healthy, or
a restore was refused because the backup did not validate), 2 usage or
environment error (missing file, server running, refused destination,
confirmation declined).

Output never contains row contents, usernames, or password verifiers: only
counts, table names, the schema version, and SQLite's own check messages.
Sessions are never in the database (API.md §20), so no backup holds a session
and no restore can revive one.

Validation (shared by `check`, `backup`, and both sides of `restore`):
  1. the file exists and opens read-only (`file:...?mode=ro`, never created),
  2. `PRAGMA integrity_check` returns "ok",
  3. `PRAGMA foreign_key_check` returns no rows,
  4. `PRAGMA user_version == SCHEMA_VERSION` exactly. An older backup is NOT
     restored directly: copy it, run `init --db COPY` to migrate the copy,
     then restore the copy. A newer one is refused.
  5. every table in EXPECTED_TABLES exists and there are no other tables or
     views except SQLite's internal `sqlite_*` tables.
"""

import argparse
import os
import shutil
import sqlite3
import sys
import tempfile
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import schema
from .config import MYSOLUTION_DIR, ConfigError, Settings

DEFAULT_BACKUP_DIR = MYSOLUTION_DIR / "backups"
LOCK_PROBE_SECONDS = 0.5
SIDE_SUFFIXES = ("-wal", "-shm", "-journal")
_MAX_CHECK_MESSAGES = 5


class AdminError(Exception):
    """Usage or environment problem (exit code 2)."""

    exit_code = 2


class ServerRunning(AdminError):
    pass


class ValidationFailed(Exception):
    """A database or backup did not pass the checks (exit code 1)."""

    exit_code = 1

    def __init__(self, message, report):
        super().__init__(message)
        self.report = report


# --------------------------------------------------------------------- report

@dataclass
class CheckReport:
    path: Path
    ok: bool = False
    problems: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    user_version: int | None = None
    journal_mode: str | None = None
    tables: tuple = ()
    unexpected_tables: tuple = ()
    counts: dict = field(default_factory=dict)

    def lines(self):
        out = [f"database: {self.path}"]
        if self.user_version is not None:
            out.append(f"schema version: {self.user_version} (expected {schema.SCHEMA_VERSION})")
        if self.journal_mode is not None:
            out.append(f"journal mode: {self.journal_mode}")
        if self.counts:
            out.append("counts: " + ", ".join(f"{t}={n}" for t, n in self.counts.items()))
        for w in self.warnings:
            out.append(f"warning: {w}")
        for p in self.problems:
            out.append(f"problem: {p}")
        out.append("result: " + ("OK" if self.ok else "FAILED"))
        return out


def _utc_stamp():
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _ro_uri(path):
    return "file:" + urllib.parse.quote(str(Path(path).resolve())) + "?mode=ro"


def _connect_ro(path):
    """Read-only connection that never creates the file."""
    conn = sqlite3.connect(_ro_uri(path), uri=True, timeout=5.0, isolation_level=None)
    conn.execute("PRAGMA foreign_keys=ON")  # harmless here; consistent with schema.PRAGMAS
    return conn


def _side_files(path):
    return [Path(str(path) + s) for s in SIDE_SUFFIXES]


def _check_conn(conn, report):
    """Run every check on an open connection; fill in report. Never reads row contents."""
    try:
        rows = conn.execute("PRAGMA integrity_check").fetchall()
    except sqlite3.DatabaseError as exc:
        report.problems.append(f"integrity_check could not run: {exc}")
        return
    messages = [r[0] for r in rows]
    if messages != ["ok"]:
        shown = messages[:_MAX_CHECK_MESSAGES]
        more = len(messages) - len(shown)
        report.problems.append(
            "integrity_check failed: " + "; ".join(shown) + (f" (+{more} more)" if more > 0 else "")
        )

    try:
        fk_rows = conn.execute("PRAGMA foreign_key_check").fetchall()
    except sqlite3.DatabaseError as exc:
        report.problems.append(f"foreign_key_check could not run: {exc}")
        fk_rows = []
    if fk_rows:
        per_table = {}
        for r in fk_rows:
            per_table[r[0]] = per_table.get(r[0], 0) + 1
        report.problems.append(
            "foreign_key_check found violations: "
            + ", ".join(f"{t}: {n}" for t, n in sorted(per_table.items()))
        )

    try:
        report.user_version = schema.user_version(conn)
        report.journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        objects = conn.execute(
            "SELECT name, type FROM sqlite_schema WHERE type IN ('table', 'view')"
        ).fetchall()
    except sqlite3.DatabaseError as exc:
        report.problems.append(f"schema could not be read: {exc}")
        return

    if report.user_version != schema.SCHEMA_VERSION:
        if report.user_version < schema.SCHEMA_VERSION:
            hint = " (older schema: migrate a copy with `init --db COPY` first)"
        else:
            hint = " (newer than this code supports)"
        report.problems.append(
            f"schema version is {report.user_version}, expected {schema.SCHEMA_VERSION}{hint}"
        )

    names = {name for name, _ in objects}
    report.tables = tuple(sorted(names))
    missing = [t for t in schema.EXPECTED_TABLES if t not in names]
    if missing:
        report.problems.append("missing tables: " + ", ".join(missing))
    unexpected = sorted(
        f"{name} ({kind})" if kind != "table" else name
        for name, kind in objects
        if name not in schema.EXPECTED_TABLES and not name.startswith("sqlite_")
    )
    report.unexpected_tables = tuple(unexpected)
    if unexpected:
        report.problems.append(
            "unexpected tables (only accounts, programs, collections, cases are allowed): "
            + ", ".join(unexpected)
        )

    for table in schema.EXPECTED_TABLES:
        if table in names:
            try:
                # table is a constant from schema.EXPECTED_TABLES, never user input
                report.counts[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            except sqlite3.DatabaseError as exc:
                report.problems.append(f"could not count {table}: {exc}")


def check_database(path) -> CheckReport:
    """Validate a database file read-only. Never creates or modifies it."""
    path = Path(path).expanduser().resolve()
    report = CheckReport(path=path)
    if not path.exists():
        report.problems.append("file does not exist")
        return report
    if not path.is_file():
        report.problems.append("not a regular file")
        return report
    mode = path.stat().st_mode & 0o777
    if mode & 0o077:
        report.warnings.append(
            f"file mode is {mode:o}; password verifiers are sensitive, use 600 (chmod 600)"
        )
    try:
        conn = _connect_ro(path)
    except sqlite3.Error as exc:
        report.problems.append(f"cannot open read-only: {exc}")
        return report
    try:
        _check_conn(conn, report)
    except sqlite3.DatabaseError as exc:
        report.problems.append(f"not a usable SQLite database: {exc}")
    finally:
        conn.close()
    report.ok = not report.problems
    return report


# ---------------------------------------------------------------------- helpers

def _fsync_dir(directory):
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _fsync_file(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _same_file(a, b):
    a, b = Path(a).resolve(), Path(b).resolve()
    if a == b:
        return True
    try:
        return a.exists() and b.exists() and os.path.samefile(a, b)
    except OSError:
        return False


def _is_live_or_side(dest, live):
    return any(_same_file(dest, p) for p in [Path(live), *_side_files(live)])


def _ensure_private_dir(directory):
    directory = Path(directory)
    if not directory.exists():
        directory.mkdir(mode=0o700, parents=True)
        os.chmod(directory, 0o700)  # mkdir's mode is masked by umask
    elif not directory.is_dir():
        raise AdminError(f"{directory} exists and is not a directory")
    return directory


def _new_temp(directory, prefix):
    """Create an empty 0600 temp file in directory; return its path."""
    fd, name = tempfile.mkstemp(dir=directory, prefix=prefix, suffix=".tmp")
    os.close(fd)
    os.chmod(name, 0o600)
    return Path(name)


def _remove_quietly(path):
    for p in [Path(path), *_side_files(path)]:
        try:
            p.unlink()
        except FileNotFoundError:
            pass


def _copy_with_backup_api(src_conn, dest_path):
    """Copy src_conn's database into dest_path (an empty file) as one
    consistent snapshot, then make dest a self-contained rollback-journal file
    so it needs no -wal/-shm next to it."""
    dest = sqlite3.connect(str(dest_path), isolation_level=None)
    try:
        src_conn.backup(dest)  # pages=-1: one step, one read snapshot of the source
        dest.execute("PRAGMA journal_mode=DELETE")
    finally:
        dest.close()
    os.chmod(dest_path, 0o600)
    _fsync_file(dest_path)


def _link_into_place(tmp, dest):
    """Move tmp to dest atomically, refusing to overwrite an existing dest."""
    try:
        os.link(tmp, dest)  # fails with FileExistsError if dest exists
    except FileExistsError:
        raise AdminError(f"destination already exists: {dest}") from None
    except OSError:
        # Filesystem without hard links: check-then-rename (small race window).
        if dest.exists():
            raise AdminError(f"destination already exists: {dest}") from None
        os.replace(tmp, dest)
    else:
        tmp.unlink()
    _fsync_dir(dest.parent)


# ----------------------------------------------------------------------- backup

def default_backup_path(directory=None):
    directory = Path(directory) if directory is not None else DEFAULT_BACKUP_DIR
    return directory / f"studio-{_utc_stamp()}.sqlite3"


def backup_database(src, dest) -> Path:
    """Online backup of src into the new file dest (SQLite backup API).

    Safe while the server runs (WAL: the backup reads one snapshot and does
    not block writers). Refuses to write onto the live DB or its -wal/-shm
    files and refuses an existing dest. Writes a temp file in dest's directory,
    validates it like `check` (which also proves it holds only the expected
    tables, so no session data), then renames it into place with mode 0600.
    Raises AdminError or ValidationFailed.
    """
    src = Path(src).expanduser().resolve()
    dest = Path(dest).expanduser().resolve()
    if not src.is_file():
        raise AdminError(f"database not found: {src}")
    if _is_live_or_side(dest, src):
        raise AdminError("refusing to write the backup onto the live database or its -wal/-shm files")
    if dest.exists():
        raise AdminError(f"destination already exists: {dest}")
    _ensure_private_dir(dest.parent)

    tmp = _new_temp(dest.parent, ".studio-backup-")
    try:
        try:
            src_conn = _connect_ro(src)
        except sqlite3.Error as exc:
            raise AdminError(f"cannot open database read-only: {exc}") from None
        try:
            _copy_with_backup_api(src_conn, tmp)
        except sqlite3.Error as exc:
            raise AdminError(f"backup failed: {exc}") from None
        finally:
            src_conn.close()
        report = check_database(tmp)
        report.path = dest
        if not report.ok:
            raise ValidationFailed("backup copy did not validate; nothing was written", report)
        _link_into_place(tmp, dest)
    finally:
        _remove_quietly(tmp)
    return dest


# ---------------------------------------------------------------------- restore

@dataclass
class RestoreResult:
    live: Path
    safety_copy: Path | None
    report: CheckReport


def _is_busy(exc):
    name = getattr(exc, "sqlite_errorname", "") or ""
    return name.startswith(("SQLITE_BUSY", "SQLITE_LOCKED")) or "locked" in str(exc)


def _lock_live(live):
    """Take an exclusive lock on the live DB, or raise ServerRunning.

    A plain BEGIN EXCLUSIVE is not enough in WAL mode: it only excludes other
    writers, and an idle server connection holds no write lock. With
    locking_mode=EXCLUSIVE the first read needs an exclusive lock on the
    database file itself, which fails while ANY other connection (in any
    process) has the database open, because WAL-mode connections keep a shared
    lock on the file. The returned connection keeps that lock until closed.
    """
    try:
        conn = schema.connect(live)  # same pragmas as the server
    except sqlite3.OperationalError as exc:
        if _is_busy(exc):
            raise ServerRunning(
                "the live database is in use (is the server running?): stop the server first"
            ) from None
        raise
    try:
        conn.execute(f"PRAGMA busy_timeout={int(LOCK_PROBE_SECONDS * 1000)}")
        conn.execute("PRAGMA locking_mode=EXCLUSIVE")
        conn.execute("BEGIN EXCLUSIVE")
        conn.execute("SELECT COUNT(*) FROM sqlite_schema").fetchone()
        conn.execute("COMMIT")  # the file lock stays: locking_mode=EXCLUSIVE
        busy, _log, _done = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        if busy:
            raise ServerRunning("could not checkpoint the live database: stop the server first")
    except sqlite3.OperationalError as exc:
        conn.close()
        if _is_busy(exc):
            raise ServerRunning(
                "the live database is in use (is the server running?): stop the server first"
            ) from None
        raise
    except BaseException:
        conn.close()
        raise
    return conn


def _confirm(live, backup):
    print(f"This replaces the live database {live}")
    print(f"with the backup {backup}.")
    print("A safety copy of the current live database is made first.")
    try:
        answer = input("Type 'yes' to continue: ")
    except EOFError:
        answer = ""
    return answer.strip().lower() == "yes"


def restore_database(backup, live, *, assume_yes=False, confirm=None) -> RestoreResult:
    """Replace the live database with a validated backup. The server must be stopped.

    Order (nothing live is touched until step 5):
      1. validate the backup read-only (integrity, foreign keys, version, tables);
      2. lock the live DB exclusively, else "stop the server first";
         checkpoint its WAL (TRUNCATE) while holding the lock;
      3. confirm (skipped with assume_yes);
      4. safety copy of the live DB: <live>.pre-restore-<UTC>, 0600;
      5. backup -> temp file next to the live DB, validate the temp copy;
         release the lock, os.replace temp onto the live path, remove stale
         -wal/-shm of the live DB;
      6. check the restored live DB.
    Raises ValidationFailed (backup or restored copy bad), ServerRunning,
    or AdminError (missing files, refused paths, declined confirmation).
    """
    backup = Path(backup).expanduser().resolve()
    live = Path(live).expanduser().resolve()
    confirm = confirm or _confirm

    if not backup.is_file():
        raise AdminError(f"backup not found: {backup}")
    if _is_live_or_side(backup, live):
        raise AdminError("the backup is the live database (or one of its -wal/-shm files)")

    # 1. Validate the backup before anything else.
    report = check_database(backup)
    if not report.ok:
        raise ValidationFailed("backup failed validation; the live database was not touched", report)

    live_exists = live.exists()
    if live_exists and not live.is_file():
        raise AdminError(f"live database path is not a regular file: {live}")
    if not live_exists:
        _ensure_private_dir(live.parent)

    # 2. Refuse if the server (or anything else) has the live DB open.
    lock = _lock_live(live) if live_exists else None
    safety = None
    tmp = None
    try:
        # 3. Confirmation.
        if not assume_yes and not confirm(live, backup):
            raise AdminError("restore cancelled; nothing was changed")

        # 4. Safety copy of the current live database.
        if lock is not None:
            safety = Path(f"{live}.pre-restore-{_utc_stamp()}")
            if safety.exists():
                raise AdminError(f"safety copy path already exists: {safety}")
            safety_tmp = _new_temp(live.parent, ".studio-prerestore-")
            try:
                try:
                    _copy_with_backup_api(lock, safety_tmp)
                except sqlite3.DatabaseError:
                    # A damaged live DB may defeat the backup API; we hold the
                    # exclusive lock and the WAL is checkpointed, so a byte copy
                    # of the main file is a consistent copy of what is there.
                    shutil.copyfile(live, safety_tmp)
                    os.chmod(safety_tmp, 0o600)
                    _fsync_file(safety_tmp)
                _link_into_place(safety_tmp, safety)
            finally:
                _remove_quietly(safety_tmp)

        # 5. Copy the backup next to the live DB and validate the copy.
        tmp = _new_temp(live.parent, ".studio-restore-")
        src = _connect_ro(backup)
        try:
            _copy_with_backup_api(src, tmp)
        finally:
            src.close()
        tmp_report = check_database(tmp)
        if not tmp_report.ok:
            raise ValidationFailed("the copied backup did not validate; the live database was not touched",
                                   tmp_report)

        if lock is not None:
            lock.close()  # releases the lock; WAL already checkpointed and truncated
            lock = None
        os.replace(tmp, live)
        tmp = None
        for side in _side_files(live):
            try:
                side.unlink()  # stale -wal/-shm belong to the old inode
            except FileNotFoundError:
                pass
        _fsync_dir(live.parent)
    finally:
        if lock is not None:
            lock.close()
        if tmp is not None:
            _remove_quietly(tmp)

    # 6. Check the restored live database.
    final = check_database(live)
    if not final.ok:
        raise ValidationFailed("restored database failed its check (safety copy kept)", final)
    return RestoreResult(live=live, safety_copy=safety, report=final)


# ------------------------------------------------------------------------ init

def init_database(path) -> int:
    """Create the DB if needed and migrate it; returns the schema version."""
    path = Path(path).expanduser().resolve()
    _ensure_private_dir(path.parent)
    created = not path.exists()
    conn = schema.connect(path)
    try:
        schema.migrate(conn)
        version = schema.user_version(conn)
    finally:
        conn.close()
    if created:
        os.chmod(path, 0o600)
    return version


# ------------------------------------------------------------------------- CLI

_EPILOG = """\
exit codes: 0 ok, 1 a check failed, 2 usage or environment error.
Output shows counts only: never row contents, usernames, or password verifiers.
Sessions live in server memory only; they are never in the database or a backup.
"""

_RESTORE_HELP = """\
Replace the live database with BACKUP. STOP THE SERVER FIRST: a running server
keeps its open connections on the old database file, so it would go on using
the replaced data. The restore refuses if it cannot lock the live database.
The backup is validated (integrity_check, foreign_key_check, schema version
must equal the current version, only the expected tables) before anything live
is touched. An older-version backup: copy it, run `init --db COPY`, restore
the copy. A safety copy <db>.pre-restore-<UTC time> (mode 600) is made first.
Restoring never revives sessions: they are process memory only.
"""


def _default_db():
    try:
        return Settings.from_env().db_path
    except ConfigError as exc:
        raise AdminError(f"configuration error: {exc}") from None


def _build_parser():
    parser = argparse.ArgumentParser(
        prog="python -m studio_db.admin",
        description="LAMBDA-studio database administration (run from MySolution/).",
        epilog=_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    db_help = "database file (default: STUDIO_DB_PATH or data/studio.sqlite3)"

    p = sub.add_parser("init", help="create the database if needed and apply migrations")
    p.add_argument("--db", type=Path, help=db_help)

    p = sub.add_parser("check", help="read-only integrity, foreign key, version and table check",
                       description="Open the database read-only (never creates it) and check "
                                   "integrity, foreign keys, schema version and tables. "
                                   "Prints row counts only.")
    p.add_argument("--db", type=Path, help=db_help)

    p = sub.add_parser("backup", help="online backup (safe while the server runs)",
                       description="Online backup with SQLite's backup API; safe while the server "
                                   "runs. The backup is validated, then renamed into place with "
                                   "mode 600 (directory 700). Default destination: "
                                   "backups/studio-<UTC time>.sqlite3.")
    p.add_argument("--db", type=Path, help=db_help)
    dest = p.add_mutually_exclusive_group()
    dest.add_argument("--out", type=Path, metavar="FILE", help="backup file to create (must not exist)")
    dest.add_argument("--dir", type=Path, metavar="DIR",
                      help="directory for studio-<UTC time>.sqlite3 (default: backups/)")

    p = sub.add_parser("restore", help="replace the live database with a backup (server stopped)",
                       description=_RESTORE_HELP,
                       formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("backup", type=Path, metavar="BACKUP", help="backup file to restore")
    p.add_argument("--db", type=Path, help=db_help)
    p.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    return parser


def _print_report(report, stream=sys.stdout):
    for line in report.lines():
        print(line, file=stream)


def main(argv=None):
    args = _build_parser().parse_args(argv)
    try:
        db = args.db if args.db is not None else _default_db()

        if args.command == "init":
            version = init_database(db)
            print(f"database: {Path(db).resolve()}")
            print(f"schema version: {version}")
            return 0

        if args.command == "check":
            if not Path(db).exists():
                raise AdminError(f"database not found: {Path(db).resolve()} (nothing was created)")
            report = check_database(db)
            _print_report(report)
            return 0 if report.ok else 1

        if args.command == "backup":
            dest = args.out if args.out is not None else default_backup_path(args.dir)
            path = backup_database(db, dest)
            report = check_database(path)
            print(f"backup written: {path} (mode {path.stat().st_mode & 0o777:o})")
            print("counts: " + ", ".join(f"{t}={n}" for t, n in report.counts.items()))
            print("contains only tables: " + ", ".join(schema.EXPECTED_TABLES)
                  + " (+ sqlite internal); no sessions or secrets")
            print("result: OK")
            return 0

        if args.command == "restore":
            result = restore_database(args.backup, db, assume_yes=args.yes)
            if result.safety_copy is not None:
                print(f"safety copy of the previous database: {result.safety_copy}")
            print(f"restored {Path(args.backup).resolve()} -> {result.live}")
            _print_report(result.report)
            print("Sessions are not restored: they live only in server memory, and the "
                  "required server stop already signed everyone out.")
            return 0

    except ValidationFailed as exc:
        print(f"error: {exc}", file=sys.stderr)
        _print_report(exc.report, stream=sys.stderr)
        return exc.exit_code
    except AdminError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return exc.exit_code
    except (sqlite3.Error, OSError, RuntimeError) as exc:
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    return 2  # unreachable: argparse requires a command


if __name__ == "__main__":
    sys.exit(main())
