"""Publication-time provenance for feed entries and historical replays."""

import re
from datetime import UTC, datetime, time
from zoneinfo import ZoneInfo

PUBLICATION_PRECISION = "publication_time_precision"
TIMESTAMP, DATE, UPDATED, OBSERVED, UNKNOWN = "timestamp", "date", "updated", "observed", "unknown"
GOOGLE_NEWS_TIME = ZoneInfo("America/Los_Angeles")

_CLOCK = re.compile(r"(?:[Tt]|\s)\d{1,2}:\d{2}")
_ZONE = re.compile(r"(?:Z|[+-]\d{2}:?\d{2}|\s(?:UT|UTC|GMT|[ECMP][SD]T))$", re.IGNORECASE)


def google_date_only(source: str | None, moment: datetime) -> bool:
    return "Google News" in (source or "") and moment.astimezone(GOOGLE_NEWS_TIME).time() == time.min


def publication_precision(
    source: str, raw: str | None, stated: datetime | None, used: datetime, *, updated_only: bool = False,
) -> str:
    """Classify the timestamp written by ingestion, preserving uncertainty."""
    if stated is None or (stated if stated.tzinfo else stated.replace(tzinfo=UTC)) > used:
        return OBSERVED
    if updated_only:
        return UPDATED
    if google_date_only(source, used):
        return DATE
    if not isinstance(raw, str) or not raw.strip():
        return UNKNOWN
    if not _CLOCK.search(raw):
        return DATE
    return TIMESTAMP if _ZONE.search(raw.strip()) else UNKNOWN
