"""Databases tab: log of exports and imports."""

import json
import logging
import socket
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

logger = logging.getLogger(__name__)


HISTORY_FILE = Path(__file__).resolve().parents[4] / "data" / "db_history.json"


_HISTORY_LOCK = Lock()


def _load_history() -> list:
    try:
        events = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [event for event in events if isinstance(event, dict)] if isinstance(events, list) else []


def _save_history(events: list) -> None:
    HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=HISTORY_FILE.parent, mode="w", encoding="utf-8", delete=False) as file:
        temporary = Path(file.name)
        try:
            json.dump(events, file, indent=2)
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
