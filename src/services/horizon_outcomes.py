"""Realised returns at the end of a prediction's horizon.

The live view (``PredictionOutcome.actual_return``) keeps following the market,
so a 1-day and a 20-day prediction for the same article get the same number.
Accuracy, calibration and model weights need the return over the predicted
horizon instead. It is stored once, when the horizon has ended, and never
changes afterwards.
"""
import logging
import random
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from typing import NamedTuple
from zoneinfo import ZoneInfo

import pandas as pd
from sqlalchemy import and_, bindparam, or_, select, update
from sqlalchemy.orm import Session

from src.models.predictions import Prediction, PredictionOutcome
from src.models.trading_simulation import TradingSimulation
from src.services.entity_queries import priced_entity_ids
from src.services.market_data import market_data, period_covering
from src.services.market_hours import new_york_close
from src.utils.prediction_math import (
    direction_was_correct,
    get_expected_return_pct,
    is_within_return_interval,
)

logger = logging.getLogger(__name__)

# Trading sessions between entry and exit
HORIZON_SESSIONS = {'1d': 1, '5d': 5, '20d': 20}

# Daily bars are stamped with midnight at the exchange. Most exchanges close
# at or before 16:00 local time, 24-hour markets at the next midnight.
SESSION_CLOSE = timedelta(hours=16)
BAR_LENGTH = timedelta(days=1)
_NEW_YORK = ZoneInfo("America/New_York")  # on some days it closes early


def holding_period(made_at: datetime, horizon: str) -> int:
    """Number of the period as long as the horizon in which a prediction was made.

    Predictions of one day share the market, and those of neighbouring days most of
    their sessions. Statistics that need separate results take one per period.
    """
    # Calendar days: 5 sessions are a week
    length = max(1, round(HORIZON_SESSIONS.get(horizon, 1) * 7 / 5))
    return made_at.date().toordinal() // length


class ForwardReturn(NamedTuple):
    """Return over a horizon as a decimal fraction, the end of its last bar, and the day of the entry."""
    fraction: float
    resolved_at: datetime
    entry_day: date  # at the exchange


def naive_utc(moment: datetime) -> datetime:
    """Convert to UTC without tzinfo; naive values already count as UTC."""
    return moment.astimezone(UTC).replace(tzinfo=None) if moment.tzinfo else moment


def normalize_daily_bars(frame: pd.DataFrame | None) -> pd.DataFrame | None:
    """Copy of daily bars with a naive UTC index and without rows lacking a close."""
    if frame is None or frame.empty or 'Close' not in frame.columns:
        return None
    frame = frame.dropna(subset=['Close'])
    if getattr(frame.index, "tz", None) is not None:
        frame.index = frame.index.tz_convert("UTC").tz_localize(None)
    # yfinance stamps bars in seconds. pandas refuses to search such an index
    # for a time with microseconds, which every created_at has.
    frame.index = frame.index.as_unit("ns")
    return frame if not frame.empty else None


def completed_bars(bars: pd.DataFrame, as_of: datetime) -> pd.DataFrame:
    """The bars that were final at ``as_of``, so that features cannot look ahead."""
    return bars[bars.index <= naive_utc(as_of) - BAR_LENGTH]


def entry_position(bars: pd.DataFrame, as_of: datetime) -> int:
    """Position of the first close after ``as_of``; ``len(bars)`` if there is none yet."""
    moment = naive_utc(as_of)
    position = int(bars.index.searchsorted(moment - SESSION_CLOSE, side='left'))
    if position < len(bars):
        begin = bars.index[position].tz_localize(UTC).tz_convert(_NEW_YORK)
        # Bars of New York begin at midnight there. Toronto has the same midnight and most of the same short days
        if begin.hour == 0 and moment > naive_utc(new_york_close(begin.date())):
            position += 1
    return position


def forward_return(
    bars: pd.DataFrame, as_of: datetime, sessions: int, now: datetime | None = None
) -> ForwardReturn | None:
    """Return from the first close after ``as_of`` to the close ``sessions`` bars later.

    No look-ahead: the entry price is the next close that could still be traded.
    During a session that is the same day's close, afterwards the next session's.

    Returns None while the last bar is incomplete; its price still moves.
    """
    entry_index = entry_position(bars, as_of)
    exit_index = entry_index + sessions
    if exit_index >= len(bars):
        return None

    resolved_at = bars.index[exit_index].to_pydatetime() + BAR_LENGTH
    if resolved_at > naive_utc(now or datetime.now(UTC)):
        return None

    entry_price = float(bars['Close'].iloc[entry_index])
    exit_price = float(bars['Close'].iloc[exit_index])
    if entry_price <= 0:
        return None
    # In UTC, the bar of an exchange east of it begins on the day before; its close does not
    entry_day = (bars.index[entry_index] + SESSION_CLOSE).date()
    return ForwardReturn((exit_price - entry_price) / entry_price, resolved_at.replace(tzinfo=UTC), entry_day)


def resolve_horizon_outcomes(
    db: Session, max_age_days: int | None = 120, max_tickers: int | None = 50
) -> dict:
    """Store the horizon return of every prediction whose horizon has ended.

    Args:
        db: Database session; commits once per ticker
        max_age_days: Ignore older predictions, such as those of delisted tickers.
            None resolves the whole history.
        max_tickers: Price histories to load per call. They are picked at random,
            so tickers without data cannot block the others. None loads all.
    """
    now = datetime.now(UTC)
    stmt = (
        select(
            Prediction.prediction_id,
            Prediction.entity_id,
            Prediction.horizon,
            Prediction.created_at,
            Prediction.direction_probabilities,
            Prediction.expected_return,
            PredictionOutcome.outcome_id,
        )
        .outerjoin(PredictionOutcome, PredictionOutcome.prediction_id == Prediction.prediction_id)
        .where(
            PredictionOutcome.horizon_resolved_at.is_(None),
            Prediction.entity_id.in_(priced_entity_ids()),
            # A session never takes less than a calendar day
            or_(*(
                and_(Prediction.horizon == horizon,
                     Prediction.created_at <= now - timedelta(days=sessions))
                for horizon, sessions in HORIZON_SESSIONS.items()
            )),
        )
    )
    if max_age_days is not None:
        stmt = stmt.where(Prediction.created_at >= now - timedelta(days=max_age_days))

    due = defaultdict(list)
    for row in db.execute(stmt):
        due[row.entity_id].append(row)
    # No open transaction while prices are downloaded
    db.commit()

    tickers = list(due)
    if max_tickers is not None and len(tickers) > max_tickers:
        tickers = random.sample(tickers, max_tickers)

    stats = {'due': sum(map(len, due.values())), 'resolved': 0, 'errors': 0}
    for ticker in tickers:
        try:
            stats['resolved'] += _resolve_ticker(db, ticker, due[ticker], now)
        except Exception as e:
            logger.error(f"Could not resolve outcomes of {ticker}: {e}")
            db.rollback()
            stats['errors'] += 1
    return stats


_SIMULATIONS = TradingSimulation.__table__
_SIMULATION_RETURN_UPDATE = (
    update(_SIMULATIONS)
    .where(_SIMULATIONS.c.prediction_id == bindparam('of_prediction'))
    .values(
        actual_return_pct=bindparam('realised'),
        divergence_pct=_SIMULATIONS.c.expected_return_pct - bindparam('realised'),
    )
)


def _resolve_ticker(db: Session, ticker: str, rows: list, now: datetime) -> int:
    """Resolve the given predictions of one ticker and commit them."""
    oldest = naive_utc(min(row.created_at for row in rows))
    days = (naive_utc(now) - oldest).days + 5
    bars = normalize_daily_bars(
        market_data.get_historical_data(ticker, period=period_covering(days), interval="1d")
    )
    # Without an earlier bar the history may start late, and the entry would be wrong
    if bars is None:
        return 0

    # Written per ticker in one batch each; a backlog has thousands of rows
    outcome_updates = []
    simulation_updates = []
    for row in rows:
        if naive_utc(row.created_at) < bars.index[0]:
            continue
        result = forward_return(bars, row.created_at, HORIZON_SESSIONS[row.horizon], now)
        if result is None:
            continue

        return_pct = result.fraction * 100
        correct = direction_was_correct(row, return_pct)
        values = {
            'horizon_return': return_pct,
            'horizon_correct': correct,
            'horizon_resolved_at': result.resolved_at,
        }
        if row.outcome_id:
            outcome_updates.append({'outcome_id': row.outcome_id, **values})
        else:
            # The live view was never saved, so it starts with the same value
            db.add(PredictionOutcome(
                prediction_id=row.prediction_id,
                actual_return=return_pct,
                error=abs(get_expected_return_pct(row) - return_pct),
                direction_correct=correct,
                within_confidence_interval=is_within_return_interval(row, return_pct),
                evaluation_timestamp=result.resolved_at,
                **values,
            ))
        # Simulations are usually made right after the prediction, when the
        # return so far is still close to zero
        simulation_updates.append({'of_prediction': row.prediction_id, 'realised': return_pct})

    if outcome_updates:
        # By primary key, as one statement run for every row
        db.execute(update(PredictionOutcome), outcome_updates)
    if simulation_updates:
        db.execute(_SIMULATION_RETURN_UPDATE, simulation_updates)
    db.commit()
    return len(simulation_updates)
