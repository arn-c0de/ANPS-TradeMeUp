"""Whether the database is saved for other computers, as scripts/sync.py on the host last noted it."""
import json
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

STATUS_FILE = Path("logs/sync-status.json")
# The timer checks every ten minutes, and a dump is uploaded every hour
_CHECK_SECONDS = 35 * 60
_LATE_SECONDS = 3 * 3600


@dataclass(frozen=True)
class SyncStatus:
    name: str
    saved: datetime | None
    saved_by: str
    problem: str  # empty if all is well


def read_sync_status(now: float | None = None) -> SyncStatus | None:
    """The state of the sync, or None if it is not set up on this computer."""
    try:
        data = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
        now = time.time() if now is None else now
        return SyncStatus(
            name=str(data["name"]),
            saved=datetime.fromisoformat(data["saved"]) if data.get("saved") else None,
            saved_by=str(data.get("saved_by") or ""),
            problem=_problem(data, now),
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _problem(data: dict, now: float) -> str:
    if data.get("error"):
        return str(data["error"])
    if not data.get("mine"):
        return f"{data.get('active') or 'Another computer'} has taken over. Stop TradeMeUp here, nothing is saved any more"
    if now - float(data["checked"]) > _CHECK_SECONDS:
        return "The timer that saves the data does not run"
    if now - float(data["since"]) > _LATE_SECONDS:
        return "The data has not been saved for more than three hours"
    return ""
