"""Request validation and normalization."""

from __future__ import annotations

from typing import Any

from .errors import ApiError

MAX_SOURCE_CHARS = 100_000
MAX_DESCRIPTION_CHARS = 2_000
MAX_PAGE_SIZE = 100
DEFAULT_PAGE_SIZE = 50
MAX_CASES_PER_COLLECTION = 500
MAX_TOTAL_RECORDS = 10_000  # Programs + collections + cases.
MAX_REQUEST_BYTES = 1_000_000


def invalid(message: str) -> ApiError:
    return ApiError(400, "invalid_request", message)


def require_object(value: Any, label: str = "Request body") -> dict[str, Any]:
    if not isinstance(value, dict):
        raise invalid(f"{label} must be a JSON object.")
    return value


def exact_fields(data: dict[str, Any], required: set[str], optional: set[str] | frozenset[str] = frozenset()) -> None:
    missing = required - data.keys()
    unknown = data.keys() - required - optional
    if missing:
        raise invalid(f"Missing required field(s): {', '.join(sorted(missing))}.")
    if unknown:
        raise invalid(f"Unknown field(s): {', '.join(sorted(unknown))}.")


def text_field(
    data: dict[str, Any],
    field: str,
    *,
    required: bool = True,
    maximum: int | None = None,
    trim: bool = False,
    nonblank: bool = False,
) -> str:
    if field not in data and not required:
        return ""
    value = data.get(field)
    if not isinstance(value, str):
        raise invalid(f"'{field}' must be a string.")
    if trim:
        value = value.strip()
    if required and not value:
        raise invalid(f"'{field}' must be nonempty.")
    if nonblank and not value.strip():
        raise invalid(f"'{field}' must not be blank.")
    if maximum is not None and len(value) > maximum:
        raise ApiError(413, "invalid_request", f"'{field}' exceeds the {maximum}-character limit.")
    return value


def validate_description(data: dict[str, Any]) -> str:
    return text_field(data, "description", required=False, maximum=MAX_DESCRIPTION_CHARS)


def validate_program(data: Any) -> dict[str, str]:
    obj = require_object(data)
    exact_fields(obj, {"name", "source"}, {"description"})
    return {
        "name": text_field(obj, "name", maximum=200, trim=True, nonblank=True),
        "source": text_field(obj, "source", maximum=MAX_SOURCE_CHARS),
        "description": validate_description(obj),
    }


def validate_collection(data: Any) -> dict[str, str]:
    obj = require_object(data)
    exact_fields(obj, {"name"}, {"description"})
    return {
        "name": text_field(obj, "name", maximum=200, trim=True, nonblank=True),
        "description": validate_description(obj),
    }


def validate_case(data: Any) -> dict[str, Any]:
    obj = require_object(data)
    exact_fields(obj, {"name", "source", "expected"}, {"description"})
    expected = require_object(obj["expected"], "'expected'")
    kind = expected.get("kind")
    if kind == "value":
        exact_fields(expected, {"kind", "value"})
        outcome: dict[str, str] = {
            "kind": "value",
            "value": text_field(expected, "value", maximum=MAX_SOURCE_CHARS),
        }
    elif kind == "error":
        exact_fields(expected, {"kind", "category"})
        category = expected.get("category")
        if not isinstance(category, str) or category not in {"syntax", "type"}:
            raise invalid("'expected.category' must be 'syntax' or 'type'.")
        outcome = {"kind": "error", "category": category}
    else:
        raise invalid("'expected.kind' must be 'value' or 'error'.")
    return {
        "name": text_field(obj, "name", maximum=200, trim=True, nonblank=True),
        "source": text_field(obj, "source", maximum=MAX_SOURCE_CHARS),
        "expected": outcome,
        "description": validate_description(obj),
    }


def validate_page_size(raw: str | None) -> int:
    if raw is None:
        return DEFAULT_PAGE_SIZE
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise invalid("'limit' must be an integer.") from None
    if value < 1 or value > MAX_PAGE_SIZE:
        raise invalid(f"'limit' must be between 1 and {MAX_PAGE_SIZE}.")
    return value


def validate_identifier(value: str) -> str:
    if not value or len(value) > 128:
        raise ApiError(404, "record_not_found", "The requested record was not found.")
    return value
