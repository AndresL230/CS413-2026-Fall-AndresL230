"""Business rules: ownership, lookups, preconditions, uniqueness, capacity,
revisions, paging.

Every public method takes the signed-in account's ID (`owner_id`) first, then
already-parsed inputs (a JSON object, header text), and returns immutable
records or raises ApiError. Nothing here knows about Flask, HTTP status
codes, or SQL.

Order of checks for a mutation (API.md §2.1.1 steps 10-17), all inside one
write transaction (BEGIN IMMEDIATE): record exists for this owner -> If-Match
present -> If-Match well-formed -> If-Match current -> body fields -> unique
name within the owner -> capacity within the owner -> apply. A method returns
only after COMMIT.

Another account's record is invisible: it gives exactly the same
RecordNotFound as an unknown ID.
"""

import dataclasses
import secrets
from contextlib import contextmanager
from datetime import UTC, datetime

from . import config, validation
from .errors import (
    CapacityLimit,
    DuplicateName,
    PreconditionRequired,
    RecordNotFound,
    RevisionConflict,
)
from .models import Collection, Program, TestCase
from .snapshots import SnapshotRegistry
from .store import CASES, COLLECTIONS, PROGRAMS, NameTaken


def utc_now_iso():
    now = datetime.now(UTC)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


def _duplicate(kind, name):
    if kind == CASES:
        return DuplicateName(f'a test case named "{name}" already exists in this collection')
    return DuplicateName(f'a {kind[:-1]} named "{name}" already exists')


@contextmanager
def _name_backstop(name):
    """Map a UNIQUE-constraint hit (should not happen after the SELECT
    checks) to the same 409 duplicate_name."""
    try:
        yield
    except NameTaken as exc:
        raise _duplicate(exc.kind, name) from None


class DatabaseService:
    def __init__(self, store, limits=None, clock=utc_now_iso, snapshot_clock=None):
        self._store = store
        self._limits = dict(config.DEFAULTS)
        if limits:
            self._limits.update(limits)
        self._now = clock
        snapshot_args = {}
        if snapshot_clock is not None:
            snapshot_args["clock"] = snapshot_clock
        self._snapshots = SnapshotRegistry(
            self._limits["SNAPSHOT_TTL_SECONDS"], self._limits["SNAPSHOT_MAX"], **snapshot_args
        )

    @property
    def limits(self):
        return dict(self._limits)

    # ---------------------------------------------------------------- helpers

    def _new_id(self, prefix, kind):
        # IDs are unique across all accounts (API.md §10.4): unscoped check.
        while True:
            candidate = f"{prefix}_{secrets.token_hex(8)}"
            if not self._store.id_exists(kind, candidate):
                return candidate

    def _require(self, owner_id, kind, record_id):
        record = self._store.get(kind, owner_id, record_id)
        if record is None:
            raise RecordNotFound(f"{kind[:-1]} not found")
        return record

    @staticmethod
    def _require_case(collection, case_id):
        for index, case in enumerate(collection.cases):
            if case.id == case_id:
                return index
        raise RecordNotFound("test case not found")

    @staticmethod
    def _check_revision(record, if_match_header):
        if if_match_header is None:
            raise PreconditionRequired("If-Match header is required")
        sent = validation.if_match(if_match_header)
        if sent != record.revision:
            raise RevisionConflict(sent, record.revision)

    def _check_unique(self, owner_id, kind, name, exclude_id=None):
        if self._store.name_taken(kind, owner_id, name, exclude_id):
            raise _duplicate(kind, name)

    @staticmethod
    def _check_unique_case(collection, name, exclude_id=None):
        for case in collection.cases:
            if case.name == name and case.id != exclude_id:
                raise _duplicate(CASES, name)

    def _check_capacity(self, owner_id, kind, limit_key):
        maximum = self._limits[limit_key]
        if self._store.count(kind, owner_id) >= maximum:
            raise CapacityLimit(f"your account already holds {maximum} {kind}",
                                resource=kind, maximum=maximum)

    def _bump(self, record, **changes):
        return dataclasses.replace(
            record, revision=record.revision + 1, updated_at=self._now(), **changes
        )

    def _write(self):
        return self._store.transaction(write=True)

    def _read(self):
        return self._store.transaction(write=False)

    # ------------------------------------------------------------------ paging

    def _list(self, owner_id, kind, query_args):
        limit, cursor = validation.list_query(query_args, self._limits)
        if cursor is None:
            with self._read():
                items = self._store.list(kind, owner_id)
            page = items[:limit]
            next_cursor = None
            if len(items) > limit:
                next_cursor = self._snapshots.create(owner_id, kind, items, limit)
            return page, next_cursor
        token, items, offset = self._snapshots.resolve(owner_id, cursor, kind)
        end = offset + limit
        next_cursor = self._snapshots.cursor_for(token, kind, end) if end < len(items) else None
        return list(items[offset:end]), next_cursor

    def list_programs(self, owner_id, query_args):
        return self._list(owner_id, PROGRAMS, query_args)

    def list_collections(self, owner_id, query_args):
        return self._list(owner_id, COLLECTIONS, query_args)

    # ---------------------------------------------------------------- programs

    def create_program(self, owner_id, body):
        fields = validation.program_input(body, self._limits)
        with self._write():
            self._check_unique(owner_id, PROGRAMS, fields["name"])
            self._check_capacity(owner_id, PROGRAMS, "MAX_PROGRAMS")
            now = self._now()
            program = Program(
                id=self._new_id("prg", PROGRAMS),
                created_at=now, updated_at=now, revision=1, **fields,
            )
            with _name_backstop(fields["name"]):
                self._store.insert(PROGRAMS, owner_id, program)
        return program

    def get_program(self, owner_id, program_id):
        with self._read():
            return self._require(owner_id, PROGRAMS, program_id)

    def update_program(self, owner_id, program_id, if_match, body):
        with self._write():
            current = self._require(owner_id, PROGRAMS, program_id)
            self._check_revision(current, if_match)
            fields = validation.program_input(body, self._limits)
            self._check_unique(owner_id, PROGRAMS, fields["name"], exclude_id=program_id)
            updated = self._bump(current, **fields)
            with _name_backstop(fields["name"]):
                self._store.put(PROGRAMS, owner_id, updated)
        return updated

    def delete_program(self, owner_id, program_id, if_match):
        with self._write():
            current = self._require(owner_id, PROGRAMS, program_id)
            self._check_revision(current, if_match)
            self._store.delete(PROGRAMS, owner_id, program_id)

    # ------------------------------------------------------------- collections

    def create_collection(self, owner_id, body):
        fields = validation.collection_input(body, self._limits)
        with self._write():
            self._check_unique(owner_id, COLLECTIONS, fields["name"])
            self._check_capacity(owner_id, COLLECTIONS, "MAX_COLLECTIONS")
            now = self._now()
            collection = Collection(
                id=self._new_id("col", COLLECTIONS),
                created_at=now, updated_at=now, revision=1, cases=(), **fields,
            )
            with _name_backstop(fields["name"]):
                self._store.insert(COLLECTIONS, owner_id, collection)
        return collection

    def get_collection(self, owner_id, collection_id):
        with self._read():
            return self._require(owner_id, COLLECTIONS, collection_id)

    def update_collection(self, owner_id, collection_id, if_match, body):
        with self._write():
            current = self._require(owner_id, COLLECTIONS, collection_id)
            self._check_revision(current, if_match)
            fields = validation.collection_input(body, self._limits)
            self._check_unique(owner_id, COLLECTIONS, fields["name"], exclude_id=collection_id)
            updated = self._bump(current, **fields)  # cases untouched
            with _name_backstop(fields["name"]):
                self._store.put(COLLECTIONS, owner_id, updated)
        return updated

    def delete_collection(self, owner_id, collection_id, if_match):
        with self._write():
            current = self._require(owner_id, COLLECTIONS, collection_id)
            self._check_revision(current, if_match)
            self._store.delete(COLLECTIONS, owner_id, collection_id)  # cases cascade

    # ------------------------------------------------------------------ cases

    def add_case(self, owner_id, collection_id, if_match, body):
        with self._write():
            current = self._require(owner_id, COLLECTIONS, collection_id)
            self._check_revision(current, if_match)
            fields = validation.case_input(body, self._limits)
            self._check_unique_case(current, fields["name"])
            per_max = self._limits["MAX_CASES_PER_COLLECTION"]
            if len(current.cases) >= per_max:
                raise CapacityLimit(f"collection already has {per_max} cases",
                                    resource="cases_in_collection", maximum=per_max)
            total_max = self._limits["MAX_CASES_TOTAL"]
            if self._store.count_cases(owner_id) >= total_max:
                raise CapacityLimit(f"your account already holds {total_max} test cases",
                                    resource="cases_total", maximum=total_max)
            case = TestCase(id=self._new_id("case", CASES), **fields)
            updated = self._bump(current, cases=current.cases + (case,))
            with _name_backstop(fields["name"]):
                self._store.put(COLLECTIONS, owner_id, updated)
        return updated

    def update_case(self, owner_id, collection_id, case_id, if_match, body):
        with self._write():
            current = self._require(owner_id, COLLECTIONS, collection_id)
            index = self._require_case(current, case_id)
            self._check_revision(current, if_match)
            fields = validation.case_input(body, self._limits)
            self._check_unique_case(current, fields["name"], exclude_id=case_id)
            cases = list(current.cases)
            cases[index] = TestCase(id=case_id, **fields)
            updated = self._bump(current, cases=tuple(cases))
            with _name_backstop(fields["name"]):
                self._store.put(COLLECTIONS, owner_id, updated)
        return updated

    def delete_case(self, owner_id, collection_id, case_id, if_match):
        with self._write():
            current = self._require(owner_id, COLLECTIONS, collection_id)
            index = self._require_case(current, case_id)
            self._check_revision(current, if_match)
            cases = current.cases[:index] + current.cases[index + 1:]
            updated = self._bump(current, cases=cases)
            self._store.put(COLLECTIONS, owner_id, updated)
        return updated
