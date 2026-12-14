"""API errors. Each one maps to an HTTP status and the error envelope (API.md §16)."""

import math


class ApiError(Exception):
    status = 500
    code = "internal_error"

    def __init__(self, message, *, details=None, current_revision=None):
        super().__init__(message)
        self.message = message
        self.details = details
        self.current_revision = current_revision

    def to_body(self):
        err = {"code": self.code, "message": self.message}
        if self.current_revision is not None:
            err["current_revision"] = self.current_revision
        if self.details is not None:
            err["details"] = self.details
        return {"error": err}


class InvalidRequest(ApiError):
    status = 400
    code = "invalid_request"

    def __init__(self, message, *, location, problem, field=None, **extra):
        details = {"location": location}
        if field is not None:
            details["field"] = field
        details["problem"] = problem
        details.update(extra)
        super().__init__(message, details=details)


class RecordNotFound(ApiError):
    status = 404
    code = "record_not_found"


class MethodNotAllowed(ApiError):
    status = 405
    code = "method_not_allowed"


class RevisionConflict(ApiError):
    status = 409
    code = "revision_conflict"

    def __init__(self, sent, current):
        super().__init__(
            f"If-Match revision {sent} does not match current revision {current}",
            current_revision=current,
        )


class DuplicateName(ApiError):
    status = 409
    code = "duplicate_name"


class CapacityLimit(ApiError):
    status = 409
    code = "capacity_limit"

    def __init__(self, message, *, resource, maximum):
        super().__init__(message, details={"resource": resource, "max": maximum})


class PayloadTooLarge(ApiError):
    status = 413
    code = "payload_too_large"

    def __init__(self, maximum):
        super().__init__(
            f"request body must be at most {maximum} bytes",
            details={"max": maximum},
        )


class UnsupportedMediaType(ApiError):
    status = 415
    code = "unsupported_media_type"


class PreconditionRequired(ApiError):
    status = 428
    code = "precondition_required"


class AuthenticationRequired(ApiError):
    status = 401
    code = "authentication_required"

    def __init__(self):
        super().__init__("Sign in to continue.")


class InvalidCredentials(ApiError):
    status = 401
    code = "invalid_credentials"

    def __init__(self):
        super().__init__("Username or password is incorrect.")


class OriginRejected(ApiError):
    status = 403
    code = "origin_rejected"

    def __init__(self):
        super().__init__("Request origin is not allowed.")


class CsrfFailed(ApiError):
    status = 403
    code = "csrf_failed"

    def __init__(self):
        super().__init__(
            "Security token is missing or out of date. Reload the page and try again."
        )


class RateLimited(ApiError):
    status = 429
    code = "rate_limited"

    def __init__(self, retry_after):
        self.retry_after = max(1, math.ceil(retry_after))
        super().__init__(
            "Too many attempts. Try again later.",
            details={"retry_after": self.retry_after},
        )


class InternalError(ApiError):
    status = 500
    code = "internal_error"

    def __init__(self):
        super().__init__("Internal server error")
