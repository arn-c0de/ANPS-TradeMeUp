"""Databases tab: log of exports and imports."""

import json
import logging
import socket
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

from src.utils.local_files import open_local_file
from src.utils.redact import redact_log_details

logger = logging.getLogger(__name__)


HISTORY_FILE = Path(__file__).resolve().parents[4] / "data" / "db_history.json"


_HISTORY_LOCK = Lock()


def _load_history() -> list:
    try:
        with open(HISTORY_FILE, encoding="utf-8", opener=open_local_file) as file:
            events = json.load(file)
    except (OSError, ValueError):
        return []
    return [redact_log_details(event) for event in events if isinstance(event, dict)] if isinstance(events, list) else []


def _save_history(events: list) -> None:
    HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=HISTORY_FILE.parent, mode="w", encoding="utf-8", delete=False) as file:
        temporary = Path(file.name)
        try:
            json.dump([redact_log_details(event) for event in events], file, indent=2)
            file.close()
            temporary.replace(HISTORY_FILE)
        finally:
            temporary.unlink(missing_ok=True)


def _record_event(event_type: str, stats: dict, notes: str = "", source_file: str = "") -> bool:
    with _HISTORY_LOCK:
        events = _load_history()
        events.append({
            "event_type": event_type,
            "timestamp": datetime.now(UTC).isoformat(),
            "hostname": socket.gethostname(),
            "stats": stats,
            "notes": notes,
            "source_file": source_file,
        })
        try:
            _save_history(events)
        except OSError as exc:
            logger.warning("Could not save database %s history (%s)", event_type, type(exc).__name__)
            return False
        return True
