"""Request validation: pure functions, no store access, no Flask.

Each validator returns clean values or raises InvalidRequest for the first
problem found (API.md §8.1). Body fields are checked in this order: unknown
fields, name, source, expected, description.
"""

import re

from .errors import InvalidRequest
from .models import Expected

_IF_MATCH_RE = re.compile(r'"([1-9][0-9]*)"')
_INT_RE = re.compile(r"-?[0-9]+")


def _body_error(field, problem, message, **extra):
    return InvalidRequest(message, location="body", field=field, problem=problem, **extra)


def _reject_unknown(obj, allowed, prefix=""):
    for key in obj:
        if key not in allowed:
            name = f"{prefix}{key}"
            raise _body_error(name, "unknown_field", f"unknown field {name}")


def _string(obj, key, *, required, field=None):
    field = field or key
    if key not in obj:
        if required:
            raise _body_error(field, "required", f"{field} is required")
        return None
    value = obj[key]
    if not isinstance(value, str):
        raise _body_error(field, "type", f"{field} must be a string")
    return value


def _check_length(field, value, maximum):
    if len(value) > maximum:
        raise _body_error(
            field, "too_long", f"{field} must be at most {maximum} characters",
            max=maximum, actual=len(value),
        )


def _name(obj, limits):
    raw = _string(obj, "name", required=True)
    name = raw.strip()
    if not name:
        raise _body_error("name", "blank", "name must not be blank")
    _check_length("name", name, limits["NAME_MAX"])
    return name


def _source(obj, limits):
    source = _string(obj, "source", required=True)
    _check_length("source", source, limits["SOURCE_MAX"])
    if not source.strip():
        raise _body_error("source", "blank", "source must not be blank")
    return source


def _description(obj, limits):
    description = _string(obj, "description", required=False)
    if description is None:
        return ""
    _check_length("description", description, limits["DESCRIPTION_MAX"])
    return description


def _expected(obj, limits):
    if "expected" not in obj:
        raise _body_error("expected", "required", "expected is required")
    exp = obj["expected"]
    if not isinstance(exp, dict):
        raise _body_error("expected", "type", "expected must be an object")
    kind = _string(exp, "kind", required=True, field="expected.kind")
    if kind == "value":
        _reject_unknown(exp, ("kind", "value"), "expected.")
        value = _string(exp, "value", required=True, field="expected.value")
        _check_length("expected.value", value, limits["EXPECTED_VALUE_MAX"])
        return Expected(kind="value", value=value)
    if kind == "error":
        _reject_unknown(exp, ("kind", "category"), "expected.")
        category = _string(exp, "category", required=True, field="expected.category")
        if category not in ("syntax", "type"):
            raise _body_error(
                "expected.category", "invalid_value",
                'expected.category must be "syntax" or "type"',
            )
        return Expected(kind="error", category=category)
    raise _body_error("expected.kind", "invalid_value", 'expected.kind must be "value" or "error"')


def program_input(body, limits):
    _reject_unknown(body, ("name", "source", "description"))
    return {
        "name": _name(body, limits),
        "source": _source(body, limits),
        "description": _description(body, limits),
    }


def collection_input(body, limits):
    _reject_unknown(body, ("name", "description"))
    return {
        "name": _name(body, limits),
        "description": _description(body, limits),
    }


def case_input(body, limits):
    _reject_unknown(body, ("name", "source", "expected", "description"))
    return {
        "name": _name(body, limits),
        "source": _source(body, limits),
        "expected": _expected(body, limits),
        "description": _description(body, limits),
    }


def if_match(header):
    """Return the revision in a present If-Match header, or raise InvalidRequest.

    Missing headers are handled by the service (428), not here.
    """
    m = _IF_MATCH_RE.fullmatch(header.strip())
    if m is None:
        raise InvalidRequest(
            'If-Match must be one strong entity tag such as "3"',
            location="header", field="If-Match", problem="malformed",
        )
    return int(m.group(1))


def list_query(args, limits):
    """Validate list query parameters.

    `args` maps each parameter name to the list of values it was given.
    Returns (limit, cursor or None).
    """
    for key, values in args.items():
        if key not in ("limit", "cursor"):
            raise InvalidRequest(
                f"unknown query parameter {key}",
                location="query", field=key, problem="unknown_field",
            )
        if len(values) > 1:
            raise InvalidRequest(
                f"query parameter {key} given more than once",
                location="query", field=key, problem="duplicate_parameter",
            )

    page_max = limits["PAGE_MAX"]
    limit = limits["PAGE_DEFAULT"]
    if "limit" in args:
        raw = args["limit"][0]
        if not _INT_RE.fullmatch(raw):
            raise InvalidRequest(
                f"limit must be an integer from 1 to {page_max}",
                location="query", field="limit", problem="type",
            )
        if len(raw) > 12:  # absurdly long; do not echo it back as a number
            raise InvalidRequest(
                f"limit must be an integer from 1 to {page_max}",
                location="query", field="limit", problem="out_of_range", max=page_max,
            )
        limit = int(raw)
        if not 1 <= limit <= page_max:
            raise InvalidRequest(
                f"limit must be an integer from 1 to {page_max}",
                location="query", field="limit", problem="out_of_range",
                max=page_max, actual=limit,
            )

    cursor = None
    if "cursor" in args:
        cursor = args["cursor"][0]
        if not cursor:
            raise InvalidRequest(
                "cursor is not valid; request the first page again",
                location="query", field="cursor", problem="malformed",
            )
    return limit, cursor
