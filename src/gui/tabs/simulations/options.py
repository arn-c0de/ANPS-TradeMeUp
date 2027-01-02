"""Simulations tab: options of the entity filters."""

import logging

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.gui.utils.date_filter import in_date_range
from src.models.entities import Entity
from src.models.predictions import Prediction
from src.models.trading_simulation import TradingSimulation
from src.utils.cache import cached_query

logger = logging.getLogger(__name__)

# Seconds the options of a filter are reused; they list every entity with rows
_OPTIONS_TTL = 60


def _counted_options(engine, stmt, counted, noun: str, date_range, fallback) -> list[dict]:
    """Dropdown options of the entities in ``stmt``, each with the number of its ``counted`` rows.

    Without a result of the counting query, the entities of ``fallback`` are listed.
    """
    try:
        with Session(engine) as db:
            rows = db.execute(
                in_date_range(stmt, counted.class_.created_at, date_range)
                .group_by(Entity.entity_id, Entity.entity_name)
                .having(func.count(counted) > 0).order_by(Entity.entity_name)
            ).all()
            return [
                {"label": f"{entity.entity_name} ({entity.entity_id}) - {count} {noun}{'s' if count != 1 else ''}",
                 "value": entity.entity_id}
                for entity, count in rows
            ]
    except Exception:
        logger.warning("Entities could not be counted, listing them without numbers", exc_info=True)
    try:
        with Session(engine) as db:
            return [{"label": f"{e.entity_name} ({e.entity_id})", "value": e.entity_id}
                    for e in db.scalars(fallback.order_by(Entity.entity_name))]
    except Exception:
        return []


@cached_query(key_prefix="simulations:prediction_entity_options", ttl=_OPTIONS_TTL, skip_empty=True)
def get_prediction_entity_options(engine, date_range=None):
    """Entities with predictions, to create simulations from."""
    return _counted_options(
        engine,
        select(Entity, func.count(Prediction.prediction_id))
        .join(Prediction, Prediction.entity_id == Entity.entity_id),
        Prediction.prediction_id, "Prediction", date_range,
        fallback=select(Entity).join(Prediction, Prediction.entity_id == Entity.entity_id).distinct(),
    )


@cached_query(key_prefix="simulations:entity_options", ttl=_OPTIONS_TTL, skip_empty=True)
def get_entity_options(engine, date_range=None):
    """Companies with simulations, to filter the table."""
    companies = Entity.entity_type == "company"
    return _counted_options(
        engine,
        select(Entity, func.count(TradingSimulation.simulation_id))
        .join(TradingSimulation, TradingSimulation.entity_id == Entity.entity_id).where(companies),
        TradingSimulation.simulation_id, "Simulation", date_range, fallback=select(Entity).where(companies),
    )
