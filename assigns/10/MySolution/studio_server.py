"""LAMBDA Studio server: serves the static studio and forwards API calls.

    python3 studio_server.py   ->  http://127.0.0.1:8002/

  /                -> studio/static/index.html
  /static/...      -> studio/static/...
  /api/v1/...      -> database service   (default http://127.0.0.1:8001)
  /rpc             -> LAMBDA3 service    (default http://127.0.0.1:8000)

The browser only ever talks to this one origin, so neither backend needs CORS.
This server has no storage and no LAMBDA logic: it copies method, path,
query, body, Content-Type and If-Match upstream, and copies status, body,
Content-Type, ETag, Location and Allow back (API.md §2.3). If a backend
cannot be reached it answers 502 with the database error envelope and code
"upstream_unavailable".

Environment overrides: STUDIO_PORT, STUDIO_DB_URL, STUDIO_LAMBDA_URL.
"""

import json
import logging
import os
import urllib.error
import urllib.request
from pathlib import Path

from flask import Flask, Response, request, send_from_directory

HOST = "127.0.0.1"
PORT = int(os.environ.get("STUDIO_PORT", "8002"))
DB_URL = os.environ.get("STUDIO_DB_URL", "http://127.0.0.1:8001").rstrip("/")
LAMBDA_URL = os.environ.get("STUDIO_LAMBDA_URL", "http://127.0.0.1:8000").rstrip("/")
STATIC_DIR = Path(__file__).resolve().parent / "studio" / "static"

DB_TIMEOUT = 10      # seconds
LAMBDA_TIMEOUT = 20  # LAMBDA3 has its own 5 s deadline plus worker start-up
MAX_BODY = 2 * 1024 * 1024  # larger than either backend's limit, so they decide

REQUEST_HEADERS = ("Content-Type", "If-Match")
RESPONSE_HEADERS = ("Content-Type", "ETag", "Location", "Allow")

log = logging.getLogger("studio")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # pass 3xx through unchanged


_opener = urllib.request.build_opener(_NoRedirect)


def _unavailable(name, url):
    body = {"error": {"code": "upstream_unavailable",
                      "message": f"the {name} at {url} is not reachable"}}
    return Response(json.dumps(body), status=502, mimetype="application/json")


def forward(base_url, name, timeout):
    target = base_url + request.full_path.rstrip("?")
    headers = {k: v for k in REQUEST_HEADERS if (v := request.headers.get(k)) is not None}
    data = request.get_data() or None
    upstream = urllib.request.Request(target, data=data, method=request.method, headers=headers)
    try:
        with _opener.open(upstream, timeout=timeout) as resp:
            status, body, resp_headers = resp.status, resp.read(), resp.headers
    except urllib.error.HTTPError as err:  # 4xx/5xx from the backend: pass it through
        status, body, resp_headers = err.code, err.read(), err.headers
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as err:
        log.warning("%s unreachable: %s %s (%s)", name, request.method, target, err)
        return _unavailable(name, base_url)
    out = Response(body, status=status)
    out.headers.remove("Content-Type")
    for key in RESPONSE_HEADERS:
        if (value := resp_headers.get(key)) is not None:
            out.headers[key] = value
    return out


def create_app():
    app = Flask(__name__, static_folder=str(STATIC_DIR), static_url_path="/static")
    app.config["MAX_CONTENT_LENGTH"] = MAX_BODY
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0  # always serve the current files

    @app.before_request
    def proxy():
        path = request.path
        if path == "/api/v1" or path.startswith("/api/v1/"):
            return forward(DB_URL, "database service", DB_TIMEOUT)
        if path == "/rpc":
            return forward(LAMBDA_URL, "LAMBDA3 service", LAMBDA_TIMEOUT)
        return None

    @app.get("/")
    def index():
        return send_from_directory(STATIC_DIR, "index.html")

    return app


def main():
    logging.basicConfig(level=logging.INFO)
    log.info("studio on http://%s:%d/  database -> %s  LAMBDA3 -> %s",
             HOST, PORT, DB_URL, LAMBDA_URL)
    create_app().run(host=HOST, port=PORT, threaded=True, debug=False)


if __name__ == "__main__":
    main()
