"""List snapshots behind opaque cursors (API.md §6.3).

A snapshot is the ordered list of record objects captured on a first page.
Records are immutable, so the list stays a faithful copy of that moment.

Cursor text: "c1.<token>.<kind>.<offset>". Clients must treat it as opaque.

Not thread-safe by itself. The service only uses it while holding the store
lock.
"""

import re
import secrets
import time
from collections import OrderedDict

from .errors import InvalidRequest

_CURSOR_RE = re.compile(r"c1\.([A-Za-z0-9_-]{22})\.([a-z]+)\.([1-9][0-9]{0,8})")


def _cursor_error(problem, message):
    return InvalidRequest(message, location="query", field="cursor", problem=problem)


class SnapshotRegistry:
    def __init__(self, ttl_seconds, max_snapshots, clock=time.monotonic):
        self._ttl = ttl_seconds
        self._max = max_snapshots
        self._clock = clock
        # token -> (kind, items, last_used); order = least recently used first
        self._snaps = OrderedDict()

    def __len__(self):
        return len(self._snaps)

    def _purge_expired(self, now):
        for token in [t for t, (_k, _i, used) in self._snaps.items() if now - used > self._ttl]:
            del self._snaps[token]

    def create(self, kind, items, offset):
        """Store items and return the cursor for position `offset`."""
        now = self._clock()
        self._purge_expired(now)
        token = secrets.token_urlsafe(16)  # 128 bits, 22 chars
        while token in self._snaps:
            token = secrets.token_urlsafe(16)
        self._snaps[token] = (kind, items, now)
        while len(self._snaps) > self._max:
            self._snaps.popitem(last=False)
        return self._cursor(token, kind, offset)

    def resolve(self, cursor, kind):
        """Return (token, items, offset) for a cursor sent to the `kind` list."""
        m = _CURSOR_RE.fullmatch(cursor)
        if m is None:
            raise _cursor_error("malformed", "cursor is not valid; request the first page again")
        token, cursor_kind, offset = m.group(1), m.group(2), int(m.group(3))
        if cursor_kind != kind:
            raise _cursor_error("wrong_list", f"cursor does not belong to the {kind} list")
        now = self._clock()
        self._purge_expired(now)
        entry = self._snaps.get(token)
        if entry is None:
            raise _cursor_error("expired", "cursor has expired; request the first page again")
        snap_kind, items, _used = entry
        if snap_kind != kind:
            raise _cursor_error("wrong_list", f"cursor does not belong to the {kind} list")
        if offset >= len(items):
            raise _cursor_error("malformed", "cursor is not valid; request the first page again")
        self._snaps[token] = (snap_kind, items, now)
        self._snaps.move_to_end(token)
        return token, items, offset

    def cursor_for(self, token, kind, offset):
        return self._cursor(token, kind, offset)

    @staticmethod
    def _cursor(token, kind, offset):
        return f"c1.{token}.{kind}.{offset}"
