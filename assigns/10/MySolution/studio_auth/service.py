"""AuthService: registration, sign-in, sessions, CSRF, password change.

No Flask and no sqlite here. Routes handle cookies, headers, body size, media
type, JSON parsing, and where the Origin check runs; this module does the rest
of API.md §2.1.2, §2.1.3, §5–§9. Accounts are reached only through the
AccountRepository protocol (create_account, find_by_username_key, get_account,
update_verifier); any exception it raises is a storage failure and propagates.

Never logged or put into an exception: passwords, verifiers, raw session IDs,
CSRF tokens, CSRF context IDs.
"""

import logging
import secrets
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime

from studio_db.errors import AuthenticationRequired, CsrfFailed, InvalidCredentials, InvalidRequest

from . import passwords
from .sessions import Session, SessionStore, is_token, tokens_equal
from .throttle import Throttle

log = logging.getLogger("studio_auth")

REGISTER_ACCEPTED = {
    "status": "accepted",
    "message": "If this username is available, the account was created. Sign in to continue.",
}

# Throttle thresholds (§9).
LOGIN_ACCT_T, LOGIN_IP_T = 5, 20
REG_ACCT_T, REG_IP_T = 5, 10
PW_ACCT_T, PW_IP_T = 5, 20

# Throttle keys are built from the trimmed, lowercased username as sent, whether or
# not it is a valid username. Valid usernames are at most 32 characters; anything
# longer is truncated to this many characters so a key's size stays bounded (two
# over-long, invalid names that share a prefix share a key, which is harmless).
_THROTTLE_NAME_MAX = 64


def utc_now_iso():
    now = datetime.now(UTC)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


def _default_token():
    return secrets.token_urlsafe(32)


@dataclass(frozen=True)
class AuthConfig:
    session_idle_seconds: int = 1800
    session_absolute_seconds: int = 43200
    csrf_anonymous_seconds: int = 900
    argon2_time_cost: int = 2
    argon2_memory_kib: int = 19456
    argon2_parallelism: int = 1


@dataclass(frozen=True)
class LoginResult:
    user: dict                          # {"id", "username"}
    session_id: str = field(repr=False)  # raw, for the Set-Cookie only
    csrf_token: str = field(repr=False)

    def body(self):
        return {"user": dict(self.user), "csrf_token": self.csrf_token}


@dataclass(frozen=True)
class CsrfBootstrap:
    csrf_token: str = field(repr=False)
    scope: str                                        # "anonymous" | "session"
    expires_in: int | None                            # 900 for anonymous, else None
    new_anon_context_id: str | None = field(repr=False)  # set the lambda_csrf cookie to this
    clear_session_cookie: bool                         # a session cookie was presented but invalid

    def body(self):
        out = {"csrf_token": self.csrf_token, "scope": self.scope}
        if self.expires_in is not None:
            out["expires_in"] = self.expires_in
        return out


@dataclass(frozen=True)
class _LocalAccount:
    """Fallback account record with the agreed attribute names (used only if
    studio_db.models.Account is not available)."""

    id: str
    username: str
    username_key: str
    verifier: str = field(repr=False)
    created_at: str


def _account_class():
    try:
        from studio_db.models import Account
    except ImportError:
        return _LocalAccount
    return Account


# ---- body shape (§8): unknown fields first, then each field in order:
# required, then type, then (password fields) too_long after NFC.

def _reject_unknown(body, allowed):
    if not isinstance(body, dict):
        raise InvalidRequest("request body must be a JSON object", location="body",
                             problem="malformed")
    for key in body:
        if key not in allowed:
            raise InvalidRequest(f"unknown field {key}", location="body", field=key,
                                 problem="unknown_field")


def _string_field(body, name):
    if name not in body:
        raise InvalidRequest(f"{name} is required", location="body", field=name, problem="required")
    value = body[name]
    if not isinstance(value, str):
        raise InvalidRequest(f"{name} must be a string", location="body", field=name, problem="type")
    return value


def _password_field(body, name):
    nfc = passwords.normalize(_string_field(body, name))
    passwords.check_too_long(name, nfc)
    return nfc


def _user_json(account):
    return {"id": account.id, "username": account.username}


class AuthService:
    def __init__(self, accounts, config=AuthConfig(), *, clock=time.monotonic,
                 wall_clock=utc_now_iso, token_factory=None):
        self._accounts = accounts
        self._config = config
        self._wall_clock = wall_clock
        self._hasher = passwords.Hasher(
            config.argon2_time_cost, config.argon2_memory_kib, config.argon2_parallelism,
        )
        self._sessions = SessionStore(
            idle_seconds=config.session_idle_seconds,
            absolute_seconds=config.session_absolute_seconds,
            anon_seconds=config.csrf_anonymous_seconds,
            clock=clock,
            token_factory=token_factory or _default_token,
        )
        self._throttle = Throttle(clock)
        self._account_cls = _account_class()

    # ------------------------------------------------------------------ sessions

    def authenticate(self, session_id):
        """Valid session -> refresh last_activity and return it; else AuthenticationRequired."""
        session = self._sessions.get(session_id, refresh=True)
        if session is None:
            raise AuthenticationRequired()
        return session

    def peek_session(self, session_id):
        """Valid session -> Session (last_activity not refreshed); else None. Never raises."""
        return self._sessions.get(session_id, refresh=False)

    # ------------------------------------------------------------------ CSRF

    def check_csrf(self, header_value, *, session, anon_context_id, allow_anonymous):
        """Raise CsrfFailed unless the header holds an acceptable token (§7.3).

        Accepted: the live token of `session` (if given); and, when allow_anonymous,
        the token of the unexpired anonymous context `anon_context_id`.
        """
        if not is_token(header_value):
            raise CsrfFailed()
        ok = False
        if session is not None:
            current = self._sessions.current_csrf(session.key)
            if current is not None and tokens_equal(header_value, current):
                ok = True
        if not ok and allow_anonymous and anon_context_id is not None:
            token = self._sessions.context_csrf(anon_context_id)
            if token is not None and tokens_equal(header_value, token):
                ok = True
        if not ok:
            raise CsrfFailed()

    def csrf_bootstrap(self, session_id, anon_context_id):
        """GET /api/v1/auth/csrf (§8.1).

        Valid session: its current token, scope "session", no rotation, no cookie
        changes, and last_activity is not refreshed (this is a public route).
        Otherwise: the presented anonymous context (if any) is deleted and a new one
        is created; clear_session_cookie is True when a session cookie was presented.
        """
        session = self.peek_session(session_id)
        if session is not None:
            return CsrfBootstrap(
                csrf_token=session.csrf_token, scope="session", expires_in=None,
                new_anon_context_id=None, clear_session_cookie=False,
            )
        ctx_id, token = self._sessions.new_context(anon_context_id)
        return CsrfBootstrap(
            csrf_token=token, scope="anonymous",
            expires_in=int(self._config.csrf_anonymous_seconds),
            new_anon_context_id=ctx_id, clear_session_cookie=session_id is not None,
        )

    # ------------------------------------------------------------------ flows

    def register(self, body, client_ip):
        """POST /api/v1/auth/register after CSRF and JSON parsing (§2.1.2 steps 7-9).

        Returns None for every valid input, whether or not the username was taken;
        the route answers 202 with REGISTER_ACCEPTED.
        """
        # 7. body shape
        _reject_unknown(body, ("username", "password"))
        raw_username = _string_field(body, "username")
        password = _password_field(body, "password")

        # 8. throttle: every attempt that reaches this step counts (outcomes are hidden).
        # The account key uses the trimmed, lowercased requested username even when it
        # is not a valid username (bounded length), so invalid names are throttled too.
        name_key = raw_username.strip().lower()[:_THROTTLE_NAME_MAX]
        self._throttle.check_and_count((
            (("reg-acct", name_key, client_ip), REG_ACCT_T),
            (("reg-ip", client_ip), REG_IP_T),
        ))

        # 9. username format, then password policy
        parsed = passwords.parse_username(raw_username)
        if parsed is None:
            raise InvalidRequest(passwords.USERNAME_MESSAGE, location="body", field="username",
                                 problem="invalid_format")
        username, username_key = parsed
        passwords.check_policy("password", password, username)

        # Hash in every case so a taken username costs the same as a free one.
        verifier = self._hasher.hash(password)
        account = self._account_cls(
            id="usr_" + secrets.token_hex(8),
            username=username,
            username_key=username_key,
            verifier=verifier,
            created_at=self._wall_clock(),
        )
        self._accounts.create_account(account)  # False (taken) gives the same result
        return None

    def login(self, body, client_ip, *, presented_session_id, anon_context_id):
        """POST /api/v1/auth/login after CSRF and JSON parsing (§2.1.2 steps 7-9)."""
        # 7. body shape: only shape is a 400 here
        _reject_unknown(body, ("username", "password"))
        raw_username = _string_field(body, "username")
        password = _password_field(body, "password")

        # 8. throttle (failures only are counted)
        name_key = raw_username.strip().lower()[:_THROTTLE_NAME_MAX]
        acct_key = ("login-acct", name_key, client_ip)
        keys = ((acct_key, LOGIN_ACCT_T), (("login-ip", client_ip), LOGIN_IP_T))
        self._throttle.check(keys)

        # 9. verification; every failure is the same 401 after one Argon2id verify
        parsed = passwords.parse_username(raw_username)
        account = None
        if parsed is not None:
            account = self._accounts.find_by_username_key(parsed[1])
        if account is None:
            self._hasher.dummy_verify(password)
            ok = False
        else:
            ok = self._hasher.verify(account.verifier, password, user_id=account.id)
        if not ok:
            self._throttle.record_failure(keys)
            raise InvalidCredentials()

        upgraded = self._hasher.rehash(account.verifier, password)
        if upgraded is not None:
            self._accounts.update_verifier(account.id, upgraded)
            log.info("password verifier for account %s re-hashed with stronger parameters",
                     account.id)

        raw, csrf = self._sessions.create(account.id, revoke_session_id=presented_session_id)
        if anon_context_id is not None:
            self._sessions.delete_context(anon_context_id)
        self._throttle.clear(acct_key)
        return LoginResult(user=_user_json(account), session_id=raw, csrf_token=csrf)

    def logout(self, session):
        self._sessions.revoke(session.key)

    def me(self, session):
        account = self._accounts.get_account(session.user_id)
        if account is None:
            self._sessions.revoke(session.key)
            raise AuthenticationRequired()
        return _user_json(account)

    def change_password(self, session, body, client_ip):
        """PUT /api/v1/auth/password after session, Origin, CSRF, JSON (§2.1.3 steps 8-12)."""
        # 8. body shape
        _reject_unknown(body, ("current_password", "new_password"))
        current = _password_field(body, "current_password")
        new = _password_field(body, "new_password")

        # 9. throttle (wrong current_password is the counted failure)
        acct_key = ("pw-acct", session.user_id, client_ip)
        keys = ((acct_key, PW_ACCT_T), (("pw-ip", client_ip), PW_IP_T))
        self._throttle.check(keys)

        account = self._accounts.get_account(session.user_id)
        if account is None:
            self._sessions.revoke(session.key)
            raise AuthenticationRequired()

        # 10. new password policy, with this account's username as a context word
        passwords.check_policy("new_password", new, account.username)

        # 11. current password
        if not self._hasher.verify(account.verifier, current, user_id=account.id):
            self._throttle.record_failure(keys)
            raise InvalidRequest("current password is incorrect", location="body",
                                 field="current_password", problem="incorrect")

        # 12. commit the verifier, then rotate this session and revoke the others
        self._accounts.update_verifier(account.id, self._hasher.hash(new))
        raw, csrf = self._sessions.rotate_and_revoke_others(session)
        self._throttle.clear(acct_key)
        log.info("password changed for account %s; other sessions revoked", account.id)
        return LoginResult(user=_user_json(account), session_id=raw, csrf_token=csrf)
