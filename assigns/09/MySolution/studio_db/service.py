"""Business rules: lookups, preconditions, uniqueness, capacity, revisions, paging.

Every public method takes already-parsed inputs (a JSON object, header text)
and returns immutable records or raises ApiError. Nothing here knows about
Flask or HTTP status codes.

Order of checks for a mutation (API.md §2.1 steps 7-14), all under the store
lock: record exists -> If-Match present -> If-Match well-formed -> If-Match
current -> body fields -> unique name -> capacity -> apply.
"""

import dataclasses
import secrets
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
from .store import COLLECTIONS, PROGRAMS


def utc_now_iso():
    now = datetime.now(UTC)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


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

    def _new_id(self, prefix, taken):
        while True:
            candidate = f"{prefix}_{secrets.token_hex(8)}"
            if not taken(candidate):
                return candidate

    def _require(self, kind, record_id):
        record = self._store.get(kind, record_id)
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

    def _check_unique(self, kind, name, exclude_id=None):
        for record in self._store.list(kind):
            if record.name == name and record.id != exclude_id:
                raise DuplicateName(f'a {kind[:-1]} named "{name}" already exists')

    @staticmethod
    def _check_unique_case(collection, name, exclude_id=None):
        for case in collection.cases:
            if case.name == name and case.id != exclude_id:
                raise DuplicateName(f'a test case named "{name}" already exists in this collection')

    def _check_capacity(self, kind, limit_key):
        maximum = self._limits[limit_key]
        if self._store.count(kind) >= maximum:
            raise CapacityLimit(f"the service already holds {maximum} {kind}",
                                resource=kind, maximum=maximum)

    def _total_cases(self):
        return sum(len(c.cases) for c in self._store.list(COLLECTIONS))

    def _bump(self, record, **changes):
        return dataclasses.replace(
            record, revision=record.revision + 1, updated_at=self._now(), **changes
        )

    # ------------------------------------------------------------------ paging

    def _list(self, kind, query_args):
        limit, cursor = validation.list_query(query_args, self._limits)
        with self._store.transaction():
            if cursor is None:
                items = self._store.list(kind)
                page = items[:limit]
                next_cursor = None
                if len(items) > limit:
                    next_cursor = self._snapshots.create(kind, items, limit)
                return page, next_cursor
            token, items, offset = self._snapshots.resolve(cursor, kind)
            end = offset + limit
            next_cursor = self._snapshots.cursor_for(token, kind, end) if end < len(items) else None
            return items[offset:end], next_cursor

    def list_programs(self, query_args):
        return self._list(PROGRAMS, query_args)

    def list_collections(self, query_args):
        return self._list(COLLECTIONS, query_args)

    # ---------------------------------------------------------------- programs

    def create_program(self, body):
        fields = validation.program_input(body, self._limits)
        with self._store.transaction():
            self._check_unique(PROGRAMS, fields["name"])
            self._check_capacity(PROGRAMS, "MAX_PROGRAMS")
            now = self._now()
            program = Program(
                id=self._new_id("prg", lambda i: self._store.get(PROGRAMS, i) is not None),
                created_at=now, updated_at=now, revision=1, **fields,
            )
            self._store.put(PROGRAMS, program)
            return program

    def get_program(self, program_id):
        with self._store.transaction():
            return self._require(PROGRAMS, program_id)

    def update_program(self, program_id, if_match, body):
        with self._store.transaction():
            current = self._require(PROGRAMS, program_id)
            self._check_revision(current, if_match)
            fields = validation.program_input(body, self._limits)
            self._check_unique(PROGRAMS, fields["name"], exclude_id=program_id)
            updated = self._bump(current, **fields)
            self._store.put(PROGRAMS, updated)
            return updated

    def delete_program(self, program_id, if_match):
        with self._store.transaction():
            current = self._require(PROGRAMS, program_id)
            self._check_revision(current, if_match)
            self._store.delete(PROGRAMS, program_id)

    # ------------------------------------------------------------- collections

    def create_collection(self, body):
        fields = validation.collection_input(body, self._limits)
        with self._store.transaction():
            self._check_unique(COLLECTIONS, fields["name"])
            self._check_capacity(COLLECTIONS, "MAX_COLLECTIONS")
            now = self._now()
            collection = Collection(
                id=self._new_id("col", lambda i: self._store.get(COLLECTIONS, i) is not None),
                created_at=now, updated_at=now, revision=1, cases=(), **fields,
            )
            self._store.put(COLLECTIONS, collection)
            return collection

    def get_collection(self, collection_id):
        with self._store.transaction():
            return self._require(COLLECTIONS, collection_id)

    def update_collection(self, collection_id, if_match, body):
        with self._store.transaction():
            current = self._require(COLLECTIONS, collection_id)
            self._check_revision(current, if_match)
            fields = validation.collection_input(body, self._limits)
            self._check_unique(COLLECTIONS, fields["name"], exclude_id=collection_id)
            updated = self._bump(current, **fields)  # cases untouched
            self._store.put(COLLECTIONS, updated)
            return updated

    def delete_collection(self, collection_id, if_match):
        with self._store.transaction():
            current = self._require(COLLECTIONS, collection_id)
            self._check_revision(current, if_match)
            self._store.delete(COLLECTIONS, collection_id)  # its cases go with it

    # ------------------------------------------------------------------ cases

    def add_case(self, collection_id, if_match, body):
        with self._store.transaction():
            current = self._require(COLLECTIONS, collection_id)
            self._check_revision(current, if_match)
            fields = validation.case_input(body, self._limits)
            self._check_unique_case(current, fields["name"])
            per_max = self._limits["MAX_CASES_PER_COLLECTION"]
            if len(current.cases) >= per_max:
                raise CapacityLimit(f"collection already has {per_max} cases",
                                    resource="cases_in_collection", maximum=per_max)
            total_max = self._limits["MAX_CASES_TOTAL"]
            if self._total_cases() >= total_max:
                raise CapacityLimit(f"the service already holds {total_max} test cases",
                                    resource="cases_total", maximum=total_max)
            taken = {c.id for c in current.cases}
            case = TestCase(id=self._new_id("case", taken.__contains__), **fields)
            updated = self._bump(current, cases=current.cases + (case,))
            self._store.put(COLLECTIONS, updated)
            return updated

    def update_case(self, collection_id, case_id, if_match, body):
        with self._store.transaction():
            current = self._require(COLLECTIONS, collection_id)
            index = self._require_case(current, case_id)
            self._check_revision(current, if_match)
            fields = validation.case_input(body, self._limits)
            self._check_unique_case(current, fields["name"], exclude_id=case_id)
            cases = list(current.cases)
            cases[index] = TestCase(id=case_id, **fields)
            updated = self._bump(current, cases=tuple(cases))
            self._store.put(COLLECTIONS, updated)
            return updated

    def delete_case(self, collection_id, case_id, if_match):
        with self._store.transaction():
            current = self._require(COLLECTIONS, collection_id)
            index = self._require_case(current, case_id)
            self._check_revision(current, if_match)
            cases = current.cases[:index] + current.cases[index + 1:]
            updated = self._bump(current, cases=cases)
            self._store.put(COLLECTIONS, updated)
            return updated
