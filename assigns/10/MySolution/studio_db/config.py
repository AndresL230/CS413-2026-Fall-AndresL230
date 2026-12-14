"""Service constants and environment settings (API.md §3, §17).

Every documented limit lives in DEFAULTS. Deployment settings come from
environment variables through Settings.from_env(). Nothing here is secret:
session IDs and CSRF tokens are random values kept in server memory.
"""

import ipaddress
import os
import re
from dataclasses import dataclass
from pathlib import Path

API_VERSION = "1.1"
API_PREFIX = "/api/v1"

HOST = "127.0.0.1"
PORT = 8000

MYSOLUTION_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = MYSOLUTION_DIR / "data" / "studio.sqlite3"

# Auth bodies (register, login, password change) are capped well below the
# library limit: 256 code points of password need at most ~1.5 KiB of JSON.
AUTH_MAX_BODY_BYTES = 8192

DEFAULTS = {
    # HTTP
    "MAX_BODY_BYTES": 1024 * 1024,
    # field lengths (Unicode code points)
    "NAME_MAX": 100,
    "SOURCE_MAX": 32768,
    "DESCRIPTION_MAX": 2000,
    "EXPECTED_VALUE_MAX": 32768,
    # paging
    "PAGE_DEFAULT": 50,
    "PAGE_MAX": 100,
    # capacity
    "MAX_PROGRAMS": 500,
    "MAX_COLLECTIONS": 100,
    "MAX_CASES_PER_COLLECTION": 100,
    "MAX_CASES_TOTAL": 2000,
    # list snapshots
    "SNAPSHOT_TTL_SECONDS": 600,
    "SNAPSHOT_MAX": 64,
}


# An HTTP header field name as STUDIO_CLIENT_IP_HEADER accepts it: letters,
# digits and dashes only (no colon, space or underscore), e.g. CF-Connecting-IP.
_HEADER_NAME = re.compile(r"[A-Za-z0-9-]+")


class ConfigError(ValueError):
    """Invalid deployment settings; the server refuses to start."""


def is_loopback_host(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _env_int(env, name, default, minimum=1):
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be an integer") from None
    if value < minimum:
        raise ConfigError(f"{name} must be at least {minimum}")
    return value


def _env_bool(env, name, default=False):
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    value = raw.strip().lower()
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        return False
    raise ConfigError(f"{name} must be 0 or 1")


def _parse_origins(raw):
    origins = []
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        if "*" in item or item.endswith("/") or "://" not in item:
            raise ConfigError(
                "STUDIO_ALLOWED_ORIGINS entries must be exact origins such as "
                "http://127.0.0.1:8000 (no wildcard, no trailing slash)"
            )
        origins.append(item)
    if not origins:
        raise ConfigError("STUDIO_ALLOWED_ORIGINS must list at least one origin")
    return frozenset(origins)


@dataclass(frozen=True)
class Settings:
    host: str = HOST
    port: int = PORT
    db_path: Path = DEFAULT_DB_PATH
    allowed_origins: frozenset = frozenset()
    secure_cookies: bool = False
    session_idle_seconds: int = 1800
    session_absolute_seconds: int = 43200
    argon2_time_cost: int = 2
    argon2_memory_kib: int = 19456
    argon2_parallelism: int = 1
    # Header that carries the visitor's address when a local tunnel (cloudflared)
    # forwards to this app; "" = off. Trusted only from loopback peers (API.md §9).
    client_ip_header: str = ""

    @property
    def session_cookie(self):
        return "__Host-session" if self.secure_cookies else "lambda_session"

    @property
    def csrf_cookie(self):
        return "__Host-csrf" if self.secure_cookies else "lambda_csrf"

    @classmethod
    def from_env(cls, env=None, **overrides):
        env = os.environ if env is None else env
        host = env.get("STUDIO_HOST", "").strip() or HOST
        port = _env_int(env, "STUDIO_PORT", PORT)
        raw_db = env.get("STUDIO_DB_PATH", "").strip()
        db_path = Path(raw_db).expanduser().resolve() if raw_db else DEFAULT_DB_PATH
        raw_origins = env.get("STUDIO_ALLOWED_ORIGINS", "").strip()
        if raw_origins:
            origins = _parse_origins(raw_origins)
        else:
            origins = frozenset({f"http://127.0.0.1:{port}", f"http://localhost:{port}"})
        values = dict(
            host=host,
            port=port,
            db_path=db_path,
            allowed_origins=origins,
            secure_cookies=_env_bool(env, "STUDIO_SECURE_COOKIES"),
            session_idle_seconds=_env_int(env, "STUDIO_SESSION_IDLE_SECONDS", 1800),
            session_absolute_seconds=_env_int(env, "STUDIO_SESSION_ABSOLUTE_SECONDS", 43200),
            argon2_time_cost=_env_int(env, "STUDIO_ARGON2_TIME_COST", 2, minimum=2),
            argon2_memory_kib=_env_int(env, "STUDIO_ARGON2_MEMORY_KIB", 19456, minimum=19456),
            argon2_parallelism=_env_int(env, "STUDIO_ARGON2_PARALLELISM", 1),
            client_ip_header=env.get("STUDIO_CLIENT_IP_HEADER", "").strip(),
        )
        values.update(overrides)
        settings = cls(**values)
        settings.validate()
        return settings

    def validate(self):
        if self.client_ip_header and not _HEADER_NAME.fullmatch(self.client_ip_header):
            raise ConfigError(
                "STUDIO_CLIENT_IP_HEADER must be a header name made of letters, digits "
                "and dashes only, such as CF-Connecting-IP (or empty to turn it off)"
            )
        if not self.secure_cookies and not is_loopback_host(self.host):
            raise ConfigError(
                "refusing to start: STUDIO_HOST is not a loopback address and "
                "STUDIO_SECURE_COOKIES is off. Serve over HTTPS and set "
                "STUDIO_SECURE_COOKIES=1 for any non-loopback deployment."
            )
