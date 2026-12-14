"""Flask transport for the single-origin LAMBDA-studio application.

One Flask app serves the studio pages and assets, the authentication API,
the per-account library API, and (through a small WSGI dispatcher) the
Assign07 LAMBDA3 JSON-RPC endpoint at POST /rpc (API.md §2.3).

Routes only translate HTTP <-> the auth layer (studio_auth) and the library
service (studio_db.service). Password, session, CSRF, and throttle logic lives
in studio_auth; storage rules live in the service and store.

Processing order on authenticated library routes (API.md §2.1.1):
route/method -> session (401) -> Origin (403) -> CSRF token (403) -> the
Assign09 order (query, 413, 415, JSON, exists/owned, If-Match, body, unique,
capacity, apply + commit).
"""

import ipaddress
import json
import logging
import sys
import traceback

from flask import Flask, Response, g, request, send_from_directory
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge

from studio_auth import AuthConfig, AuthService, check_origin

from . import config
from .errors import (
    ApiError,
    AuthenticationRequired,
    InternalError,
    InvalidRequest,
    MethodNotAllowed,
    OriginRejected,
    PayloadTooLarge,
    RateLimited,
    RecordNotFound,
    UnsupportedMediaType,
)
from .service import DatabaseService

log = logging.getLogger(__name__)
P = config.API_PREFIX
STATIC_DIR = config.MYSOLUTION_DIR / "studio" / "static"
ASSIG07_DIR = config.MYSOLUTION_DIR / "Assig07"
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


# --------------------------------------------------------------- helpers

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
    if isinstance(err, RateLimited):
        extra["Retry-After"] = str(err.retry_after)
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


def _is_loopback_peer(addr):
    try:
        return ipaddress.ip_address(addr).is_loopback
    except ValueError:
        return False


def _client_ip(header_name=""):
    """The client address used as the throttle's client key (API.md §9).

    By default this is the TCP peer (`remote_addr`); no proxy header, including
    X-Forwarded-For, is trusted. With STUDIO_CLIENT_IP_HEADER set (e.g.
    CF-Connecting-IP) that one header is used instead, but only when the peer
    is a loopback address. Trust boundary: the app binds to loopback, and the
    only intended loopback client is the local cloudflared tunnel, which
    receives the header from Cloudflare's edge (the edge overwrites any value
    the visitor sent). A non-loopback peer could set the header to anything,
    so it is never trusted from one. The value must be exactly one IP address;
    a missing, empty, comma-separated (several values, or a repeated header) or
    unparsable value falls back to the peer address.
    """
    peer = request.remote_addr or "unknown"
    if not header_name or not _is_loopback_peer(peer):
        return peer
    raw = (request.headers.get(header_name) or "").strip()
    if not raw or "," in raw:
        return peer
    try:
        addr = ipaddress.ip_address(raw)
    except ValueError:
        return peer
    if getattr(addr, "ipv4_mapped", None) is not None:
        addr = addr.ipv4_mapped  # ::ffff:192.0.2.1 and 192.0.2.1 share one key
    return str(addr)  # canonical form, so spellings of one address share a key


# -------------------------------------------------------- /rpc dispatcher

class RpcDispatcher:
    """WSGI wrapper: POST /rpc goes to the Assign07 app, everything else to Flask.

    The Assign07 app is used unchanged (its own 405/413/415 plain-text
    behavior, JSON-RPC envelopes, killable worker). This wrapper adds only the
    Origin rule of API.md §2.3.1: an Origin header, when present on a POST,
    must be one of the allowed origins; a missing Origin is allowed.
    """

    def __init__(self, main_app, rpc_app, allowed_origins):
        self.main_app = main_app
        self.rpc_app = rpc_app
        self.allowed_origins = allowed_origins

    def __call__(self, environ, start_response):
        if environ.get("PATH_INFO") != "/rpc" or self.rpc_app is None:
            return self.main_app(environ, start_response)
        if environ.get("REQUEST_METHOD") == "POST":
            origin = environ.get("HTTP_ORIGIN")
            if origin is not None and origin not in self.allowed_origins:
                resp = _json_response(OriginRejected().to_body(), 403, headers={
                    "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
                    "Referrer-Policy": "same-origin", "Cache-Control": "no-store, no-transform"})
                return resp(environ, start_response)
        return self.rpc_app(environ, start_response)


def load_rpc_app():
    """Build the Assign07 LAMBDA3 JSON-RPC Flask app from MySolution/Assig07."""
    path = str(ASSIG07_DIR)
    if path not in sys.path:
        sys.path.insert(0, path)
    from lambda_rpc.transport import create_app as create_rpc_app
    return create_rpc_app()


# ------------------------------------------------------------ the app

def create_app(settings=None, *, db=None, service=None, auth=None, limits=None,
               rpc_app="default", auth_clock=None):
    """Build the application.

    settings  -- config.Settings (defaults to Settings.from_env()).
    db        -- an open sqlite_store.Database (defaults to one at settings.db_path).
    service   -- DatabaseService (defaults to one over SQLiteStore(db)).
    auth      -- studio_auth.AuthService (defaults to one over the account table).
    rpc_app   -- WSGI app for /rpc; "default" loads Assig07, None disables /rpc.
    auth_clock -- monotonic clock for sessions/CSRF/throttle (test hook).
    """
    settings = settings or config.Settings.from_env()
    settings.validate()

    if service is None or auth is None:
        from .sqlite_store import Database, SQLiteAccountRepository, SQLiteStore
        if db is None:
            db = Database(settings.db_path)
        if service is None:
            service = DatabaseService(SQLiteStore(db), limits=limits)
        if auth is None:
            auth_config = AuthConfig(
                session_idle_seconds=settings.session_idle_seconds,
                session_absolute_seconds=settings.session_absolute_seconds,
                argon2_time_cost=settings.argon2_time_cost,
                argon2_memory_kib=settings.argon2_memory_kib,
                argon2_parallelism=settings.argon2_parallelism,
            )
            auth_args = {"clock": auth_clock} if auth_clock is not None else {}
            auth = AuthService(SQLiteAccountRepository(db), auth_config, **auth_args)

    svc = service
    max_bytes = svc.limits["MAX_BODY_BYTES"]
    origins = settings.allowed_origins

    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = max_bytes
    app.extensions["studio_db.service"] = svc
    app.extensions["studio_db.auth"] = auth
    app.extensions["studio_db.db"] = db
    app.extensions["studio_db.settings"] = settings

    if rpc_app == "default":
        rpc_app = load_rpc_app()
    app.wsgi_app = RpcDispatcher(app.wsgi_app, rpc_app, origins)

    def client_ip():
        return _client_ip(settings.client_ip_header)

    # ------------------------------------------------------ cookies

    def session_cookie_value():
        return request.cookies.get(settings.session_cookie)

    def csrf_cookie_value():
        return request.cookies.get(settings.csrf_cookie)

    def set_session_cookie(resp, session_id):
        # Browser-session cookie: no Max-Age/Expires; expiry is enforced server-side.
        resp.set_cookie(settings.session_cookie, session_id, path="/", httponly=True,
                        samesite="Strict", secure=settings.secure_cookies)

    def set_csrf_cookie(resp, context_id, max_age):
        resp.set_cookie(settings.csrf_cookie, context_id, max_age=max_age, path="/",
                        httponly=True, samesite="Strict", secure=settings.secure_cookies)

    def clear_cookie(resp, name):
        resp.delete_cookie(name, path="/", httponly=True, samesite="Strict",
                           secure=settings.secure_cookies)

    # ------------------------------------------------- request guards

    def csrf_header():
        values = request.headers.getlist("X-CSRF-Token")
        return values[0] if len(values) == 1 else None

    def require_session():
        """401 unless the session cookie names a live session."""
        session = auth.authenticate(session_cookie_value())
        g.session = session
        return session

    def require_origin():
        check_origin(request.headers.get("Origin"), origins, required=True)

    def require_session_csrf(session):
        require_origin()
        auth.check_csrf(csrf_header(), session=session, anon_context_id=None,
                        allow_anonymous=False)

    def owner():
        """Session check for library routes; returns the verified account ID."""
        session = require_session()
        if request.method in UNSAFE_METHODS:
            require_session_csrf(session)
        return session.user_id

    def body():
        return _json_body(max_bytes)

    def auth_body():
        return _json_body(config.AUTH_MAX_BODY_BYTES)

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

    @app.after_request
    def common_headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        if request.path.startswith(P + "/") or request.path == P:
            # no-transform: a CDN in front (Cloudflare) must not compress the
            # body, because compressing turns ETag "3" into W/"3" (API.md §2.2).
            resp.headers["Cache-Control"] = "no-store, no-transform"
        if resp.status_code == 204:
            resp.headers.pop("Content-Type", None)  # no body, no media type
        return resp

    # ----------------------------------------------------- pages

    def page(filename):
        resp = send_from_directory(STATIC_DIR, filename, max_age=0)
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    @app.get("/")
    def studio_page():
        return page("index.html")

    @app.get("/signin")
    def signin_page():
        return page("signin.html")

    @app.get("/register")
    def register_page():
        return page("register.html")

    @app.get("/presentation")
    def presentation_page():
        # Public: the project video, no session needed (site-config.js holds the URL).
        return page("presentation.html")

    @app.get("/studio/<path:filename>")
    def studio_asset(filename):
        return page(filename)

    # ---------------------------------------------------- health

    @app.get(f"{P}/health")
    def health():
        return _json_response({"status": "ok", "version": config.API_VERSION})

    # ------------------------------------------------------ auth

    @app.get(f"{P}/auth/csrf")
    def auth_csrf():
        check_origin(request.headers.get("Origin"), origins, required=False)
        result = auth.csrf_bootstrap(session_cookie_value(), csrf_cookie_value())
        payload = {"csrf_token": result.csrf_token, "scope": result.scope}
        if result.expires_in is not None:
            payload["expires_in"] = result.expires_in
        resp = _json_response(payload)
        if result.new_anon_context_id is not None:
            set_csrf_cookie(resp, result.new_anon_context_id, result.expires_in)
        if result.clear_session_cookie:
            clear_cookie(resp, settings.session_cookie)
        return resp

    def pre_auth_guard():
        """Origin + CSRF for register/login (anonymous or session-bound token)."""
        require_origin()
        session = auth.peek_session(session_cookie_value())
        auth.check_csrf(csrf_header(), session=session,
                        anon_context_id=csrf_cookie_value(), allow_anonymous=True)

    @app.post(f"{P}/auth/register")
    def auth_register():
        pre_auth_guard()
        auth.register(auth_body(), client_ip())
        return _json_response({
            "status": "accepted",
            "message": "If this username is available, the account was created. "
                       "Sign in to continue.",
        }, 202)

    @app.post(f"{P}/auth/login")
    def auth_login():
        pre_auth_guard()
        result = auth.login(auth_body(), client_ip(),
                            presented_session_id=session_cookie_value(),
                            anon_context_id=csrf_cookie_value())
        resp = _json_response({"user": result.user, "csrf_token": result.csrf_token})
        set_session_cookie(resp, result.session_id)
        clear_cookie(resp, settings.csrf_cookie)
        return resp

    @app.post(f"{P}/auth/logout")
    def auth_logout():
        session = require_session()
        require_session_csrf(session)
        auth.logout(session)
        resp = Response(status=204)
        clear_cookie(resp, settings.session_cookie)
        return resp

    @app.get(f"{P}/auth/me")
    def auth_me():
        session = require_session()
        return _json_response({"user": auth.me(session)})

    @app.put(f"{P}/auth/password")
    def auth_password():
        session = require_session()
        require_session_csrf(session)
        result = auth.change_password(session, auth_body(), client_ip())
        resp = _json_response({"user": result.user, "csrf_token": result.csrf_token})
        set_session_cookie(resp, result.session_id)
        return resp

    # -------------------------------------------------- programs

    @app.post(f"{P}/programs")
    def create_program():
        user = owner()
        program = svc.create_program(user, body())
        return program_resp(program, 201, location=f"{P}/programs/{program.id}")

    @app.get(f"{P}/programs")
    def list_programs():
        user = owner()
        return page_resp(*svc.list_programs(user, _query_args()))

    @app.get(f"{P}/programs/<program_id>")
    def get_program(program_id):
        user = owner()
        return program_resp(svc.get_program(user, program_id))

    @app.put(f"{P}/programs/<program_id>")
    def update_program(program_id):
        user = owner()
        return program_resp(svc.update_program(user, program_id, if_match(), body()))

    @app.delete(f"{P}/programs/<program_id>")
    def delete_program(program_id):
        user = owner()
        svc.delete_program(user, program_id, if_match())
        return Response(status=204)

    # ----------------------------------------------- collections

    @app.post(f"{P}/collections")
    def create_collection():
        user = owner()
        collection = svc.create_collection(user, body())
        return collection_resp(collection, 201, location=f"{P}/collections/{collection.id}")

    @app.get(f"{P}/collections")
    def list_collections():
        user = owner()
        return page_resp(*svc.list_collections(user, _query_args()))

    @app.get(f"{P}/collections/<collection_id>")
    def get_collection(collection_id):
        user = owner()
        return collection_resp(svc.get_collection(user, collection_id))

    @app.put(f"{P}/collections/<collection_id>")
    def update_collection(collection_id):
        user = owner()
        return collection_resp(svc.update_collection(user, collection_id, if_match(), body()))

    @app.delete(f"{P}/collections/<collection_id>")
    def delete_collection(collection_id):
        user = owner()
        svc.delete_collection(user, collection_id, if_match())
        return Response(status=204)

    # ----------------------------------------------------- cases

    @app.post(f"{P}/collections/<collection_id>/cases")
    def add_case(collection_id):
        user = owner()
        return collection_resp(svc.add_case(user, collection_id, if_match(), body()), 201)

    @app.put(f"{P}/collections/<collection_id>/cases/<case_id>")
    def update_case(collection_id, case_id):
        user = owner()
        return collection_resp(
            svc.update_case(user, collection_id, case_id, if_match(), body()))

    @app.delete(f"{P}/collections/<collection_id>/cases/<case_id>")
    def delete_case(collection_id, case_id):
        user = owner()
        return collection_resp(svc.delete_case(user, collection_id, case_id, if_match()))

    # ---------------------------------------------------- errors

    @app.errorhandler(ApiError)
    def on_api_error(err):
        resp = _error_response(err)
        if isinstance(err, AuthenticationRequired) and session_cookie_value() is not None:
            clear_cookie(resp, settings.session_cookie)
        return resp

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
            limit = (config.AUTH_MAX_BODY_BYTES if request.path.startswith(f"{P}/auth/")
                     else max_bytes)
            return _error_response(PayloadTooLarge(limit))
        if err.code == 415:
            return _error_response(UnsupportedMediaType("Content-Type must be application/json"))
        if 400 <= err.code < 500:
            return _error_response(InvalidRequest("request is not valid",
                                                  location="body", problem="malformed"))
        log.error("HTTP %s raised by framework", err.code)
        return _error_response(InternalError())

    @app.errorhandler(Exception)
    def on_unexpected(err):
        # Log the exception type and route only: never the request body,
        # headers, cookies, or the exception text (which could echo input).
        frames = "".join(traceback.format_tb(err.__traceback__))
        log.error("unexpected %s while handling %s %s\n%s",
                  type(err).__name__, request.method, request.path, frames)
        return _error_response(InternalError())

    return app

