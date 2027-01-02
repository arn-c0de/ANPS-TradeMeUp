"""Databases tab: statistics, pages of records and their deletion."""

import json
import logging
import re

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, joinedload

from src.gui.utils.time_format import local_time
from src.models.data_quality import DataQualityScore
from src.models.database import engine as _engine
from src.models.predictions import Prediction
from src.models.processed_news import ProcessedNews
from src.models.raw_news import RawNews
from src.models.trading_simulation import TradingSimulation
from src.services.news_records import delete_news, processing_state
from src.utils.cache import cached_query

from .tables import _MODEL_MAP

logger = logging.getLogger(__name__)


# Pages are sorted by time and id: rows of one batch share the time, and without
# the id each page may sort them differently and leave some out.
PAGE_SIZE = 20


# Table stats are a COUNT(*) per table; cache them briefly so tab switches do
# not re-run the whole set. The refresh button invalidates the entry.
DB_STATS_TTL = 10


_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I
)


@cached_query(key_prefix="databases:table_stats", ttl=DB_STATS_TTL)
def _query_db_stats() -> dict:
    """Row count per managed table, plus the on-disk database size.

    One COUNT(*) per table plus a pg_database_size() call, so it is cached for
    the moment it takes a user to switch back to this tab. The explicit refresh
    button clears the entry first - see _refresh_stats.
    """
    stats = {}
    with Session(_engine) as db:
        for tbl, model in _MODEL_MAP.items():
            try:
                stats[tbl] = db.scalar(select(func.count()).select_from(model)) or 0
            except Exception:
                stats[tbl] = "?"
        try:
            row = db.execute(text(
                "SELECT pg_size_pretty(pg_database_size(current_database()))"
            )).fetchone()
            stats["_db_size"] = row[0] if row else "N/A"
        except Exception:
            stats["_db_size"] = "N/A"
    return stats


def _get_db_stats() -> dict:
    """Table stats, or {'_error': ...} if the database is unreachable.

    The failure path stays outside the cache so a transient outage is not
    served back for the whole TTL.
    """
    try:
        return _query_db_stats()
    except Exception as e:
        # The text can contain host and user of the database
        logger.error("Error reading the database statistics: %s", e, exc_info=True)
        return {"_error": True}


def _invalidate_db_stats() -> None:
    """Drop the cached table stats after anything writes to the database."""
    try:
        _query_db_stats.cache_invalidate()
    except Exception as e:  # never let a cache problem break a delete/import
        logger.debug(f"Could not invalidate db stats cache: {e}")


def _get_news_page(page: int) -> tuple[list, int]:
    offset = page * PAGE_SIZE
    with Session(_engine) as db:
        total = db.scalar(select(func.count()).select_from(RawNews)) or 0
        rows = (
            db.scalars(
                select(RawNews)
                .order_by(RawNews.published_at.desc(), RawNews.news_id)
                .offset(offset)
                .limit(PAGE_SIZE)
            ).all()
        )
        news_ids = [str(r.news_id) for r in rows]
        states = {
            str(news_id): state for news_id, state in db.execute(
                select(RawNews.news_id, processing_state())
                .outerjoin(ProcessedNews, ProcessedNews.news_id == RawNews.news_id)
                .outerjoin(DataQualityScore, DataQualityScore.news_id == RawNews.news_id)
                .where(RawNews.news_id.in_(news_ids))
            )
        }
        # One query for the page; each id still reads the GIN index
        pred_counts = dict(db.execute(text(
            "SELECT shown.news_id, COUNT(p.prediction_id) "
            "FROM unnest(CAST(:news_ids AS text[])) AS shown(news_id) "
            "LEFT JOIN predictions p ON p.related_news_ids @> jsonb_build_array(shown.news_id) "
            "GROUP BY shown.news_id"
        ), {"news_ids": news_ids}).all()) if news_ids else {}
        data = []
        for r in rows:
            nid = str(r.news_id)
            data.append({
                "news_id": nid,
                "title": r.title or "",
                "source": r.source or "",
                "published_at": local_time(r.published_at).strftime("%Y-%m-%d %H:%M") if r.published_at else "",
                "state": states.get(nid, "waiting"),
                "predictions": pred_counts.get(nid, 0),
            })
        return data, total


def _get_predictions_page(page: int) -> tuple[list, int]:
    offset = page * PAGE_SIZE
    with Session(_engine) as db:
        total = db.scalar(select(func.count()).select_from(Prediction)) or 0
        rows = (
            db.scalars(
                select(Prediction).options(joinedload(Prediction.entity))
                .order_by(Prediction.created_at.desc(), Prediction.prediction_id)
                .offset(offset)
                .limit(PAGE_SIZE)
            ).all()
        )
        data = []
        for r in rows:
            news_count = len(r.related_news_ids) if r.related_news_ids else 0
            data.append({
                "prediction_id": str(r.prediction_id),
                "entity_id": r.entity_id or "",
                "entity_name": r.entity.entity_name if r.entity else None,
                "horizon": r.horizon or "",
                "confidence": f"{r.confidence:.2f}" if r.confidence is not None else "",
                "created_at": local_time(r.created_at).strftime("%Y-%m-%d %H:%M") if r.created_at else "",
                "news_count": news_count,
            })
        return data, total


def _get_simulations_page(page: int) -> tuple[list, int]:
    offset = page * PAGE_SIZE
    with Session(_engine) as db:
        total = db.scalar(select(func.count()).select_from(TradingSimulation)) or 0
        rows = (
            db.scalars(
                select(TradingSimulation).options(joinedload(TradingSimulation.entity))
                .order_by(TradingSimulation.created_at.desc(), TradingSimulation.simulation_id)
                .offset(offset)
                .limit(PAGE_SIZE)
            ).all()
        )
        data = []
        for r in rows:
            data.append({
                "simulation_id": str(r.simulation_id),
                "entity_id": r.entity_id or "",
                "entity_name": r.entity.entity_name if r.entity else None,
                "horizon": r.horizon or "",
                "decision": r.decision or "",
                "expected_return_pct": r.expected_return_pct,
                "actual_return_pct": r.actual_return_pct,
                "risk_score": f"{r.risk_score:.2f}" if r.risk_score is not None else "",
                "created_at": local_time(r.created_at).strftime("%Y-%m-%d %H:%M") if r.created_at else "",
            })
        return data, total


def _delete_simulation(sim_id: str) -> int:
    _invalidate_db_stats()
    try:
        with Session(_engine) as db:
            n = db.execute(text(
                "DELETE FROM trading_simulations WHERE simulation_id = :id"
            ), {"id": sim_id}).rowcount
            db.commit()
        return n
    except Exception:
        logger.exception("Could not delete the simulation")
        return 0


def _delete_news_cascade(news_id: str, also_delete_predictions: bool) -> tuple[int, int]:
    """Delete a news article and all related records. Returns (news_deleted, predictions_deleted)."""
    _invalidate_db_stats()
    pred_count = 0
    try:
        with Session(_engine) as db:
            if also_delete_predictions:
                pred_ids = db.execute(text(
                    "SELECT prediction_id FROM predictions WHERE related_news_ids @> CAST(:arr AS jsonb)"
                ), {"arr": json.dumps([news_id])}).fetchall()
                pred_ids = [str(row[0]) for row in pred_ids]
                if pred_ids:
                    db.execute(text(
                        "DELETE FROM trading_simulations WHERE prediction_id = ANY(:ids)"
                    ), {"ids": pred_ids})
                    db.execute(text(
                        "DELETE FROM prediction_outcomes WHERE prediction_id = ANY(:ids)"
                    ), {"ids": pred_ids})
                    db.execute(text(
                        "DELETE FROM predictions WHERE prediction_id = ANY(:ids)"
                    ), {"ids": pred_ids})
                    pred_count = len(pred_ids)
            deleted, _ = delete_news(db, RawNews.news_id == news_id)
            db.commit()
        return deleted, pred_count
    except Exception:
        logger.exception("Could not delete the article")
        return 0, 0


def _delete_prediction(pred_id: str) -> int:
    _invalidate_db_stats()
    try:
        with Session(_engine) as db:
            db.execute(text(
                "DELETE FROM trading_simulations WHERE prediction_id = :id"
            ), {"id": pred_id})
            db.execute(text(
                "DELETE FROM prediction_outcomes WHERE prediction_id = :id"
            ), {"id": pred_id})
            n = db.execute(text(
                "DELETE FROM predictions WHERE prediction_id = :id"
            ), {"id": pred_id}).rowcount
            db.commit()
        return n
    except Exception:
        logger.exception("Could not delete the prediction")
        return 0
