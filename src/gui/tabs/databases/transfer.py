"""Databases tab: export to a file and import from it."""

import base64
import json
import logging
import math
import socket
from datetime import UTC, date, datetime
from io import StringIO
from typing import Any
from uuid import UUID

from sqlalchemy import delete, inspect, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from src.config.settings import VERSION
from src.gui.access import MAX_IMPORT_BYTES
from src.gui.utils.time_format import day_end, day_start
from src.models.database import engine as _engine
from src.models.news_fingerprint import NewsFingerprint
from src.utils.redact import redact_text

from .history import _load_history, _record_event
from .records import _invalidate_db_stats
from .tables import _COLUMN_ATTRS, _MODEL_COLUMNS, _MODEL_MAP, _TABLE_ORDER_EXPORT

logger = logging.getLogger(__name__)


EXPORT_FORMAT = "TradeMeUp-DB-Export"


EXPORT_FORMAT_VERSION = "1.0"


# Security limits
_MAX_ROWS_PER_TABLE = 500_000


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
        elif isinstance(val, float) and col.nullable and not math.isfinite(val):
            # JSON has no such number, and one of them prevented the whole export
            val = None
        result[col.name] = val
    return result


_DATE_COLS = {
    "raw_news": "created_at", "news_fingerprints": "first_seen_at",
    "processed_news": "processing_timestamp",
    "predictions": "created_at", "prediction_outcomes": "created_at",
    "trading_simulations": "created_at", "impact_scores": "created_at",
    "surprise_scores": "created_at", "fact_verifications": "verified_at",
    "signal_decay_models": "created_at", "data_quality_scores": "created_at",
    "news_entity_mapping": "created_at", "entity_relationships": "created_at",
    "news_relations": "created_at", "news_topics": "created_at",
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
            last = date.fromisoformat(custom_end[:10]) if custom_end else date.today()
            if first > last:
                first, last = last, first
            # The last day belongs to the range
            return day_start(first), day_end(last)
        except (ValueError, TypeError) as exc:
            raise ValueError("Invalid custom date range.") from exc
    raise ValueError("Select a valid date range and a start date for custom ranges.")


def _references(table: str) -> list[tuple[str, str]]:
    """(column, parent table) of every record that a row of ``table`` cannot do without."""
    return [(key.parent.name, key.column.table.name) for key in _MODEL_MAP[table].__table__.foreign_keys
            if key.column.table.name in _MODEL_MAP and key.column.table.name != table]


def _export_conditions(tables: list[str], start: datetime, end: datetime) -> dict:
    """Condition of each table for a time window.

    Besides the rows of the window it takes older ones they depend on, such as the company
    of a new article. Without them the import refused the new rows.
    """
    conditions, needed = {}, {}
    for table in reversed(tables):  # the dependent ones first
        columns = _MODEL_MAP[table].__table__.c
        if table in _DATE_COLS:
            conditions[table] = or_(columns[_DATE_COLS[table]].between(start, end), *needed.get(table, ()))
        for column, parent in _references(table):
            key = next(iter(_MODEL_MAP[parent].__table__.primary_key))
            rows = select(columns[column]).where(columns[column].is_not(None))
            if table in conditions:
                rows = rows.where(conditions[table])
            needed.setdefault(parent, []).append(key.in_(rows))
    return conditions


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
        ordered = [table for table in _TABLE_ORDER_EXPORT if table in selected_tables]
        conditions = _export_conditions(ordered, start_dt, end_dt) if start_dt else {}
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
                if table in conditions:
                    stmt = stmt.where(conditions[table])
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
            f"Unsupported format version '{_sanitise_str(obj.get('format_version'), 32)}'. "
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
    """Redact credentials before shortening metadata for display or storage."""
    text = redact_text(str(val))
    return "".join(char if " " <= char <= "~" else "?" for char in text[:max_len])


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
        except IntegrityError:
            logger.warning("Database replacement failed (IntegrityError)")
            return {"results": {}, "errors": [
                "Nothing was replaced. The file does not fit the other tables: records there depend on "
                "deleted ones, or records in the file lack theirs. Use a full export, or the merge mode."]}
        except Exception as exc:
            logger.warning("Database replacement failed (%s)", type(exc).__name__)
            return {"results": {}, "errors": ["Replacement failed. All changes were rolled back."]}
    else:
        # As in the export: rows of the window, and older ones they depend on
        chosen: dict[str, list[dict]] = {}
        needed: dict[str, set[str]] = {}
        for table in reversed(tables):
            key = next(iter(_MODEL_MAP[table].__table__.primary_key)).name
            chosen[table] = [row for row in data[table]
                             if _in_window(row, table) or str(row.get(key)) in needed.get(table, ())]
            for column, parent in _references(table):
                needed.setdefault(parent, set()).update(str(row[column]) for row in chosen[table] if row.get(column))
        for table in tables:
            inserted = skipped = 0
            for row in chosen[table]:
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
