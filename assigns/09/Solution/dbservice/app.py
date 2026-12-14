"""Flask HTTP transport for the versioned LAMBDA-studio REST contract."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from flask import Flask, jsonify, request, send_from_directory
from werkzeug.exceptions import BadRequest, HTTPException, RequestEntityTooLarge

from .errors import ApiError
from .lambda_rpc import register_rpc_routes
from .service import DatabaseService
from .store import InMemoryStore, Store
from .validation import (
    MAX_REQUEST_BYTES,
    validate_case,
    validate_collection,
    validate_identifier,
    validate_page_size,
    validate_program,
)

logger = logging.getLogger(__name__)


def create_app(store: Store | None = None) -> Flask:
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = MAX_REQUEST_BYTES
    app.json.sort_keys = False
    repository = store if store is not None else InMemoryStore()
    app.extensions["database_store"] = repository
    service = DatabaseService(repository)
    app.extensions["database_service"] = service
    register_rpc_routes(app)
    studio_dir = Path(__file__).resolve().parent.parent / "studio"

    @app.get("/")
    def studio_home():
        return send_from_directory(studio_dir, "index.html")

    @app.get("/studio/<path:filename>")
    def studio_asset(filename: str):
        return send_from_directory(studio_dir, filename)

    @app.errorhandler(ApiError)
    def api_error(error: ApiError):
        response = jsonify(error.body())
        response.status_code = error.status
        return response

    @app.errorhandler(RequestEntityTooLarge)
    def too_large(_error: RequestEntityTooLarge):
        return jsonify({"error": {"code": "invalid_request", "message": "Request body exceeds the 1000000-byte limit."}}), 413

    @app.errorhandler(BadRequest)
    def malformed_json(_error: BadRequest):
        return jsonify({"error": {"code": "invalid_request", "message": "Malformed JSON request body."}}), 400

    @app.errorhandler(HTTPException)
    def http_error(error: HTTPException):
        code = "record_not_found" if error.code == 404 else "method_not_allowed" if error.code == 405 else "invalid_request"
        return jsonify({"error": {"code": code, "message": error.name}}), error.code

    @app.errorhandler(Exception)
    def unexpected(error: Exception):
        logger.exception("Unexpected LAMBDA-studio service failure", exc_info=error)
        return jsonify({"error": {"code": "internal_error", "message": "An unexpected server error occurred."}}), 500

    def json_body() -> dict[str, Any]:
        if request.mimetype != "application/json":
            raise ApiError(415, "unsupported_media_type", "Content-Type must be application/json.")
        value = request.get_json(silent=False)
        if not isinstance(value, dict):
            raise ApiError(400, "invalid_request", "Request body must be a JSON object.")
        return value

    def page_parameters() -> tuple[int, str | None]:
        unknown = set(request.args.keys()) - {"limit", "cursor"}
        if unknown:
            raise ApiError(400, "invalid_request", f"Unknown query parameter(s): {', '.join(sorted(unknown))}.")
        for key in request.args:
            if len(request.args.getlist(key)) != 1:
                raise ApiError(400, "invalid_request", f"Query parameter '{key}' may appear only once.")
        return validate_page_size(request.args.get("limit")), request.args.get("cursor")

    def entity_response(key: str, row: dict[str, Any], status: int = 200):
        response = jsonify({key: row})
        response.status_code = status
        response.headers["ETag"] = f'"{row["revision"]}"'
        return response

    def collection_response(row: dict[str, Any], status: int = 200):
        return entity_response("collection", row, status)

    def program_response(row: dict[str, Any], status: int = 200):
        return entity_response("program", row, status)

    @app.get("/api/v1/health")
    def health():
        return jsonify({"status": "ok", "version": "1.0"})

    @app.route("/api/v1/programs", methods=["GET", "POST"])
    def programs():
        if request.method == "POST":
            return program_response(service.create_program(validate_program(json_body())), 201)
        limit, cursor = page_parameters()
        return jsonify(service.list_records("programs", limit, cursor))

    @app.route("/api/v1/programs/<record_id>", methods=["GET", "PUT", "DELETE"])
    def program(record_id: str):
        record_id = validate_identifier(record_id)
        if request.method == "GET":
            return program_response(service.get_program(record_id))
        if request.method == "PUT":
            return program_response(service.update_program(record_id, validate_program(json_body()), request.headers.get("If-Match")))
        service.delete_program(record_id, request.headers.get("If-Match"))
        return "", 204

    @app.route("/api/v1/collections", methods=["GET", "POST"])
    def collections():
        if request.method == "POST":
            return collection_response(service.create_collection(validate_collection(json_body())), 201)
        limit, cursor = page_parameters()
        return jsonify(service.list_records("collections", limit, cursor))

    @app.route("/api/v1/collections/<collection_id>", methods=["GET", "PUT", "DELETE"])
    def collection(collection_id: str):
        collection_id = validate_identifier(collection_id)
        if request.method == "GET":
            return collection_response(service.get_collection(collection_id))
        if request.method == "PUT":
            row = service.update_collection(collection_id, validate_collection(json_body()), request.headers.get("If-Match"))
            return collection_response(row)
        service.delete_collection(collection_id, request.headers.get("If-Match"))
        return "", 204

    @app.route("/api/v1/collections/<collection_id>/cases", methods=["POST"])
    def add_case(collection_id: str):
        row = service.add_case(
            validate_identifier(collection_id), validate_case(json_body()), request.headers.get("If-Match")
        )
        return collection_response(row, 201)

    @app.route("/api/v1/collections/<collection_id>/cases/<case_id>", methods=["PUT", "DELETE"])
    def case(collection_id: str, case_id: str):
        collection_id = validate_identifier(collection_id)
        case_id = validate_identifier(case_id)
        if request.method == "PUT":
            row = service.update_case(collection_id, case_id, validate_case(json_body()), request.headers.get("If-Match"))
        else:
            row = service.delete_case(collection_id, case_id, request.headers.get("If-Match"))
        return collection_response(row)

    return app
