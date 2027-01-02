"""Databases Tab - Database management, export/import, and history."""

import base64
import json
import logging
import re
import socket
from datetime import UTC, date, datetime, time
from io import StringIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from typing import Any
from uuid import UUID

import dash
import dash_bootstrap_components as dbc
from dash import Input, Output, State, dcc, html
from sqlalchemy import delete, func, inspect, select, text
from sqlalchemy.orm import Session, joinedload

from src.config.settings import VERSION
from src.gui.access import MAX_IMPORT_BYTES
from src.gui.helpers.record_browser import (
    delete_modal,
    delete_result,
    register_record_browser,
)
from src.gui.utils.company_logos import company_label
from src.gui.utils.icons import icon, icon_text
from src.gui.utils.options import EXPORT_TIMERANGE_OPTIONS
from src.gui.utils.price_format import percent_change
from src.gui.utils.ticks import require_active_tab
from src.models.analysis import (
    FactVerification,
    ImpactScore,
    MarketRegime,
    SignalDecayModel,
    SurpriseScore,
)
from src.models.chart_overlays import ChartOverlay
from src.models.data_quality import DataQualityScore
from src.models.database import engine as _engine
from src.models.entities import Entity, EntityRelationship, NewsEntityMapping
from src.models.news_fingerprint import NewsFingerprint
from src.models.predictions import BacktestResult, MarketData, Prediction, PredictionOutcome
from src.models.processed_news import ProcessedNews
from src.models.raw_news import RawNews
from src.models.trading_simulation import TradingSimulation
from src.services.news_records import delete_news, processing_state
from src.utils.cache import cached_query

logger = logging.getLogger(__name__)

# ── constants ────────────────────────────────────────────────────────────────
HISTORY_FILE = Path(__file__).resolve().parents[3] / "data" / "db_history.json"
_HISTORY_LOCK = Lock()
EXPORT_FORMAT = "TradeMeUp-DB-Export"
EXPORT_FORMAT_VERSION = "1.0"
PAGE_SIZE = 20

# Table stats are a COUNT(*) per table; cache them briefly so tab switches do
# not re-run the whole set. The refresh button invalidates the entry.
DB_STATS_TTL = 10

# Security limits
_MAX_ROWS_PER_TABLE = 500_000
_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I
)

# FK-safe insertion order (parents before children)
_TABLE_ORDER_EXPORT = [
    "raw_news", "news_fingerprints", "entities",
    "market_regimes", "backtest_results", "market_data", "chart_overlays",
    "processed_news", "data_quality_scores",
    "news_entity_mapping", "entity_relationships",
    "impact_scores", "surprise_scores", "fact_verifications", "signal_decay_models",
    "predictions", "prediction_outcomes", "trading_simulations",
]

_MODEL_MAP = {
    "raw_news": RawNews,
    "news_fingerprints": NewsFingerprint,
    "entities": Entity,
    "market_regimes": MarketRegime,
    "backtest_results": BacktestResult,
    "market_data": MarketData,
    "chart_overlays": ChartOverlay,
    "processed_news": ProcessedNews,
    "data_quality_scores": DataQualityScore,
    "news_entity_mapping": NewsEntityMapping,
    "entity_relationships": EntityRelationship,
    "impact_scores": ImpactScore,
    "surprise_scores": SurpriseScore,
    "fact_verifications": FactVerification,
    "signal_decay_models": SignalDecayModel,
    "predictions": Prediction,
    "prediction_outcomes": PredictionOutcome,
    "trading_simulations": TradingSimulation,
}


# Per-model column whitelist — built once at import time, prevents mass-assignment
_MODEL_COLUMNS: dict[str, frozenset] = {
    tbl: frozenset(c.name for c in model.__table__.columns)
    for tbl, model in _MODEL_MAP.items()
}

# Column name -> mapped attribute name. They differ for the "metadata" columns,
# which are mapped as metadata_ because Model.metadata is SQLAlchemy's MetaData.
_COLUMN_ATTRS: dict[str, dict[str, str]] = {
    tbl: {attr.columns[0].name: attr.key for attr in inspect(model).column_attrs}
    for tbl, model in _MODEL_MAP.items()
}

# ── JSON helpers ──────────────────────────────────────────────────────────────
class _DBEncoder(json.JSONEncoder):
    def default(self, obj: Any) -> Any:
        if isinstance(obj, datetime):
            return obj.isoformat()
        if isinstance(obj, UUID):
            return str(obj)
        if isinstance(obj, bytes):
            return base64.b64encode(obj).decode()
        return super().default(obj)


def _serialize_row(row) -> dict:
    result = {}
    for attr in inspect(row).mapper.column_attrs:
        col = attr.columns[0]
        val = getattr(row, attr.key)
        if isinstance(val, UUID):
            val = str(val)
        elif isinstance(val, datetime):
            val = val.isoformat()
        result[col.name] = val
    return result


# ── history file helpers ──────────────────────────────────────────────────────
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


# ── database query helpers ────────────────────────────────────────────────────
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
        return {"_error": str(e)}


def _invalidate_db_stats() -> None:
    """Drop the cached table stats after anything writes to the database."""
    try:
        _query_db_stats.cache_invalidate()
    except Exception as e:  # never let a cache problem break a delete/import
        logger.debug(f"Could not invalidate db stats cache: {e}")


def _get_news_page(page: int) -> tuple[list, int]:
    offset = page * PAGE_SIZE
    try:
        with Session(_engine) as db:
            total = db.scalar(select(func.count()).select_from(RawNews)) or 0
            rows = (
                db.scalars(
                    select(RawNews)
                    .order_by(RawNews.published_at.desc())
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
            pred_counts = {}
            if news_ids:
                for nid in news_ids:
                    count = db.execute(text(
                        "SELECT COUNT(*) FROM predictions WHERE related_news_ids @> CAST(:arr AS jsonb)"
                    ), {"arr": json.dumps([nid])}).scalar()
                    pred_counts[nid] = count or 0
            data = []
            for r in rows:
                nid = str(r.news_id)
                data.append({
                    "news_id": nid,
                    "title": r.title or "",
                    "source": r.source or "",
                    "published_at": r.published_at.strftime("%Y-%m-%d %H:%M") if r.published_at else "",
                    "state": states.get(nid, "waiting"),
                    "predictions": pred_counts.get(nid, 0),
                })
            return data, total
    except Exception:
        return [], 0


def _get_predictions_page(page: int) -> tuple[list, int]:
    offset = page * PAGE_SIZE
    try:
        with Session(_engine) as db:
            total = db.scalar(select(func.count()).select_from(Prediction)) or 0
            rows = (
                db.scalars(
                    select(Prediction).options(joinedload(Prediction.entity))
                    .order_by(Prediction.created_at.desc())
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
                    "created_at": r.created_at.strftime("%Y-%m-%d %H:%M") if r.created_at else "",
                    "news_count": news_count,
                })
            return data, total
    except Exception:
        return [], 0


def _get_simulations_page(page: int) -> tuple[list, int]:
    offset = page * PAGE_SIZE
    try:
        with Session(_engine) as db:
            total = db.scalar(select(func.count()).select_from(TradingSimulation)) or 0
            rows = (
                db.scalars(
                    select(TradingSimulation).options(joinedload(TradingSimulation.entity))
                    .order_by(TradingSimulation.created_at.desc())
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
                    "created_at": r.created_at.strftime("%Y-%m-%d %H:%M") if r.created_at else "",
                })
            return data, total
    except Exception:
        return [], 0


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
        return 0


# ── export / import ───────────────────────────────────────────────────────────
_DATE_COLS = {
    "raw_news": "created_at", "news_fingerprints": "first_seen_at",
    "processed_news": "processing_timestamp",
    "predictions": "created_at", "prediction_outcomes": "created_at",
    "trading_simulations": "created_at", "impact_scores": "created_at",
    "surprise_scores": "created_at", "fact_verifications": "verified_at",
    "signal_decay_models": "created_at", "data_quality_scores": "created_at",
    "news_entity_mapping": "created_at", "entity_relationships": "created_at",
    "entities": "created_at", "market_regimes": "created_at",
    "market_data": "timestamp",
    "backtest_results": "created_at", "chart_overlays": "created_at",
}


def _cutoff_from_range(timerange: str, custom_start: str | None, custom_end: str | None):
    """Return (start_dt, end_dt) or (None, None) for all-time."""
    from datetime import timedelta
    now = datetime.now(UTC)
    _map = {"1d": 1, "7d": 7, "30d": 30, "90d": 90}
    if timerange == "all":
        return None, None
    if isinstance(timerange, str) and timerange in _map:
        return now - timedelta(days=_map[timerange]), now
    if timerange == "custom" and custom_start:
        try:
            first = date.fromisoformat(custom_start[:10])
            last = date.fromisoformat(custom_end[:10]) if custom_end else now.date()
            if first > last:
                first, last = last, first
            # The last day belongs to the range
            return (datetime.combine(first, time.min, tzinfo=UTC),
                    datetime.combine(last, time.max, tzinfo=UTC))
        except (ValueError, TypeError) as exc:
            raise ValueError("Invalid custom date range.") from exc
    raise ValueError("Select a valid date range and a start date for custom ranges.")


def _export_db(selected_tables: list,
               timerange: str = "all",
               custom_start: str | None = None,
               custom_end: str | None = None) -> tuple[str, dict[str, int]]:
    if not isinstance(selected_tables, list) or not selected_tables or any(
        not isinstance(table, str) or table not in _TABLE_ORDER_EXPORT for table in selected_tables
    ):
        raise ValueError("Select one or more valid tables to export.")

    start_dt, end_dt = _cutoff_from_range(timerange, custom_start, custom_end)
    metadata = {
        "format": EXPORT_FORMAT,
        "format_version": EXPORT_FORMAT_VERSION,
        "app_version": VERSION,
        "exported_at": datetime.now(UTC).isoformat(),
        "hostname": socket.gethostname(),
        "import_history": _load_history(),
    }
    stats: dict[str, int] = {}
    encoder = _DBEncoder(ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    with StringIO() as output:
        def write(chunk: str) -> None:
            # The encoder emits ASCII, so character counts are also byte counts.
            if output.tell() + len(chunk) > MAX_IMPORT_BYTES:
                raise ValueError("Export exceeds the import size limit. Select fewer tables or a shorter date range.")
            output.write(chunk)

        write(encoder.encode(metadata)[:-1])
        write(',"data":{')
        with Session(_engine) as db:
            if db.bind.dialect.name == "postgresql":
                db.connection(execution_options={"isolation_level": "REPEATABLE READ", "postgresql_readonly": True})
            for table in _TABLE_ORDER_EXPORT:
                if table not in selected_tables:
                    continue
                if stats:
                    write(",")
                write(encoder.encode(table) + ":[")
                model = _MODEL_MAP[table]
                stmt = select(model)
                date_col_name = _DATE_COLS.get(table)
                if start_dt and date_col_name and hasattr(model, date_col_name):
                    date_col = getattr(model, date_col_name)
                    stmt = stmt.where(date_col >= start_dt, date_col <= end_dt)
                count = 0
                with db.scalars(stmt.execution_options(yield_per=100)) as rows:
                    for row in rows:
                        if count >= _MAX_ROWS_PER_TABLE:
                            raise ValueError(f"Export of {table} exceeds the import row limit. Select a shorter date range.")
                        if count:
                            write(",")
                        for chunk in encoder.iterencode(_serialize_row(row)):
                            write(chunk)
                        count += 1
                stats[table] = count
                write("]")
        write('},"export_stats":')
        write(encoder.encode(stats))
        write("}")
        content = output.getvalue()

    _record_event("export", stats, notes=f"tables: {', '.join(stats)}")
    return content, stats


def _parse_import_file(content_b64: str) -> tuple[dict | None, str | None]:
    """Returns (parsed_obj, error_message). Exactly one is None."""
    if not isinstance(content_b64, str):
        return None, "Select a .tmu export file."
    try:
        if "," in content_b64:
            content_b64 = content_b64.split(",", 1)[1]

        # Size guard before decoding
        exceeds_limit = f"File exceeds the {MAX_IMPORT_BYTES // (1024*1024)} MiB import limit."
        if len(content_b64) > ((MAX_IMPORT_BYTES + 2) // 3) * 4:
            return None, exceeds_limit

        raw = base64.b64decode(content_b64, validate=True)

        if len(raw) > MAX_IMPORT_BYTES:
            return None, exceeds_limit

        obj = json.loads(raw.decode("utf-8"))

        return _validate_import(obj)
    except (UnicodeDecodeError, base64.binascii.Error):
        return None, "File could not be decoded. Is it a valid .tmu export?"
    except json.JSONDecodeError:
        return None, "File is not valid JSON."
    except Exception:
        return None, "Unexpected error while reading the file."


def _validate_import(obj: object) -> tuple[dict | None, str | None]:
    if not isinstance(obj, dict):
        return None, "Invalid file: top-level structure must be a JSON object."
    if obj.get("format") != EXPORT_FORMAT:
        return None, "Invalid file: not a TradeMeUp export (.tmu)."
    if obj.get("format_version") != EXPORT_FORMAT_VERSION:
        return None, (
            f"Unsupported format version '{obj.get('format_version')}'. "
            f"Expected '{EXPORT_FORMAT_VERSION}'."
        )

    data = obj.get("data")
    if not isinstance(data, dict):
        return None, "Invalid file: 'data' section missing or malformed."

    # Validate per-table structure
    for tbl, rows in data.items():
        if tbl not in _MODEL_MAP:
            # Unknown table — skip silently (forward-compat)
            continue
        if not isinstance(rows, list):
            return None, f"Invalid file: table '{tbl}' must be a list."
        if len(rows) > _MAX_ROWS_PER_TABLE:
            return None, (
                f"Table '{tbl}' contains {len(rows):,} rows which exceeds the "
                f"per-table limit of {_MAX_ROWS_PER_TABLE:,}."
            )
        for i, row in enumerate(rows):
            if not isinstance(row, dict):
                return None, f"Invalid file: row {i} in '{tbl}' is not a JSON object."

    return obj, None

def _sanitise_str(val: Any, max_len: int = 200) -> str:
    """Return a safe printable string, truncated to max_len."""
    return str(val)[:max_len].encode("ascii", errors="replace").decode("ascii")


def _coerce_row(row_dict: dict, tbl: str) -> dict:
    """
    Return a copy of row_dict with:
    - only columns that belong to the model (prevents mass-assignment)
    - values type-coerced to match column types
    """
    from sqlalchemy import Boolean, DateTime, Float, Integer, String, Text
    from sqlalchemy.dialects.postgresql import JSONB

    model = _MODEL_MAP[tbl]
    valid_cols = _MODEL_COLUMNS[tbl]
    col_types = {c.name: type(c.type) for c in model.__table__.columns}
    result = {}
    for key, val in row_dict.items():
        if key not in valid_cols:
            continue                            # drop unknown keys
        if val is None:
            result[key] = None
            continue
        col_type = col_types.get(key)
        try:
            if col_type in (Float,):
                result[key] = float(val)
            elif col_type in (Integer,):
                result[key] = int(val)
            elif col_type in (Boolean,):
                if isinstance(val, bool):
                    result[key] = val
                elif str(val).strip().lower() in ("true", "1", "false", "0"):
                    result[key] = str(val).strip().lower() in ("true", "1")
                else:
                    raise ValueError("Invalid boolean")
            elif col_type in (String, Text):
                result[key] = str(val)
            elif col_type in (DateTime,):
                if isinstance(val, str):
                    dt = datetime.fromisoformat(val)
                    result[key] = dt if dt.tzinfo else dt.replace(tzinfo=UTC)
                else:
                    result[key] = val
            elif col_type is JSONB:
                # Must be a JSON-serialisable type
                if not isinstance(val, (dict, list, str, int, float, bool, type(None))):
                    result[key] = None
                else:
                    result[key] = val
            else:
                result[key] = val
        except (ValueError, TypeError, OverflowError) as exc:
            raise ValueError(f"Invalid value for {tbl}.{key}.") from exc
    return result


def _execute_import(obj: dict, mode: str,
                    timerange: str = "all",
                    custom_start: str | None = None,
                    custom_end: str | None = None) -> dict:
    """mode: 'merge' or 'replace'. Returns result stats dict."""
    obj, error = _validate_import(obj)
    if error is not None:
        return {"results": {}, "errors": [error]}
    data = obj["data"]

    results: dict[str, int] = {}
    errors: list[str] = []
    try:
        start_dt, end_dt = _cutoff_from_range(timerange, custom_start, custom_end)
    except ValueError as exc:
        return {"results": {}, "errors": [str(exc)]}

    def _in_window(row_dict: dict, tbl: str) -> bool:
        if not start_dt:
            return True
        col = _DATE_COLS.get(tbl)
        if not col:
            return True
        try:
            val = row_dict.get(col)
            if isinstance(val, str):
                dt = datetime.fromisoformat(val)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=UTC)
            else:
                dt = val
            return start_dt <= dt <= end_dt
        except (TypeError, ValueError):
            return False

    if mode not in ("merge", "replace"):
        return {"results": {}, "errors": ["Invalid import mode."]}

    tables = [table for table in _TABLE_ORDER_EXPORT if table in data and table in _MODEL_MAP]

    def _instance(row: dict, table: str):
        attrs = _COLUMN_ATTRS[table]
        return _MODEL_MAP[table](**{attrs[key]: value for key, value in _coerce_row(row, table).items()})

    if mode == "replace":
        if timerange != "all":
            return {"results": {}, "errors": ["Replace mode requires the full date range."]}
        try:
            with Session(_engine) as db, db.begin():
                if "raw_news" in data and "news_fingerprints" not in data:
                    # Exported before fingerprints existed: the current ones
                    # would block articles that the restored data lacks
                    db.execute(delete(NewsFingerprint))
                for table in reversed(tables):
                    db.execute(delete(_MODEL_MAP[table]))
                for table in tables:
                    for row in data[table]:
                        db.add(_instance(row, table))
                        db.flush()
                    results[table] = len(data[table])
        except Exception as exc:
            logger.warning("Database replacement failed (%s)", type(exc).__name__)
            return {"results": {}, "errors": ["Replacement failed. All changes were rolled back."]}
    else:
        for table in tables:
            inserted = skipped = 0
            for row in data[table]:
                if not _in_window(row, table):
                    continue
                try:
                    with Session(_engine) as db:
                        instance = _instance(row, table)
                        # Existing rows win: the file may be older than they are
                        key = inspect(_MODEL_MAP[table]).primary_key_from_instance(instance)
                        if None not in key and db.get(_MODEL_MAP[table], tuple(key)) is not None:
                            continue
                        db.add(instance)
                        db.commit()
                        inserted += 1
                except Exception:
                    skipped += 1
            results[table] = inserted
            if skipped:
                errors.append(f"{table}: {skipped} row(s) skipped due to constraint violations.")

    _invalidate_db_stats()
    # Sanitise file metadata before writing to local history
    filter_note = "" if timerange == "all" else f", filter={timerange}"
    safe_host = _sanitise_str(obj.get("hostname", "unknown"), 64)
    safe_ts   = _sanitise_str(obj.get("exported_at", "unknown"), 32)
    recorded = _record_event(
        "import",
        results,
        notes=f"mode={mode}{filter_note}, from={safe_host}, exported={safe_ts}",
        source_file=safe_host,
    )
    if not recorded:
        errors.append("Import history could not be saved.")
    return {"results": results, "errors": errors}


# ── layout helpers ────────────────────────────────────────────────────────────
def _stat_card(title: str, value: Any) -> html.Div:
    text = f"{value:,}" if isinstance(value, int) else str(value)
    return html.Div([html.Span(title), html.Strong(text)], className="kv-row")


# ── record browser rows ───────────────────────────────────────────────────────
def _news_cells(r: dict) -> list[html.Td]:
    return [
        html.Td(r["title"], title=r["title"], className="small cell-fill"),
        html.Td(r["source"], className="small text-nowrap"),
        html.Td(r["published_at"], className="small text-muted text-nowrap"),
        html.Td(r["state"].capitalize(),
                className="small " + ("text-success" if r["state"] == "analyzed" else "text-muted")),
        html.Td(str(r["predictions"]),
                className="text-warning" if r["predictions"] else "text-muted"),
    ]


def _news_delete_body(news_id: str) -> html.Div:
    return html.Div([
        html.P(f"Article ID: {news_id[:18]}…", className="text-muted small"),
        html.P("This will permanently delete the article and all directly related records "
               "(processed data, entity mappings, impact scores, etc.). It is not fetched again.",
               className="small"),
    ])


def _entity_cell(r: dict) -> html.Td:
    return html.Td([company_label(r["entity_id"], r["entity_name"]),
                    html.Small(r["entity_id"], className="text-muted ms-2")], className="small fw-semibold")


def _prediction_cells(r: dict) -> list[html.Td]:
    return [
        html.Td(r["prediction_id"][:18] + "…", className="small text-muted font-monospace"),
        _entity_cell(r),
        html.Td(r["horizon"], className="small"),
        html.Td(r["confidence"], className="small"),
        html.Td(str(r["news_count"]), className="small text-muted"),
        html.Td(r["created_at"], className="small text-muted"),
    ]


def _simulation_cells(r: dict) -> list[html.Td]:
    decision_color = {"buy": "success", "sell": "danger", "hold": "secondary"}
    return [
        html.Td(r["simulation_id"][:12] + "…", className="small text-muted font-monospace"),
        _entity_cell(r),
        html.Td(r["horizon"], className="small"),
        html.Td(dbc.Badge(r["decision"], color=decision_color.get(r["decision"], "secondary"))),
        *(html.Td(text, className=f"small {color}")
          for text, color in map(percent_change, (r["expected_return_pct"], r["actual_return_pct"]))),
        html.Td(r["risk_score"], className="small"),
        html.Td(r["created_at"], className="small text-muted"),
    ]


# ── create_layout ─────────────────────────────────────────────────────────────
def create_layout() -> dbc.Container:
    return dbc.Container([
        dbc.Card([
            dbc.CardHeader([
                html.H5(icon_text("database", "Table Overview")),
                dbc.Button(icon_text("refresh-cw", "Refresh Stats"), id="db-refresh-stats",
                           color="secondary", outline=True, size="sm"),
            ]),
            # Populated by callback
            dbc.CardBody(html.Div(id="db-stats-row", className="load-area")),
        ], className="mb-3"),

        # Main sub-tabs
        dbc.Tabs([
            # ── Browse ────────────────────────────────────────────────────────
            dbc.Tab(label="Browse", tab_class_name="nav-icon icon-search", tab_id="db-tab-browse", children=[
                dbc.Card(className="mt-3", children=[
                    dbc.Tabs([
                        # News browser
                        dbc.Tab(label="News", tab_class_name="nav-icon icon-newspaper", tab_id="db-browse-news", children=[
                            dbc.CardBody(className="py-2", children=[
                                html.Div(id="db-news-table-container", className="load-area"),
                                html.Div(id="db-news-page-controls"),
                                # Delete modal trigger
                                html.Div(id="db-news-delete-status", className="mt-2"),
                            ])
                        ]),
                        # Predictions browser
                        dbc.Tab(label="Predictions", tab_class_name="nav-icon icon-target", tab_id="db-browse-preds", children=[
                            dbc.CardBody(className="py-2", children=[
                                html.Div(id="db-pred-table-container", className="load-area"),
                                html.Div(id="db-pred-page-controls"),
                                html.Div(id="db-pred-delete-status", className="mt-2"),
                            ])
                        ]),
                        # Simulations browser
                        dbc.Tab(label="Simulations", tab_class_name="nav-icon icon-flask-conical", tab_id="db-browse-sims", children=[
                            dbc.CardBody(className="py-2", children=[
                                html.Div(id="db-sim-table-container", className="load-area"),
                                html.Div(id="db-sim-page-controls"),
                                html.Div(id="db-sim-delete-status", className="mt-2"),
                            ])
                        ]),
                    ], id="db-browse-subtabs", active_tab="db-browse-news", className="card-tabs"),
                ])
            ]),

            # ── Export ────────────────────────────────────────────────────────
            dbc.Tab(label="Export", tab_class_name="nav-icon icon-upload", tab_id="db-tab-export", children=[
                html.Div(className="pt-3", children=[
                    dbc.Row([
                        dbc.Col([
                            dbc.Card([
                                dbc.CardHeader(html.H6("Export Database to .tmu File", className="mb-0 fw-semibold")),
                                dbc.CardBody([
                                    html.P(
                                        "Select which tables to include in the export. "
                                        "The file will contain all records along with the local import/export history.",
                                        className="text-muted small mb-3"
                                    ),
                                    # Time window
                                    dbc.Label("Time Window", className="fw-semibold small"),
                                    dbc.Row([
                                        dbc.Col([
                                            dcc.Dropdown(
                                                id="db-export-timerange",
                                                options=EXPORT_TIMERANGE_OPTIONS,
                                                value="all",
                                                clearable=False,
                                                className="mb-2",
                                            )
                                        ], md=6),
                                        dbc.Col([
                                            html.Div(id="db-export-custom-dates-wrap", children=[
                                                dcc.DatePickerRange(
                                                    id="db-export-custom-dates",
                                                    display_format="YYYY-MM-DD",
                                                    start_date=None,
                                                    end_date=None,
                                                )
                                            ], style={"display": "none"}),
                                        ], md=6),
                                    ], className="mb-3"),
                                    html.Hr(className="my-3"),
                                    dbc.Label("Tables to export", className="fw-semibold small"),
                                    dcc.Checklist(
                                        id="db-export-tables",
                                        options=[{"label": f" {t}", "value": t} for t in _TABLE_ORDER_EXPORT],
                                        value=_TABLE_ORDER_EXPORT,
                                        className="check-columns mb-3 small",
                                    ),
                                    dbc.Row([
                                        dbc.Col(
                                            dbc.Button("Select All", id="db-export-select-all",
                                                       size="sm", color="secondary", outline=True),
                                            width="auto"
                                        ),
                                        dbc.Col(
                                            dbc.Button("Clear All", id="db-export-clear-all",
                                                       size="sm", color="secondary", outline=True),
                                            width="auto"
                                        ),
                                    ], className="mb-4"),
                                    dbc.Alert(
                                        "The export embeds the full local history so any system that imports "
                                        "this file will see when and where it was originally created.",
                                        color="info", className="small mb-4"
                                    ),
                                    dbc.Button(icon_text("download", "Export to .tmu"), id="db-export-btn",
                                               color="primary"),
                                    html.Div(id="db-export-status", className="mt-3"),
                                    dcc.Download(id="db-export-download"),
                                ])
                            ], className="mb-3")
                        ], md=8)
                    ])
                ])
            ]),

            # ── Import ────────────────────────────────────────────────────────
            dbc.Tab(label="Import", tab_class_name="nav-icon icon-download", tab_id="db-tab-import", children=[
                html.Div(className="pt-3", children=[
                    dbc.Row([
                        dbc.Col([
                            dbc.Card([
                                dbc.CardHeader(html.H6("Import from .tmu File", className="mb-0 fw-semibold")),
                                dbc.CardBody([
                                    dcc.Upload(
                                        id="db-import-upload",
                                        children=html.Div([
                                            icon("upload", "me-2"),
                                            html.Span("Drag & drop a .tmu file here, or "),
                                            html.A("click to browse", className="text-primary"),
                                        ]),
                                        accept=".tmu,.json",
                                        max_size=MAX_IMPORT_BYTES,
                                        className="upload-zone mb-3",
                                    ),
                                    # Preview area
                                    html.Div(id="db-import-preview"),
                                    # Mode selector
                                    html.Div(id="db-import-mode-section", style={"display": "none"}, children=[
                                        html.Hr(),
                                        dbc.Label("Time Filter (optional)", className="fw-semibold small"),
                                        html.P("Only import records within this date range. Leave as 'All data' to import everything.",
                                               className="text-muted small mb-2"),
                                        dbc.Row([
                                            dbc.Col([
                                                dcc.Dropdown(
                                                    id="db-import-timerange",
                                                    options=EXPORT_TIMERANGE_OPTIONS,
                                                    value="all",
                                                    clearable=False,
                                                    className="mb-2",
                                                )
                                            ], md=6),
                                            dbc.Col([
                                                html.Div(id="db-import-custom-dates-wrap", children=[
                                                    dcc.DatePickerRange(
                                                        id="db-import-custom-dates",
                                                        display_format="YYYY-MM-DD",
                                                    )
                                                ], style={"display": "none"}),
                                            ], md=6),
                                        ], className="mb-3"),
                                        html.Hr(),
                                        dbc.Label("Import Mode", className="fw-semibold small"),
                                        dbc.RadioItems(
                                            id="db-import-mode",
                                            options=[
                                                {"label": " Merge — add new records, skip duplicates (safe)",
                                                 "value": "merge"},
                                                {"label": " Replace — clear selected tables first, then insert all records (destructive!)",
                                                 "value": "replace"},
                                            ],
                                            value="merge",
                                            className="mb-3 small",
                                        ),
                                        dbc.Alert(
                                            "Replace mode requires the full date range. A successful import permanently "
                                            "replaces existing records in the imported tables.",
                                            id="db-import-replace-warning",
                                            color="warning",
                                            style={"display": "none"},
                                            className="small mb-3",
                                        ),
                                        dbc.Button(icon_text("check", "Confirm Import"), id="db-import-confirm-btn",
                                                   color="success"),
                                        html.Div(id="db-import-result", className="mt-3"),
                                    ]),
                                ])
                            ], className="mb-3")
                        ], md=8)
                    ])
                ])
            ]),

            # ── History ───────────────────────────────────────────────────────
            dbc.Tab(label="History", tab_class_name="nav-icon icon-history", tab_id="db-tab-history", children=[
                html.Div(className="pt-3", children=[
                    dbc.Row([
                        dbc.Col([
                            dbc.Card([
                                dbc.CardHeader([
                                    dbc.Row([
                                        dbc.Col(html.H6("Import / Export History", className="mb-0 fw-semibold")),
                                        dbc.Col(
                                            dbc.Button(icon_text("refresh-cw", "Refresh"), id="db-history-refresh",
                                                       size="sm", color="secondary", outline=True),
                                            width="auto"
                                        ),
                                        dbc.Col(
                                            dbc.Button(icon_text("trash-2", "Clear History"), id="db-history-clear-btn",
                                                       size="sm", color="danger", outline=True),
                                            width="auto"
                                        ),
                                    ], align="center")
                                ]),
                                dbc.CardBody([
                                    html.Div(id="db-history-table"),
                                    html.Div(id="db-history-clear-status", className="mt-2"),
                                ])
                            ], className="mb-3")
                        ], width=12)
                    ])
                ])
            ]),
        ], id="db-main-tabs", active_tab="db-tab-browse"),

        # Shared state
        dcc.Store(id="db-news-page", data=0),
        dcc.Store(id="db-pred-page", data=0),
        dcc.Store(id="db-sim-page", data=0),
        dcc.Store(id="db-import-parsed", data=None),
        dcc.Store(id="db-delete-news-id", data=None),
        dcc.Store(id="db-delete-pred-id", data=None),
        dcc.Store(id="db-delete-sim-id", data=None),

        # Delete confirmation modals
        delete_modal("news", "Delete News Article", [
            html.Hr(),
            dbc.Switch(
                id="db-news-delete-also-preds",
                label="Also delete all predictions linked to this article",
                value=True,
                className="mt-2"
            ),
        ]),
        delete_modal("pred", "Delete Prediction", [
            html.P("This will also remove any associated outcomes and simulations.",
                   className="text-warning small mt-2"),
        ]),
        delete_modal("sim", "Delete Simulation"),

    ], fluid=True)


# ── register_callbacks ────────────────────────────────────────────────────────
def register_callbacks(app) -> None:

    # ── stats refresh ─────────────────────────────────────────────────────────
    @app.callback(
        Output("db-stats-row", "children"),
        [Input("tabs", "active_tab"), Input("db-refresh-stats", "n_clicks")],
        prevent_initial_call=True,
    )
    def _refresh_stats(active_tab, _n):
        require_active_tab(active_tab, "databases")
        # An explicit refresh click must re-query, not re-serve the cache.
        if dash.callback_context.triggered_id == "db-refresh-stats":
            _query_db_stats.cache_invalidate()

        stats = _get_db_stats()
        if "_error" in stats:
            return dbc.Alert(f"DB error: {stats['_error']}", color="danger")
        cards = [
            _stat_card("Raw News", stats.get("raw_news", 0)),
            _stat_card("Processed News", stats.get("processed_news", 0)),
            _stat_card("Predictions", stats.get("predictions", 0)),
            _stat_card("Simulations", stats.get("trading_simulations", 0)),
            _stat_card("Entities", stats.get("entities", 0)),
            _stat_card("Entity Relations", stats.get("entity_relationships", 0)),
            _stat_card("News–Entity Maps", stats.get("news_entity_mapping", 0)),
            _stat_card("Impact Scores", stats.get("impact_scores", 0)),
            _stat_card("Surprise Scores", stats.get("surprise_scores", 0)),
            _stat_card("Outcomes", stats.get("prediction_outcomes", 0)),
            _stat_card("Market Regimes", stats.get("market_regimes", 0)),
            _stat_card("Chart Overlays", stats.get("chart_overlays", 0)),
            _stat_card("Backtest Results", stats.get("backtest_results", 0)),
            _stat_card("Market Data", stats.get("market_data", 0)),
            _stat_card("Fact Verif.", stats.get("fact_verifications", 0)),
            _stat_card("DB Size", stats.get("_db_size", "N/A")),
        ]
        return html.Div(cards, className="kv-grid")

    # ── news browser ──────────────────────────────────────────────────────────
    register_record_browser(
        app, "news",
        fetch_page=_get_news_page,
        page_size=PAGE_SIZE,
        headers=["Title", "Source", "Published", "Status", "Predictions"],
        row_cells=_news_cells,
        id_field="news_id",
        empty_text="No news articles found.",
        delete_body=_news_delete_body,
    )

    @app.callback(
        [Output("db-news-delete-status", "children"),
         Output("db-news-page", "data")],
        Input("db-news-delete-confirm", "n_clicks"),
        [State("db-delete-news-id", "data"),
         State("db-news-delete-also-preds", "value"),
         State("db-news-page", "data")],
        prevent_initial_call=True,
    )
    def _execute_news_delete(n_clicks, news_id, also_preds, page):
        if not n_clicks or not news_id:
            return dash.no_update, dash.no_update
        n, p = _delete_news_cascade(news_id, also_preds)
        msg = None
        if n:
            msg = f"Deleted 1 article and {p} predictions." if p else "Deleted 1 article."
        return delete_result(msg, page)

    # ── predictions browser ───────────────────────────────────────────────────
    register_record_browser(
        app, "pred",
        fetch_page=_get_predictions_page,
        page_size=PAGE_SIZE,
        headers=["Prediction ID", "Entity", "Horizon", "Confidence", "News", "Created"],
        row_cells=_prediction_cells,
        id_field="prediction_id",
        empty_text="No predictions found.",
        delete_body=lambda pred_id: html.P(f"Prediction ID: {pred_id[:36]}", className="text-muted small"),
    )

    @app.callback(
        [Output("db-pred-delete-status", "children"),
         Output("db-pred-page", "data")],
        Input("db-pred-delete-confirm", "n_clicks"),
        [State("db-delete-pred-id", "data"), State("db-pred-page", "data")],
        prevent_initial_call=True,
    )
    def _execute_pred_delete(n_clicks, pred_id, page):
        if not n_clicks or not pred_id:
            return dash.no_update, dash.no_update
        n = _delete_prediction(pred_id)
        return delete_result("Prediction deleted." if n else None, page)

    # ── simulations browser ───────────────────────────────────────────────────
    register_record_browser(
        app, "sim",
        fetch_page=_get_simulations_page,
        page_size=PAGE_SIZE,
        headers=["ID", "Entity", "Horizon", "Decision", "Expected", "Actual", "Risk", "Created"],
        row_cells=_simulation_cells,
        id_field="simulation_id",
        empty_text="No simulations found.",
        delete_body=lambda sim_id: html.P(f"Simulation ID: {sim_id[:36]}", className="text-muted small"),
    )

    @app.callback(
        [Output("db-sim-delete-status", "children"),
         Output("db-sim-page", "data")],
        Input("db-sim-delete-confirm", "n_clicks"),
        [State("db-delete-sim-id", "data"), State("db-sim-page", "data")],
        prevent_initial_call=True,
    )
    def _execute_sim_delete(n_clicks, sim_id, page):
        if not n_clicks or not sim_id:
            return dash.no_update, dash.no_update
        n = _delete_simulation(sim_id)
        return delete_result("Simulation deleted." if n else None, page)

    # ── export custom date picker visibility ──────────────────────────────────
    @app.callback(
        Output("db-export-custom-dates-wrap", "style"),
        Input("db-export-timerange", "value"),
        prevent_initial_call=True,
    )
    def _toggle_export_dates(val):
        return {"display": "block"} if val == "custom" else {"display": "none"}

    # ── export select/clear all ───────────────────────────────────────────────
    @app.callback(
        Output("db-export-tables", "value"),
        [Input("db-export-select-all", "n_clicks"),
         Input("db-export-clear-all", "n_clicks")],
        prevent_initial_call=True,
    )
    def _toggle_export_tables(sel, clr):
        triggered = dash.callback_context.triggered[0]["prop_id"]
        if "select-all" in triggered:
            return _TABLE_ORDER_EXPORT
        return []

    # ── export download ───────────────────────────────────────────────────────
    @app.callback(
        [Output("db-export-download", "data"),
         Output("db-export-status", "children")],
        Input("db-export-btn", "n_clicks"),
        [State("db-export-tables", "value"),
         State("db-export-timerange", "value"),
         State("db-export-custom-dates", "start_date"),
         State("db-export-custom-dates", "end_date")],
        prevent_initial_call=True,
    )
    def _do_export(n_clicks, selected_tables, timerange, custom_start, custom_end):
        if not n_clicks:
            return dash.no_update, dash.no_update
        if not selected_tables:
            return dash.no_update, dbc.Alert("Select at least one table.", color="warning")
        try:
            content, stats = _export_db(selected_tables, timerange, custom_start, custom_end)
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            suffix = "" if timerange == "all" else f"_{timerange}"
            filename = f"trademeup_export{suffix}_{ts}.tmu"
            total = sum(stats.values())
            status = dbc.Alert(
                f"Export ready: {len(stats)} tables, {total} total records.",
                color="success", dismissable=True
            )
            return dcc.send_string(content, filename), status
        except ValueError as exc:
            return dash.no_update, dbc.Alert(f"Export failed: {exc}", color="danger")
        except Exception as exc:
            logger.warning("Database export failed (%s)", type(exc).__name__)
            return dash.no_update, dbc.Alert("Database export failed.", color="danger")

    # ── import upload + preview ───────────────────────────────────────────────
    @app.callback(
        [Output("db-import-preview", "children"),
         Output("db-import-parsed", "data"),
         Output("db-import-mode-section", "style")],
        Input("db-import-upload", "contents"),
        State("db-import-upload", "filename"),
        prevent_initial_call=True,
    )
    def _handle_upload(contents, filename):
        if not contents:
            return html.Div(), None, {"display": "none"}
        obj, err = _parse_import_file(contents)
        if err:
            return (
                dbc.Alert(err, color="danger"),
                None,
                {"display": "none"},
            )
        stats = {table: len(rows) for table, rows in obj["data"].items() if table in _MODEL_MAP}
        history = obj.get("import_history")
        history = [event for event in history[-100:] if isinstance(event, dict)] if isinstance(history, list) else []
        preview = dbc.Card([
            dbc.CardHeader(html.H6("File Preview", className="mb-0 fw-semibold")),
            dbc.CardBody([
                dbc.Row([
                    dbc.Col([
                        html.P([html.Strong("Exported at: "), _sanitise_str(obj.get("exported_at", "?"), 32)], className="small mb-1"),
                        html.P([html.Strong("Hostname: "), _sanitise_str(obj.get("hostname", "?"), 64)], className="small mb-1"),
                        html.P([html.Strong("App version: "), _sanitise_str(obj.get("app_version", "?"), 32)], className="small mb-1"),
                        html.P([html.Strong("Format version: "), obj.get("format_version", "?")], className="small mb-3"),
                    ]),
                ]),
                html.H6("Records in this file:", className="small fw-semibold mb-2"),
                dbc.Row([
                    dbc.Col(
                        html.Div([
                            html.Span(f"{tbl}: ", className="text-muted small"),
                            html.Span(str(stats.get(tbl, 0)), className="fw-bold small"),
                        ], className="mb-1"),
                        md=4
                    )
                    for tbl in _TABLE_ORDER_EXPORT if tbl in stats
                ]),
                html.Hr() if history else html.Div(),
                html.H6(f"Embedded history ({len(history)} events):", className="small fw-semibold mb-2") if history else html.Div(),
                dbc.Table([
                    html.Thead(html.Tr([html.Th("Date"), html.Th("Type"), html.Th("Host"), html.Th("Notes")])),
                    html.Tbody([
                        html.Tr([
                            html.Td(_sanitise_str(e.get("timestamp", ""), 19), className="small"),
                            html.Td(_sanitise_str(e.get("event_type", ""), 32), className="small"),
                            html.Td(_sanitise_str(e.get("hostname", ""), 64), className="small"),
                            html.Td(_sanitise_str(e.get("notes", ""), 60), className="small text-muted"),
                        ]) for e in history
                    ])
                ], bordered=False, hover=True, size="sm", responsive=True,
                   className="text-light small") if history else html.P("No embedded history.", className="text-muted small"),
            ])
        ], className="rounded-3 border-0 shadow-sm mb-3")

        return preview, obj, {"display": "block"}

    # ── toggle import custom dates ────────────────────────────────────────────
    @app.callback(
        Output("db-import-custom-dates-wrap", "style"),
        Input("db-import-timerange", "value"),
        prevent_initial_call=True,
    )
    def _toggle_import_dates(val):
        return {"display": "block"} if val == "custom" else {"display": "none"}

    # ── toggle replace warning ────────────────────────────────────────────────
    @app.callback(
        Output("db-import-replace-warning", "style"),
        Input("db-import-mode", "value"),
        prevent_initial_call=True,
    )
    def _toggle_replace_warning(mode):
        return {"display": "block"} if mode == "replace" else {"display": "none"}

    # ── execute import ────────────────────────────────────────────────────────
    @app.callback(
        Output("db-import-result", "children"),
        Input("db-import-confirm-btn", "n_clicks"),
        [State("db-import-parsed", "data"),
         State("db-import-mode", "value"),
         State("db-import-timerange", "value"),
         State("db-import-custom-dates", "start_date"),
         State("db-import-custom-dates", "end_date")],
        prevent_initial_call=True,
    )
    def _do_import(n_clicks, parsed, mode, timerange, custom_start, custom_end):
        if not n_clicks or not parsed:
            return dash.no_update
        result = _execute_import(parsed, mode or "merge", timerange or "all", custom_start, custom_end)
        errors = result.get("errors", [])
        results = result.get("results", {})
        total = sum(results.values())
        rows = [
            html.Tr([html.Td(tbl, className="small"), html.Td(str(cnt), className="small fw-bold")])
            for tbl, cnt in results.items()
        ]
        children = [
            dbc.Alert(
                f"{total} new records inserted, existing ones kept." if results and mode != "replace" else f"{total} records inserted." if results else "No records imported.",
                color="success" if results else "warning", dismissable=True
            ),
            dbc.Table([
                html.Thead(html.Tr([html.Th("Table"), html.Th("Inserted")])),
                html.Tbody(rows),
            ], bordered=False, size="sm", responsive=True, className="text-light small mt-2") if rows else html.Div(),
        ]
        if errors:
            children.append(dbc.Alert([
                html.Strong(f"{len(errors)} error(s) (first 5 shown):"),
                html.Ul([html.Li(e, className="small") for e in errors[:5]])
            ], color="warning", dismissable=True))
        return html.Div(children)

    # ── history tab ───────────────────────────────────────────────────────────
    @app.callback(
        Output("db-history-table", "children"),
        [Input("db-history-refresh", "n_clicks"),
         Input("db-history-clear-status", "children"),
         Input("db-main-tabs", "active_tab"),
         Input("tabs", "active_tab")],
        prevent_initial_call=True,
    )
    def _render_history(_refresh, _clear, active_main, active_tab):
        require_active_tab(active_tab, "databases")
        events = _load_history()
        if not events:
            return html.P("No import/export history yet.", className="text-muted")
        rows = []
        for e in reversed(events):
            stats = e.get("stats", {})
            stats_str = ", ".join(f"{k}: {v}" for k, v in stats.items() if not k.startswith("_"))
            rows.append(html.Tr([
                html.Td(e.get("timestamp", "")[:19], className="small font-monospace"),
                html.Td(
                    dbc.Badge(e.get("event_type", ""), color="primary" if e.get("event_type") == "export" else "success"),
                ),
                html.Td(e.get("hostname", ""), className="small"),
                html.Td(stats_str[:80], className="small text-muted"),
                html.Td(e.get("notes", "")[:60], className="small text-muted"),
            ]))
        return dbc.Table([
            html.Thead(html.Tr([
                html.Th("Timestamp"), html.Th("Type"), html.Th("Host"),
                html.Th("Stats"), html.Th("Notes"),
            ])),
            html.Tbody(rows),
        ], bordered=False, hover=True, responsive=True, size="sm",
           className="text-light")

    @app.callback(
        Output("db-history-clear-status", "children"),
        Input("db-history-clear-btn", "n_clicks"),
        prevent_initial_call=True,
    )
    def _clear_history(n_clicks):
        if not n_clicks:
            return dash.no_update
        try:
            with _HISTORY_LOCK:
                _save_history([])
        except OSError:
            return dbc.Alert("History could not be cleared.", color="danger", dismissable=True)
        return dbc.Alert("History cleared.", color="info", dismissable=True, duration=3000)
