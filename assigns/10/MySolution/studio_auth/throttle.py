"""In-memory throttle with exponential backoff (API.md §9).

Each key keeps `n` (counted attempts since the key's last success) and `last`
(time of the most recent counted attempt). A key is forgotten 900 s after
`last`. Once n >= T the key is blocked until last + min(30 * 2**(n - T), 900).
A request rejected with 429 is never counted. Keys are tuples such as
("login-acct", username_key, client_ip) or ("login-ip", client_ip).
"""

import math
import threading

from studio_db.errors import RateLimited

FORGET_SECONDS = 900.0
BASE_BLOCK = 30.0
MAX_BLOCK = 900.0
_PURGE_EVERY = 60.0


class Throttle:
    def __init__(self, clock):
        self._clock = clock
        self._lock = threading.Lock()
        self._state = {}  # key -> [n, last]
        self._last_purge = clock()

    def _live(self, key, now):
        st = self._state.get(key)
        if st is not None and now - st[1] >= FORGET_SECONDS:
            del self._state[key]
            return None
        return st

    def _purge(self, now):
        if now - self._last_purge < _PURGE_EVERY:
            return
        self._last_purge = now
        for k in [k for k, st in self._state.items() if now - st[1] >= FORGET_SECONDS]:
            del self._state[k]

    def _block_end(self, key, threshold, now):
        st = self._live(key, now)
        if st is None or st[0] < threshold:
            return None
        # Exponent capped so the float math cannot overflow; 30 * 2**5 > 900 already.
        end = st[1] + min(BASE_BLOCK * 2 ** min(st[0] - threshold, 6), MAX_BLOCK)
        return end if now < end else None

    def _raise_if_blocked(self, keys, now):
        ends = [e for e in (self._block_end(k, t, now) for k, t in keys) if e is not None]
        if ends:
            raise RateLimited(math.ceil(max(ends) - now))

    def _count(self, keys, now):
        for key, _ in keys:
            st = self._live(key, now)
            if st is None:
                self._state[key] = [1, now]
            else:
                st[0] += 1
                st[1] = now

    def check(self, keys):
        """Raise RateLimited if any (key, threshold) pair is blocked. Counts nothing."""
        with self._lock:
            now = self._clock()
            self._purge(now)
            self._raise_if_blocked(keys, now)

    def check_and_count(self, keys):
        """Atomic check, then count one attempt on every key (registration)."""
        with self._lock:
            now = self._clock()
            self._purge(now)
            self._raise_if_blocked(keys, now)
            self._count(keys, now)

    def record_failure(self, keys):
        with self._lock:
            self._count(keys, self._clock())

    def clear(self, key):
        with self._lock:
            self._state.pop(key, None)

    def __len__(self):
        with self._lock:
            return len(self._state)
