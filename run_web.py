"""Start the web application only (production WSGI server: Waitress).

    python run_web.py

Serves the Bootstrap UI + REST/SSE API on ``HOST:PORT`` (default 0.0.0.0:8080).
This starts the **web process only**. For split-process deployments run
``python manage.py bootstrap`` once before starting web/worker/collab, then run
the worker separately with ``python run_worker.py`` so tasks actually execute.

For the usual single-command setup that launches both the web server and the
worker together, use ``python run.py`` instead.
"""

from __future__ import annotations

from app.config import Config
from app.logging_setup import configure as configure_logging

# Before create_app so the web process claims the "web" role (and its own
# rotating file); create_app's own call then becomes a no-op.
configure_logging("web", Config)

from app import __version__, create_app  # noqa: E402  (after logging setup)

app = create_app()


def main() -> None:
    try:
        from waitress import serve
    except ImportError:  # pragma: no cover - dev fallback
        print("waitress not installed; falling back to Flask's dev server.")
        app.run(host=Config.HOST, port=Config.PORT, threaded=True)
        return

    print(f"Test Platform v{__version__} -> http://{Config.HOST}:{Config.PORT}")
    # ``threads`` must be generous: each open SSE stream holds one thread.
    serve(app, host=Config.HOST, port=Config.PORT, recv_bytes=Config.WEB_RECV_BYTES,
          threads=max(16, Config.HUEY_WORKERS * 2))


if __name__ == "__main__":
    main()
