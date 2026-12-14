"""Flask transport. Routes only translate HTTP <-> service calls.

HTTP-level checks happen here before the service runs: body size (413),
media type (415), and JSON syntax (400). Everything else is in the service.
"""

import json
import logging

from flask import Flask, Response, request
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge

from . import config
from .errors import (
    ApiError,
    InternalError,
    InvalidRequest,
    MethodNotAllowed,
    PayloadTooLarge,
    RecordNotFound,
    UnsupportedMediaType,
)
from .service import DatabaseService
from .store import InMemoryStore

log = logging.getLogger(__name__)
P = config.API_PREFIX


def _json_response(payload, status=200, *, revision=None, location=None, headers=None):
    resp = Response(json.dumps(payload), status=status, mimetype="application/json")
    if revision is not None:
        resp.headers["ETag"] = f'"{revision}"'
    if location is not None:
        resp.headers["Location"] = location
    for key, value in (headers or {}).items():
        resp.headers[key] = value
    return resp


def _error_response(err, headers=None):
    extra = dict(headers or {})
    if err.current_revision is not None:
        extra["ETag"] = f'"{err.current_revision}"'
    return _json_response(err.to_body(), err.status, headers=extra)


def _reject_constant(name):
    raise ValueError(f"invalid JSON constant {name}")


def _json_body(max_bytes):
    """Read and parse a POST/PUT body as a JSON object."""
    if request.content_length is not None and request.content_length > max_bytes:
        raise PayloadTooLarge(max_bytes)
    if request.mimetype != "application/json":
        raise UnsupportedMediaType("Content-Type must be application/json")
    try:
        raw = request.get_data(cache=False)
    except RequestEntityTooLarge:
        raise PayloadTooLarge(max_bytes) from None
    if len(raw) > max_bytes:
        raise PayloadTooLarge(max_bytes)
    try:
        body = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise InvalidRequest("request body is not valid JSON",
                             location="body", problem="malformed") from None
    if not isinstance(body, dict):
        raise InvalidRequest("request body must be a JSON object",
                             location="body", problem="malformed")
    return body


def _query_args():
    return {key: request.args.getlist(key) for key in request.args.keys()}


def create_app(limits=None, store=None, service=None):
    app = Flask(__name__)
    svc = service or DatabaseService(store or InMemoryStore(), limits=limits)
    max_bytes = svc.limits["MAX_BODY_BYTES"]
    app.config["MAX_CONTENT_LENGTH"] = max_bytes
    app.extensions["studio_db.service"] = svc

    def body():
        return _json_body(max_bytes)

    def if_match():
        return request.headers.get("If-Match")

    def program_resp(program, status=200, location=None):
        return _json_response({"program": program.to_json()}, status,
                              revision=program.revision, location=location)

    def collection_resp(collection, status=200, location=None):
        return _json_response({"collection": collection.to_json()}, status,
                              revision=collection.revision, location=location)

    def page_resp(items, next_cursor):
        return _json_response({"items": [r.to_json() for r in items],
                               "next_cursor": next_cursor})

    # ------------------------------------------------------------ health

    @app.get(f"{P}/health")
    def health():
        return _json_response({"status": "ok", "version": config.API_VERSION})

    # ---------------------------------------------------------- programs

    @app.post(f"{P}/programs")
    def create_program():
        program = svc.create_program(body())
        return program_resp(program, 201, location=f"{P}/programs/{program.id}")

    @app.get(f"{P}/programs")
    def list_programs():
        return page_resp(*svc.list_programs(_query_args()))

    @app.get(f"{P}/programs/<program_id>")
    def get_program(program_id):
        return program_resp(svc.get_program(program_id))

    @app.put(f"{P}/programs/<program_id>")
    def update_program(program_id):
        return program_resp(svc.update_program(program_id, if_match(), body()))

    @app.delete(f"{P}/programs/<program_id>")
    def delete_program(program_id):
        svc.delete_program(program_id, if_match())
        return Response(status=204)

    # ------------------------------------------------------- collections

    @app.post(f"{P}/collections")
    def create_collection():
        collection = svc.create_collection(body())
        return collection_resp(collection, 201, location=f"{P}/collections/{collection.id}")

    @app.get(f"{P}/collections")
    def list_collections():
        return page_resp(*svc.list_collections(_query_args()))

    @app.get(f"{P}/collections/<collection_id>")
    def get_collection(collection_id):
        return collection_resp(svc.get_collection(collection_id))

    @app.put(f"{P}/collections/<collection_id>")
    def update_collection(collection_id):
        return collection_resp(svc.update_collection(collection_id, if_match(), body()))

    @app.delete(f"{P}/collections/<collection_id>")
    def delete_collection(collection_id):
        svc.delete_collection(collection_id, if_match())
        return Response(status=204)

    # ------------------------------------------------------------- cases

    @app.post(f"{P}/collections/<collection_id>/cases")
    def add_case(collection_id):
        return collection_resp(svc.add_case(collection_id, if_match(), body()), 201)

    @app.put(f"{P}/collections/<collection_id>/cases/<case_id>")
    def update_case(collection_id, case_id):
        return collection_resp(svc.update_case(collection_id, case_id, if_match(), body()))

    @app.delete(f"{P}/collections/<collection_id>/cases/<case_id>")
    def delete_case(collection_id, case_id):
        return collection_resp(svc.delete_case(collection_id, case_id, if_match()))

    # ------------------------------------------------------------ errors

    @app.errorhandler(ApiError)
    def on_api_error(err):
        return _error_response(err)

    @app.errorhandler(HTTPException)
    def on_http_error(err):
        if err.code == 404:
            return _error_response(RecordNotFound("route not found"))
        if err.code == 405:
            allowed = ", ".join(sorted(err.valid_methods or []))
            return _error_response(
                MethodNotAllowed(f"method {request.method} is not allowed on this route"),
                headers={"Allow": allowed},
            )
        if err.code == 413:
            return _error_response(PayloadTooLarge(max_bytes))
        if err.code == 415:
            return _error_response(UnsupportedMediaType("Content-Type must be application/json"))
        if 400 <= err.code < 500:
            return _error_response(InvalidRequest("request is not valid",
                                                  location="body", problem="malformed"))
        log.error("HTTP %s raised by framework", err.code)
        return _error_response(InternalError())

    @app.errorhandler(Exception)
    def on_unexpected(err):
        log.exception("unexpected error while handling %s %s", request.method, request.path)
        return _error_response(InternalError())

    return app
