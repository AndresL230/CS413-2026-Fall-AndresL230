"""Origin check (API.md §7.4). Pure function, no Flask."""

from studio_db.errors import OriginRejected


def check_origin(origin_header, allowed, *, required):
    """Raise OriginRejected unless `origin_header` exactly equals an allowed origin.

    required=True (unsafe /api/v1 requests): a missing header is rejected.
    required=False (GET /api/v1/auth/csrf, POST /rpc): a missing header is accepted,
    but a present one must still be allowed. "null" is never allowed.
    """
    if origin_header is None:
        if required:
            raise OriginRejected()
        return
    if origin_header == "null" or origin_header not in allowed:
        raise OriginRejected()
