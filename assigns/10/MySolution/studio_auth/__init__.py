"""Authentication layer for LAMBDA-studio (API.md §5-§9).

Pure Python: no Flask, no sqlite. Routes own cookies, headers, and JSON parsing.
"""

from .origin import check_origin
from .service import REGISTER_ACCEPTED, AuthConfig, AuthService, CsrfBootstrap, LoginResult
from .sessions import Session

__all__ = [
    "AuthConfig",
    "AuthService",
    "CsrfBootstrap",
    "LoginResult",
    "REGISTER_ACCEPTED",
    "Session",
    "check_origin",
]
