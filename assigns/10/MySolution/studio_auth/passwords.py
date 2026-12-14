"""Password policy and Argon2id hashing (API.md §5.2–§5.4).

Pure functions plus a small wrapper around argon2-cffi's PasswordHasher. Nothing
here ever logs or puts a password or a verifier into an exception message.
"""

import logging
import re
import secrets
import unicodedata

from argon2 import PasswordHasher, Type, extract_parameters
from argon2.low_level import ARGON2_VERSION
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from studio_db.errors import InvalidRequest

from .blocklist import is_blocklisted

log = logging.getLogger("studio_auth")

PASSWORD_MIN = 15
PASSWORD_MAX = 256

USERNAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{2,31}")
USERNAME_MESSAGE = "username must be 3-32 letters, digits, _ or -, starting with a letter or digit"
BLOCKLISTED_MESSAGE = (
    "too common or too easy to guess from your username or this app; "
    "use a longer passphrase that does not contain your username"
)

# Lone surrogates (U+D800..U+DFFF) and NUL are rejected (§5.2).
_BAD_CHARS_RE = re.compile("[\x00\ud800-\udfff]")


def normalize(password):
    """NFC-normalize a password. Never trims."""
    return unicodedata.normalize("NFC", password)


def check_too_long(field, nfc_password):
    """Body-shape step: more than 256 code points after NFC (checked before hashing)."""
    n = len(nfc_password)
    if n > PASSWORD_MAX:
        raise InvalidRequest(
            f"{field} must be at most {PASSWORD_MAX} characters",
            location="body", field=field, problem="too_long", max=PASSWORD_MAX, actual=n,
        )


def check_policy(field, nfc_password, username):
    """Policy step (§5.2 table order): too_short, invalid_characters, blocklisted.

    `nfc_password` is already NFC-normalized and already passed check_too_long.
    """
    n = len(nfc_password)
    if n < PASSWORD_MIN:
        raise InvalidRequest(
            f"{field} must be at least {PASSWORD_MIN} characters",
            location="body", field=field, problem="too_short", min=PASSWORD_MIN, actual=n,
        )
    if _BAD_CHARS_RE.search(nfc_password):
        raise InvalidRequest(
            f"{field} must not contain NUL characters or unpaired surrogates",
            location="body", field=field, problem="invalid_characters",
        )
    if is_blocklisted(nfc_password, username):
        raise InvalidRequest(
            BLOCKLISTED_MESSAGE, location="body", field=field, problem="blocklisted",
        )


def parse_username(raw):
    """Trim and check the §5.1 format. Returns (display, key) or None if invalid."""
    trimmed = raw.strip()
    if USERNAME_RE.fullmatch(trimmed) is None:
        return None
    return trimmed, trimmed.lower()


def _to_bytes(password):
    # A password that reaches hashing has passed the policy, so strict UTF-8 would
    # do. "surrogatepass" only matters for verification of login/current passwords,
    # which are not policy-checked: a lone surrogate then still runs a full Argon2id
    # verification (same timing) and simply cannot match any stored verifier.
    # For every valid string the bytes are identical to strict UTF-8.
    return password.encode("utf-8", "surrogatepass")


class Hasher:
    """Argon2id hashing with fail-closed verification."""

    def __init__(self, time_cost, memory_kib, parallelism):
        self._ph = PasswordHasher(
            time_cost=time_cost, memory_cost=memory_kib, parallelism=parallelism, type=Type.ID,
        )
        # Precomputed verifier for unknown or malformed usernames, made with the same
        # parameters so a dummy verify costs the same as a real one.
        self._dummy = self._ph.hash(secrets.token_urlsafe(32))

    def hash(self, nfc_password):
        return self._ph.hash(_to_bytes(nfc_password))

    def verify(self, verifier, nfc_password, *, user_id=None):
        """True only if the password matches. Every error fails closed (False)."""
        try:
            return self._ph.verify(verifier, _to_bytes(nfc_password)) is True
        except VerifyMismatchError:
            return False
        except (VerificationError, InvalidHashError):
            log.warning("stored password verifier for account %s is malformed or unsupported; "
                        "verification refused", user_id)
            return False
        except Exception:  # noqa: BLE001 - fail closed on anything unexpected
            log.warning("password verification for account %s failed unexpectedly; "
                        "verification refused", user_id)
            return False

    def dummy_verify(self, nfc_password):
        """Run one verification that always fails, for timing parity."""
        try:
            self._ph.verify(self._dummy, _to_bytes(nfc_password))
        except Exception:  # noqa: BLE001
            pass
        return False

    def rehash(self, verifier, nfc_password):
        """A new verifier if the stored one is weaker than the configuration, else None.

        Re-hashing only ever goes up. A verifier is re-hashed when it is below the
        configured parameters in some respect (not Argon2id, an older Argon2 version,
        a lower time cost, less memory, a shorter salt or hash). The new verifier
        uses, for each cost, the larger of the stored and configured values, so a
        stored verifier that is stronger in one dimension never loses that strength.
        A verifier that is equal or stronger in every respect is left alone, even if
        its parameters differ from the configuration. Parallelism is not a strength
        measure here: a different p alone never triggers a re-hash.
        """
        try:
            p = extract_parameters(verifier)
        except Exception:  # noqa: BLE001 - verified but unparseable: keep it, never guess
            return None
        cur = self._ph
        weaker = (
            p.type is not Type.ID
            or p.version < ARGON2_VERSION
            or p.time_cost < cur.time_cost
            or p.memory_cost < cur.memory_cost
            or p.salt_len < cur.salt_len
            or p.hash_len < cur.hash_len
        )
        if not weaker:
            return None
        stronger = PasswordHasher(
            time_cost=max(p.time_cost, cur.time_cost),
            memory_cost=max(p.memory_cost, cur.memory_cost),
            parallelism=cur.parallelism,
            hash_len=max(p.hash_len, cur.hash_len),
            salt_len=max(p.salt_len, cur.salt_len),
            type=Type.ID,
        )
        return stronger.hash(_to_bytes(nfc_password))
