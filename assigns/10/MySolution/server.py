"""Entry point: python server.py  ->  http://127.0.0.1:8000/

One process serves the studio (/, /signin, /register, /studio/...), the
authenticated REST API (/api/v1/...), and the Assign07 LAMBDA3 JSON-RPC
service (POST /rpc). Settings come from environment variables (API.md §3).
Library data and accounts are stored in SQLite and survive restarts;
sessions live in this process and end when it stops.
"""

import os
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
    app.run(host=settings.host, port=settings.port, threaded=True, debug=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
