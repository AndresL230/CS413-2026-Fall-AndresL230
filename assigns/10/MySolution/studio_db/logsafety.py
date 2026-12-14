"""Log hygiene: a last-line filter that strips credentials from log records.

The application never logs passwords, password verifiers, session IDs, or
CSRF tokens on purpose: routes log only method, path, and exception type, and
the Werkzeug access log contains only the request line. This filter is a
backstop in case a future log line includes a header dump, a cookie, a JSON
body, or an Argon2 verifier. It is installed on every root handler.
"""

import logging
import re

_REDACTED = "[redacted]"

_PATTERNS = [
    # Cookie pairs for the session and CSRF-context cookies (any mode).
    (re.compile(r"((?:__Host-)?(?:session|csrf)|lambda_session|lambda_csrf)=[^;\s,\"']+"),
     r"\1=" + _REDACTED),
    # Raw header lines: Cookie, Set-Cookie, X-CSRF-Token, Authorization.
    (re.compile(r"(?im)\b(cookie|set-cookie|x-csrf-token|authorization)(\s*[:=]\s*)[^\r\n]+"),
     r"\1\2" + _REDACTED),
    # JSON members that carry secrets.
    (re.compile(r'("(?:password|current_password|new_password|csrf_token|verifier|'
                r'session_id)"\s*:\s*)"(?:[^"\\]|\\.)*"'),
     r'\1"' + _REDACTED + '"'),
    # Argon2 PHC strings.
    (re.compile(r"\$argon2(?:id|i|d)\$[^\s\"']+"), "$argon2" + _REDACTED),
]


def redact(text):
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


class RedactingFilter(logging.Filter):
    def filter(self, record):
        try:
            message = record.getMessage()
        except Exception:  # a malformed log call must not break logging
            message = str(record.msg)
        cleaned = redact(message)
        if cleaned != message or record.args:
            record.msg = cleaned
            record.args = None
        if record.exc_info:
            # Keep the traceback frames but drop the exception message text,
            # which may echo request input.
            exc_type = record.exc_info[0]
            record.msg = f"{record.msg} [{exc_type.__name__ if exc_type else 'error'}]"
            record.exc_info = None
            record.exc_text = None
        return True


def install(logger=None):
    """Attach the filter to every handler of `logger` (default: root)."""
    target = logger or logging.getLogger()
    flt = RedactingFilter()
    for handler in target.handlers:
        if not any(isinstance(f, RedactingFilter) for f in handler.filters):
            handler.addFilter(flt)
    return flt
