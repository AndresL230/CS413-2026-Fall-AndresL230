"""Application rules for programs, collections, revisions, and pagination."""

from __future__ import annotations

import copy
import secrets
from datetime import datetime, timezone
from typing import Any

from .errors import ApiError
from .store import Store
from .validation import MAX_CASES_PER_COLLECTION, MAX_TOTAL_RECORDS


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class DatabaseService:
    """Domain operations coordinated over an injectable repository."""

    def __init__(self, store: Store) -> None:
        self.store = store

    def _record_count(self) -> int:
        return len(self.store.programs) + len(self.store.collections) + sum(
            len(collection["cases"]) for collection in self.store.collections.values()
        )

    @staticmethod
    def _new_id() -> str:
        return secrets.token_urlsafe(16)

    @staticmethod
    def _copy(record: dict[str, Any]) -> dict[str, Any]:
        return copy.deepcopy(record)

    def _ensure_capacity(self, additional: int = 1) -> None:
        if self._record_count() + additional > MAX_TOTAL_RECORDS:
            raise ApiError(409, "capacity_limit", "The service record capacity has been reached.")

    @staticmethod
    def _ensure_unique_name(records: dict[str, dict[str, Any]], name: str, current_id: str | None = None) -> None:
        if any(key != current_id and row["name"] == name for key, row in records.items()):
            raise ApiError(409, "duplicate_name", "That name is already in use.")

    @staticmethod
    def _require_match(record: dict[str, Any], if_match: str | None) -> None:
        if if_match is None:
            raise ApiError(428, "precondition_required", "Send the current ETag in If-Match.", current_revision=record["revision"])
        expected = f'"{record["revision"]}"'
        if if_match.strip() != expected:
            raise ApiError(409, "revision_conflict", "The record changed since it was read.", current_revision=record["revision"])

    def _find(self, records: dict[str, dict[str, Any]], record_id: str) -> dict[str, Any]:
        record = records.get(record_id)
        if record is None:
            raise ApiError(404, "record_not_found", "The requested record was not found.")
        return record

    def create_program(self, fields: dict[str, str]) -> dict[str, Any]:
        with self.store.transaction():
            self._ensure_capacity()
            self._ensure_unique_name(self.store.programs, fields["name"])
            now = utc_now()
            row = {"id": self._new_id(), **fields, "created_at": now, "updated_at": now, "revision": 1}
            self.store.programs[row["id"]] = row
            return self._copy(row)

    def get_program(self, record_id: str) -> dict[str, Any]:
        with self.store.transaction():
            return self._copy(self._find(self.store.programs, record_id))

    def update_program(self, record_id: str, fields: dict[str, str], if_match: str | None) -> dict[str, Any]:
        with self.store.transaction():
            row = self._find(self.store.programs, record_id)
            self._require_match(row, if_match)
            self._ensure_unique_name(self.store.programs, fields["name"], record_id)
            row.update(fields)
            row["updated_at"] = utc_now()
            row["revision"] += 1
            return self._copy(row)

    def delete_program(self, record_id: str, if_match: str | None) -> None:
        with self.store.transaction():
            row = self._find(self.store.programs, record_id)
            self._require_match(row, if_match)
            del self.store.programs[record_id]

    def create_collection(self, fields: dict[str, str]) -> dict[str, Any]:
        with self.store.transaction():
            self._ensure_capacity()
            self._ensure_unique_name(self.store.collections, fields["name"])
            now = utc_now()
            row = {"id": self._new_id(), **fields, "created_at": now, "updated_at": now, "revision": 1, "cases": []}
            self.store.collections[row["id"]] = row
            return self._copy(row)

    def get_collection(self, record_id: str) -> dict[str, Any]:
        with self.store.transaction():
            return self._copy(self._find(self.store.collections, record_id))

    def update_collection(self, record_id: str, fields: dict[str, str], if_match: str | None) -> dict[str, Any]:
        with self.store.transaction():
            row = self._find(self.store.collections, record_id)
            self._require_match(row, if_match)
            self._ensure_unique_name(self.store.collections, fields["name"], record_id)
            row.update(fields)
            row["updated_at"] = utc_now()
            row["revision"] += 1
            return self._copy(row)

    def delete_collection(self, record_id: str, if_match: str | None) -> None:
        with self.store.transaction():
            row = self._find(self.store.collections, record_id)
            self._require_match(row, if_match)
            del self.store.collections[record_id]

    def add_case(self, collection_id: str, fields: dict[str, Any], if_match: str | None) -> dict[str, Any]:
        with self.store.transaction():
            collection = self._find(self.store.collections, collection_id)
            self._require_match(collection, if_match)
            if len(collection["cases"]) >= MAX_CASES_PER_COLLECTION:
                raise ApiError(409, "capacity_limit", "This collection has reached its case limit.")
            self._ensure_capacity()
            if any(case["name"] == fields["name"] for case in collection["cases"]):
                raise ApiError(409, "duplicate_name", "That case name is already in use in this collection.")
            case = {"id": self._new_id(), **copy.deepcopy(fields)}
            collection["cases"].append(case)
            self._touch(collection)
            return self._copy(collection)

    def update_case(self, collection_id: str, case_id: str, fields: dict[str, Any], if_match: str | None) -> dict[str, Any]:
        with self.store.transaction():
            collection = self._find(self.store.collections, collection_id)
            case = self._find_case(collection, case_id)
            self._require_match(collection, if_match)
            if any(other["id"] != case_id and other["name"] == fields["name"] for other in collection["cases"]):
                raise ApiError(409, "duplicate_name", "That case name is already in use in this collection.")
            case.update(copy.deepcopy(fields))
            self._touch(collection)
            return self._copy(collection)

    def delete_case(self, collection_id: str, case_id: str, if_match: str | None) -> dict[str, Any]:
        with self.store.transaction():
            collection = self._find(self.store.collections, collection_id)
            index = next((i for i, case in enumerate(collection["cases"]) if case["id"] == case_id), None)
            if index is None:
                raise ApiError(404, "record_not_found", "The requested case was not found.")
            self._require_match(collection, if_match)
            collection["cases"].pop(index)
            self._touch(collection)
            return self._copy(collection)

    @staticmethod
    def _find_case(collection: dict[str, Any], case_id: str) -> dict[str, Any]:
        for case in collection["cases"]:
            if case["id"] == case_id:
                return case
        raise ApiError(404, "record_not_found", "The requested case was not found.")

    @staticmethod
    def _touch(collection: dict[str, Any]) -> None:
        collection["updated_at"] = utc_now()
        collection["revision"] += 1

    def list_records(self, kind: str, limit: int, cursor: str | None) -> dict[str, Any]:
        with self.store.transaction():
            records = self.store.programs if kind == "programs" else self.store.collections
            if cursor is None:
                # Snapshot stores complete representations so later mutations cannot
                # alter records already promised to this cursor chain.
                snapshot_id = secrets.token_urlsafe(18)
                snapshot = tuple(self._copy(records[key]) for key in sorted(records))
                offset = 0
            else:
                if len(cursor) > 256 or cursor not in self.store.cursors:
                    raise ApiError(400, "invalid_request", "The cursor is invalid or belongs to an expired service session.") from None
                snapshot_id, offset = self.store.cursors[cursor]
                snapshot = self.store.snapshots[snapshot_id]
            page = [self._copy(row) for row in snapshot[offset : offset + limit]]
            next_offset = offset + len(page)
            next_cursor = None
            if next_offset < len(snapshot):
                self.store.snapshots[snapshot_id] = snapshot
                next_cursor = secrets.token_urlsafe(24)
                self.store.cursors[next_cursor] = (snapshot_id, next_offset)
            return {"items": page, "next_cursor": next_cursor}
