"""List snapshots behind opaque cursors (API.md §13.2-§13.4).

A snapshot is the ordered tuple of record objects captured on a first page,
inside one read transaction. Records are immutable, so the tuple stays a
faithful copy of that moment.

Each snapshot belongs to the account that created it. Lookups are always for
one owner: another account's token is treated exactly like an unknown one
(`expired`). Each account keeps at most `max_per_account` live snapshots
(least recently used evicted first, within that account only). A snapshot
expires `ttl_seconds` after its last use.

Cursor text: "c1.<token>.<kind>.<offset>". Clients must treat it as opaque.

Thread-safe: every public method takes the registry's own lock.
"""

import re
import secrets
import threading
import time
from collections import OrderedDict

from .errors import InvalidRequest

_CURSOR_RE = re.compile(r"c1\.([A-Za-z0-9_-]{22})\.([a-z]+)\.([1-9][0-9]{0,8})")


def _cursor_error(problem, message):
    return InvalidRequest(message, location="query", field="cursor", problem=problem)


class _Snapshot:
    __slots__ = ("owner_id", "kind", "items", "last_used")

    def __init__(self, owner_id, kind, items, last_used):
        self.owner_id = owner_id
        self.kind = kind
        self.items = items
        self.last_used = last_used


class SnapshotRegistry:
    def __init__(self, ttl_seconds, max_per_account, clock=time.monotonic):
        self._ttl = ttl_seconds
        self._max = max(1, max_per_account)
        self._clock = clock
        self._lock = threading.Lock()
        # token -> _Snapshot, all accounts, least recently used first. Because
        # every use moves a token to the end, expired entries sit at the front.
        self._all = OrderedDict()
        # owner_id -> OrderedDict(token -> None), least recently used first.
        self._by_owner = {}

    def __len__(self):
        with self._lock:
            return len(self._all)

    def count_for(self, owner_id):
        with self._lock:
            return len(self._by_owner.get(owner_id, ()))

    # --------------------------------------------------------------- internal

    def _drop(self, token):
        snap = self._all.pop(token)
        owned = self._by_owner[snap.owner_id]
        del owned[token]
        if not owned:
            del self._by_owner[snap.owner_id]

    def _purge_expired(self, now):
        while self._all:
            token, snap = next(iter(self._all.items()))
            if now - snap.last_used <= self._ttl:
                break
            self._drop(token)

    def _touch(self, token, snap, now):
        snap.last_used = now
        self._all.move_to_end(token)
        self._by_owner[snap.owner_id].move_to_end(token)

    # ----------------------------------------------------------------- public

    def create(self, owner_id, kind, items, offset):
        """Store the owner's items and return the cursor for position `offset`."""
        items = tuple(items)
        with self._lock:
            now = self._clock()
            self._purge_expired(now)
            token = secrets.token_urlsafe(16)  # 128 bits, 22 chars
            while token in self._all:
                token = secrets.token_urlsafe(16)
            owned = self._by_owner.setdefault(owner_id, OrderedDict())
            while len(owned) >= self._max:
                self._drop(next(iter(owned)))
                owned = self._by_owner.setdefault(owner_id, OrderedDict())
            self._all[token] = _Snapshot(owner_id, kind, items, now)
            owned[token] = None
        return self._cursor(token, kind, offset)

    def resolve(self, owner_id, cursor, kind):
        """Return (token, items, offset) for a cursor sent by `owner_id` to the
        `kind` list.

        Check order (API.md §13.4): decode (malformed) -> lookup for this owner
        (expired) -> list kind (wrong_list) -> offset (malformed).
        """
        m = _CURSOR_RE.fullmatch(cursor)
        if m is None:
            raise _cursor_error("malformed", "cursor is not valid; request the first page again")
        token, cursor_kind, offset = m.group(1), m.group(2), int(m.group(3))
        with self._lock:
            now = self._clock()
            self._purge_expired(now)
            snap = self._all.get(token)
            if snap is None or snap.owner_id != owner_id:
                raise _cursor_error("expired", "cursor has expired; request the first page again")
            if cursor_kind != kind or snap.kind != kind:
                raise _cursor_error("wrong_list", f"cursor does not belong to the {kind} list")
            if offset >= len(snap.items):
                raise _cursor_error("malformed", "cursor is not valid; request the first page again")
            self._touch(token, snap, now)
            return token, snap.items, offset

    def cursor_for(self, token, kind, offset):
        return self._cursor(token, kind, offset)

    @staticmethod
    def _cursor(token, kind, offset):
        return f"c1.{token}.{kind}.{offset}"
