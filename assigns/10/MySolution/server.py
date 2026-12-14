"""Entry point: python server.py  ->  http://127.0.0.1:8000/

One process serves the studio (/, /signin, /register, /studio/...), the
authenticated REST API (/api/v1/...), and the Assign07 LAMBDA3 JSON-RPC
service (POST /rpc). Settings come from environment variables (API.md §3).
Library data and accounts are stored in SQLite and survive restarts;
sessions live in this process and end when it stops.

The app is served by waitress, a production WSGI server (worker threads, no
debugger, no reloader, no access log). Werkzeug's development server is never
used. SIGTERM and SIGINT stop it cleanly.
"""

import os
import signal
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def main():
    import logging

    from studio_db import config, logsafety

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logsafety.install()
    log = logging.getLogger("lambda_studio")

    try:
        settings = config.Settings.from_env()
    except config.ConfigError as err:
        print(f"configuration error: {err}", file=sys.stderr)
        return 2

    from studio_db.routes import create_app

    app = create_app(settings)
    log.info("LAMBDA-studio listening on http://%s:%s/ (allowed origins: %s; "
             "secure cookies: %s)", settings.host, settings.port,
             ", ".join(sorted(settings.allowed_origins)), settings.secure_cookies)
    log.info("sessions are kept in memory: restarting this process signs everyone out")
    if settings.client_ip_header:
        log.info("client address for throttling: %s header, trusted from loopback "
                 "peers only", settings.client_ip_header)

    def stop(signum, frame):
        # A second SIGTERM while shutting down kills the process outright.
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        raise SystemExit(0)

    # waitress catches SystemExit/KeyboardInterrupt, closes its sockets and
    # worker threads, and returns; the interpreter then exits normally, which
    # also stops the LAMBDA3 worker processes of /rpc.
    signal.signal(signal.SIGTERM, stop)

    import waitress

    # Its own log lines go to the "waitress" logger, which propagates to the
    # root handlers and so through logsafety's redacting filter.
    waitress.serve(app, host=settings.host, port=settings.port, threads=8)
    log.info("LAMBDA-studio stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
