"""What happens around the first request of a page: cached assets and preloaded prices."""
import logging
import threading
import time
from collections.abc import Callable

from flask import request

logger = logging.getLogger(__name__)

ASSET_MAX_AGE = 365 * 24 * 3600  # seconds
PRELOAD_INTERVAL = 600  # seconds


def cache_versioned_assets(server) -> None:
    """Let the browser keep assets whose address contains their modification time.

    It asked for each of them on every page load, and the page waited for the answers.
    """
    @server.after_request
    def allow_caching(response):
        if request.path.startswith("/assets/") and "m" in request.args and response.status_code in (200, 304):
            response.headers["Cache-Control"] = f"private, max-age={ASSET_MAX_AGE}, immutable"
        return response


def preload_on_page_load(server, load: Callable[[], None]) -> None:
    """Run ``load`` in the background when a page is opened, at most every ten minutes."""
    lock = threading.Lock()
    last_started = float("-inf")

    def run() -> None:
        try:
            load()
        except Exception as exc:
            # Only the type: the message could contain private data
            logger.warning("Preloading failed (%s)", type(exc).__name__)

    @server.after_request
    def start(response):
        nonlocal last_started
        if request.path.endswith("/_dash-layout") and response.status_code == 200:
            with lock:
                due = time.monotonic() - last_started >= PRELOAD_INTERVAL
                if due:
                    last_started = time.monotonic()
            if due:
                threading.Thread(target=run, name="preload", daemon=True).start()
        return response
