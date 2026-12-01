"""Entry point: python3 server.py  ->  http://127.0.0.1:8001/api/v1

All data is kept in memory and is lost when this process stops.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def main():
    import logging

    from studio_db import config
    from studio_db.routes import create_app

    logging.basicConfig(level=logging.INFO)
    logging.getLogger(__name__).warning(
        "LAMBDA-studio database: data is kept in memory only and is lost when this process stops"
    )
    app = create_app()
    app.run(host=config.HOST, port=config.PORT, threaded=True, debug=False)


if __name__ == "__main__":
    main()
