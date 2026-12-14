"""Service constants. Every documented limit lives here (API.md §9)."""

API_VERSION = "1.0"
API_PREFIX = "/api/v1"

HOST = "127.0.0.1"
PORT = 8001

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
