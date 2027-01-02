"""Chart tab callbacks: shared helpers."""

import logging
import time

import dash
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.models.database import engine as _engine

# The shared provider singleton, not a per-module instance.

logger = logging.getLogger(__name__)


def report_failure(action: str, exc: Exception) -> None:
    """Tell the user that a line was not saved, and draw the charts as they are stored."""
    logger.warning("Could not %s (%s)", action, type(exc).__name__)
    now = int(time.time() * 1000)
    dash.set_props("chart-notice", {"data": {"text": f"Could not {action}: the database did not answer.", "at": now}})
    dash.set_props("chart-redraw", {"data": now})


def _search_entity_symbols(search_value: str) -> list[dict[str, str]]:
    """Search the Entity table by ticker or company name; return dropdown options."""
    from src.models.entities import Entity

    try:
        with Session(_engine) as db:
            search_term = f"%{search_value.upper()}%"
            entities = db.scalars(
                select(Entity).where(
                    (Entity.entity_id.ilike(search_term)) |
                    (Entity.entity_name.ilike(search_term))
                ).limit(20)
            ).all()

            # Format as dropdown options: "AAPL - Apple Inc."
            return [
                {"label": f"{entity.entity_id} - {entity.entity_name}", "value": entity.entity_id}
                for entity in entities
            ]
    except Exception as e:
        logger.error(f"Error searching symbols: {e}")
        return []
