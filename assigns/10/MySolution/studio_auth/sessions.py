"""In-memory sessions and anonymous CSRF contexts (API.md §6, §7).

Raw session IDs and CSRF context IDs are never stored: records are keyed by
SHA-256 of the raw value. All state lives in process memory and is guarded by
one lock, because the Flask server is threaded. Times come from an injectable
monotonic `clock` (seconds).
"""

import hashlib
import hmac
import re
import threading
from dataclasses import dataclass, field

TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{43}")
_PURGE_EVERY = 60.0
_CONTEXT_ID_MAX = 128  # cookie values longer than this are treated as unknown


def is_token(value):
    """Exact format of a session ID or CSRF token: 43 base64url characters."""
    return isinstance(value, str) and TOKEN_RE.fullmatch(value) is not None


def digest(raw):
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def tokens_equal(a, b):
    return hmac.compare_digest(a.encode("ascii"), b.encode("ascii"))


@dataclass(frozen=True)
class Session:
    """A validated session, as handed to routes. Never holds the raw session ID."""

    user_id: str
    csrf_token: str = field(repr=False)
    key: str = field(repr=False)  # SHA-256 hex of the raw session ID
    created_at: float = 0.0
    last_activity: float = 0.0


@dataclass
class _SessionRecord:
    user_id: str
    created_at: float
    last_activity: float
    csrf_token: str = field(repr=False)
    revoked: bool = False


@dataclass
class _AnonContext:
    csrf_token: str = field(repr=False)
    created_at: float


class SessionStore:
    def __init__(self, *, idle_seconds, absolute_seconds, anon_seconds, clock, token_factory):
        self._idle = idle_seconds
        self._absolute = absolute_seconds
        self._anon = anon_seconds
        self._clock = clock
        self._token = token_factory
        self._lock = threading.Lock()
        self._sessions = {}  # sha256(session id) -> _SessionRecord
        self._contexts = {}  # sha256(context id) -> _AnonContext
        self._last_purge = clock()

    # ---- helpers (call with the lock held)

    def _valid(self, rec, now):
        return (
            not rec.revoked
            and now - rec.last_activity < self._idle
            and now - rec.created_at < self._absolute
        )

    def _ctx_valid(self, ctx, now):
        return now - ctx.created_at < self._anon

    def _maybe_purge(self, now):
        if now - self._last_purge < _PURGE_EVERY:
            return
        self._last_purge = now
        for k in [k for k, r in self._sessions.items() if not self._valid(r, now)]:
            del self._sessions[k]
        for k in [k for k, c in self._contexts.items() if not self._ctx_valid(c, now)]:
            del self._contexts[k]

    def _lookup(self, session_id, now):
        if not is_token(session_id):
            return None, None
        key = digest(session_id)
        rec = self._sessions.get(key)
        if rec is None:
            return None, None
        if not self._valid(rec, now):
            del self._sessions[key]
            return None, None
        return key, rec

    @staticmethod
    def _view(key, rec):
        return Session(
            user_id=rec.user_id, csrf_token=rec.csrf_token, key=key,
            created_at=rec.created_at, last_activity=rec.last_activity,
        )

    def _new_token(self):
        token = self._token()
        if not is_token(token):
            raise RuntimeError("token factory must return 43 base64url characters")
        return token

    # ---- sessions

    def get(self, session_id, *, refresh):
        """Return a Session for a valid raw ID (optionally refreshing last_activity), else None."""
        with self._lock:
            now = self._clock()
            self._maybe_purge(now)
            key, rec = self._lookup(session_id, now)
            if rec is None:
                return None
            if refresh:
                rec.last_activity = now
            return self._view(key, rec)

    def create(self, user_id, *, revoke_session_id=None):
        """Start a session. Revokes the presented session (if any) first.

        Returns (raw session id, csrf token).
        """
        raw = self._new_token()
        csrf = self._new_token()
        with self._lock:
            now = self._clock()
            self._maybe_purge(now)
            if is_token(revoke_session_id):
                self._sessions.pop(digest(revoke_session_id), None)
            self._sessions[digest(raw)] = _SessionRecord(
                user_id=user_id, created_at=now, last_activity=now, csrf_token=csrf,
            )
        return raw, csrf

    def rotate_and_revoke_others(self, session):
        """Password change: new ID and CSRF token for `session` (created_at kept);
        every other session of the same user is revoked. Returns (raw id, csrf)."""
        raw = self._new_token()
        csrf = self._new_token()
        with self._lock:
            now = self._clock()
            for k in [k for k, r in self._sessions.items() if r.user_id == session.user_id]:
                self._sessions[k].revoked = True
                del self._sessions[k]
            self._sessions[digest(raw)] = _SessionRecord(
                user_id=session.user_id, created_at=session.created_at,
                last_activity=now, csrf_token=csrf,
            )
        return raw, csrf

    def revoke(self, key):
        with self._lock:
            rec = self._sessions.pop(key, None)
            if rec is not None:
                rec.revoked = True

    def current_csrf(self, key):
        """The live CSRF token of a still-valid session record, or None."""
        with self._lock:
            rec = self._sessions.get(key)
            if rec is None or not self._valid(rec, self._clock()):
                return None
            return rec.csrf_token

    # ---- anonymous CSRF contexts

    def new_context(self, replace_context_id=None):
        """Create an anonymous context, deleting the presented one. Returns (context id, token)."""
        ctx_id = self._new_token()
        token = self._new_token()
        with self._lock:
            now = self._clock()
            self._maybe_purge(now)
            self._drop_context(replace_context_id)
            self._contexts[digest(ctx_id)] = _AnonContext(csrf_token=token, created_at=now)
        return ctx_id, token

    def delete_context(self, context_id):
        with self._lock:
            self._drop_context(context_id)

    def _drop_context(self, context_id):
        if isinstance(context_id, str) and 0 < len(context_id) <= _CONTEXT_ID_MAX:
            self._contexts.pop(digest(context_id), None)

    def context_csrf(self, context_id):
        """The token of a valid (unexpired) anonymous context, or None."""
        if not (isinstance(context_id, str) and 0 < len(context_id) <= _CONTEXT_ID_MAX):
            return None
        with self._lock:
            key = digest(context_id)
            ctx = self._contexts.get(key)
            if ctx is None:
                return None
            if not self._ctx_valid(ctx, self._clock()):
                del self._contexts[key]
                return None
            return ctx.csrf_token

    # ---- introspection for checks (counts only, never secrets)

    def counts(self):
        with self._lock:
            return len(self._sessions), len(self._contexts)
