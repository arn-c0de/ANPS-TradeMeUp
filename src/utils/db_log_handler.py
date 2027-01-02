"""Python logging.Handler that writes records to the system_logs DB table."""
import atexit
import logging
import threading
from collections import deque
from datetime import UTC, datetime

from src.utils.log_retention import prune_system_logs
from src.utils.redact import redact_text

_PY_TO_APP_LEVEL = {
    logging.DEBUG:    "DEBUG",
    logging.INFO:     "INFO",
    logging.WARNING:  "WARNING",
    logging.ERROR:    "ERROR",
    logging.CRITICAL: "ERROR",
}

# Third-party logger prefixes that are too noisy — only WARNING+ from these
_NOISY_PREFIXES = (
    "sqlalchemy", "uvicorn", "fastapi", "httpx", "httpcore",
    "urllib3", "asyncio", "yfinance", "hpack", "h2",
    "werkzeug",  # one line per request, and an open dashboard sends several per second
)
_PRUNE_INTERVAL = 200

_FLUSH_INTERVAL = 1.0     # seconds a record may wait before it is written
_MAX_BUFFERED = 10_000    # drop the oldest records beyond this (DB unreachable)


def _is_noisy(name: str) -> bool:
    return any(name.startswith(p) for p in _NOISY_PREFIXES)


class DBLogHandler(logging.Handler):
    """Inserts Python log records into the system_logs PostgreSQL table.

    Records are buffered and written in batches by a background thread, because
    one transaction per log line made every logging call wait for a commit.
    Errors are written immediately, so they survive a crash that follows them.

    Attach to the root logger (or a specific logger) after the DB is ready:

        from src.utils.db_log_handler import DBLogHandler
        logging.getLogger().addHandler(DBLogHandler(source="api"))
    """

    def __init__(self, source: str = "system", level: int = logging.INFO):
        super().__init__(level)
        self.source = source[:50]
        self._write_count = 0
        self._buffer: deque[dict] = deque(maxlen=_MAX_BUFFERED)
        self._buffer_lock = threading.Lock()
        self._flush_lock = threading.Lock()
        self._writer: threading.Thread | None = None
        self._stopped = threading.Event()
        atexit.register(self.close)

    def emit(self, record: logging.LogRecord):
        try:
            # Skip noisy third-party logs below WARNING
            if _is_noisy(record.name) and record.levelno < logging.WARNING:
                return

            app_level = _PY_TO_APP_LEVEL.get(record.levelno, "INFO")
            message   = redact_text(self.format(record))[:4000]
            details   = None

            if record.exc_info:
                import traceback
                details = {
                    "exception": redact_text("".join(traceback.format_exception(*record.exc_info)))[:2000]
                }

            with self._buffer_lock:
                self._buffer.append({
                    "timestamp": datetime.fromtimestamp(record.created, tz=UTC),
                    "level":     app_level,
                    "source":    self.source,
                    "component": record.name[:100],
                    "message":   message,
                    "details":   details,
                })

            if record.levelno >= logging.ERROR or self._stopped.is_set():
                self.flush()
            elif self._writer is None:
                # emit() runs under the handler lock, so this starts only once
                self._writer = threading.Thread(
                    target=self._write_loop, name="db-log-writer", daemon=True
                )
                self._writer.start()
        except Exception:
            pass  # never let log handler errors propagate

    def _write_loop(self):
        while not self._stopped.wait(_FLUSH_INTERVAL):
            self.flush()

    def flush(self):
        """Write all buffered records in one transaction. Never raises."""
        # Non-blocking: if the writer is busy it owns the buffer, and waiting
        # here could deadlock on a record logged by the insert itself.
        if not self._buffer or not self._flush_lock.acquire(blocking=False):
            return
        batch = []
        try:
            from src.models.database import SessionLocal
            from src.models.system_logs import SystemLog

            with self._buffer_lock:
                batch = list(self._buffer)
                self._buffer.clear()
            with SessionLocal() as db:
                db.add_all([SystemLog(**entry) for entry in batch])
                db.commit()

            before = self._write_count // _PRUNE_INTERVAL
            self._write_count += len(batch)
            batch.clear()
            if self._write_count // _PRUNE_INTERVAL > before:
                prune_system_logs()
        except Exception:
            with self._buffer_lock:
                # Keep the newest records if more arrived during the failed write.
                available = _MAX_BUFFERED - len(self._buffer)
                if available > 0:
                    self._buffer.extendleft(reversed(batch[-available:]))
        finally:
            self._flush_lock.release()

    def close(self):
        """Stop the writer thread and write what is left."""
        if self._stopped.is_set():
            return
        self._stopped.set()
        writer = self._writer
        if writer is not None and writer is not threading.current_thread():
            writer.join(timeout=5)
        self.flush()
        atexit.unregister(self.close)
        super().close()


def attach_db_handler(source: str = "system", level: int = logging.INFO) -> DBLogHandler:
    """Convenience: create a DBLogHandler and attach it to the root logger."""
    handler = DBLogHandler(source=source, level=level)
    handler.setFormatter(logging.Formatter("%(message)s"))
    logging.getLogger().addHandler(handler)
    return handler
