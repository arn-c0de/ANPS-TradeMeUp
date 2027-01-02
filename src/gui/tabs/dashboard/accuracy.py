"""Dashboard tab: accuracy per day and horizon."""

import logging
from datetime import UTC, date, datetime, timedelta

import dash_bootstrap_components as dbc
import plotly.graph_objects as go
from dash import html
from sqlalchemy import case, func, select, text
from sqlalchemy.orm import Session

from src.agents.meta_strategy_agent import ENSEMBLE_MODEL_VERSION
from src.gui.components import metric_card
from src.gui.utils.plot_theme import ACCENT, apply_dark_theme
from src.gui.utils.time_format import sum_by_local_time
from src.models.predictions import Prediction, PredictionOutcome
from src.utils.cache import cached_query
from src.utils.prediction_math import FLAT_RETURN_TOLERANCE_PCT

logger = logging.getLogger(__name__)


# Below this many finished predictions an accuracy is mostly chance
MIN_ACCURACY_SAMPLES = 30


_ACCURACY_TTL = 60

ACCURACY_DAYS = 30
# Days before the first one shown that its average of 7 days needs
_LEAD_DAYS = 7


@cached_query(key_prefix="dashboard:daily_accuracy", ttl=_ACCURACY_TTL)
def _daily_accuracy(db_engine, days: int) -> list[list]:
    """[ISO day, correct, total] by the day the horizon ended, oldest first, from 7 days before the period."""
    # text(): as bound parameters, SELECT and GROUP BY would differ for PostgreSQL
    hour = func.date_trunc(text("'hour'"), PredictionOutcome.horizon_resolved_at)
    stmt = select(
        hour,
        func.count().filter(PredictionOutcome.horizon_correct.is_(True)),
        func.count(),
    ).join(
        Prediction, PredictionOutcome.prediction_id == Prediction.prediction_id
    ).where(
        PredictionOutcome.horizon_correct.is_not(None),
        # Ensembles repeat the predictions they are made of
        Prediction.model_version != ENSEMBLE_MODEL_VERSION,
        PredictionOutcome.horizon_resolved_at >= datetime.now(UTC) - timedelta(days=days + _LEAD_DAYS),
    ).group_by(hour)
    with Session(db_engine) as db:
        return [[day.isoformat(), *numbers] for day, *numbers in sum_by_local_time(db.execute(stmt))]


def get_daily_accuracy(db_engine, days: int = ACCURACY_DAYS) -> list[tuple] | None:
    """(day, correct, total) by the day the horizon ended, oldest first; None if that failed.

    Starts a week early, for the average in :func:`build_accuracy_figure`.
    """
    try:
        return [(date.fromisoformat(day), *numbers) for day, *numbers in _daily_accuracy(db_engine, days)]
    except Exception as e:
        logger.error(f"Error loading prediction accuracy: {e}", exc_info=True)
        return None


def build_accuracy_figure(daily: list[tuple], since: date = date.min) -> go.Figure:
    """Accuracy per day, sized by the number of predictions, and over the last 7 days.

    A day with two predictions is easily at 0% or 100%. The line weighs every
    prediction the same, so such days hardly move it. Days before ``since`` are
    not shown and count only for the line.
    """
    shown = [entry for entry in daily if entry[0] >= since]
    days = [day for day, _, _ in shown]
    week = []
    for day in days:
        recent = [(correct, total) for other, correct, total in daily if timedelta(0) <= day - other < timedelta(days=7)]
        week.append(sum(correct for correct, _ in recent) / sum(total for _, total in recent))
    most = max(total for _, _, total in shown)
    fig = go.Figure([
        go.Scatter(
            x=days, y=[correct / total for _, correct, total in shown], mode="markers", name="One day",
            marker={"color": "#8ea1ac", "opacity": 0.6, "size": [6 + 12 * (total / most) ** 0.5 for _, _, total in shown]},
            customdata=[(correct, total) for _, correct, total in shown],
            hovertemplate="%{y:.0%} (%{customdata[0]:,} of %{customdata[1]:,} correct)<extra>Day</extra>",
        ),
        go.Scatter(x=days, y=week, mode="lines+markers", name="Last 7 days", line={"color": ACCENT, "width": 2},
                   marker={"size": 4}, hovertemplate="%{y:.0%}<extra>Last 7 days</extra>"),
    ])
    apply_dark_theme(
        fig, yaxis={"range": [-0.04, 1.06], "tickformat": ".0%", "dtick": 0.25}, hovermode="x unified", dragmode=False,
        margin={"l": 44, "r": 12, "t": 24, "b": 28},
        legend={"orientation": "h", "x": 0, "xanchor": "left", "y": 1.02, "yanchor": "bottom", "itemsizing": "constant"},
    )
    return fig.update_xaxes(showgrid=False, hoverformat="%a, %d %b %Y")


def _flat_band_sql():
    """SQL counterpart of prediction_math.flat_band_pct(), in percent."""
    stated = Prediction.expected_return
    scale = case((stated["is_percentage"].as_boolean().is_(True), 1.0), else_=100.0)
    band = stated["flat_band"].as_float() * scale
    return func.coalesce(func.nullif(band, 0), FLAT_RETURN_TOLERANCE_PCT)


@cached_query(key_prefix="dashboard:horizon_accuracy", ttl=_ACCURACY_TTL)
def _horizon_accuracy(db_engine, days: int) -> dict[str, dict]:
    change = PredictionOutcome.horizon_return
    stmt = select(
        Prediction.horizon,
        func.count().label("total"),
        func.count().filter(PredictionOutcome.horizon_correct.is_(True)).label("correct"),
        # The same rules as direction_was_correct(). With the flat band applied
        # to "up" and "down" too, the baseline was scored more strictly than
        # the model and looked easier to beat than it is.
        func.count().filter(change > 0).label("up"),
        func.count().filter(change < 0).label("down"),
        func.count().filter(func.abs(change) <= _flat_band_sql()).label("flat"),
    ).join(
        Prediction, PredictionOutcome.prediction_id == Prediction.prediction_id
    ).where(
        change.is_not(None),
        Prediction.model_version != ENSEMBLE_MODEL_VERSION,
        PredictionOutcome.horizon_resolved_at >= datetime.now(UTC) - timedelta(days=days),
    ).group_by(Prediction.horizon)
    with Session(db_engine) as db:
        rows = db.execute(stmt).all()
    return {
        row.horizon: {
            "total": row.total,
            "correct": row.correct,
            "baseline": max(row.up, row.down, row.flat) / row.total,
        }
        for row in rows
    }


def get_horizon_accuracy(db_engine, days: int = 30) -> dict[str, dict] | None:
    """Hits per horizon, next to what always naming the same direction had scored.

    The baseline picks the direction that turned out most frequent, so a model
    has to beat it to have learned anything. None if loading failed.
    """
    try:
        return _horizon_accuracy(db_engine, days)
    except Exception as e:
        logger.error(f"Error loading accuracy per horizon: {e}", exc_info=True)
        return None


def create_horizon_accuracy(stats: dict[str, dict] | None) -> dbc.Row:
    """One tile per horizon with accuracy, sample size and baseline."""
    missing = "Could not be loaded" if stats is None else "No finished predictions"
    stats = stats or {}
    tiles = []
    for horizon, label in (("1d", "1 day"), ("5d", "5 days"), ("20d", "20 days")):
        entry = stats.get(horizon)
        if not entry:
            tile = metric_card("target", f"Accuracy after {label}", "—",
                               meta_left=missing)
        else:
            few = entry["total"] < MIN_ACCURACY_SAMPLES
            tile = metric_card(
                "target", f"Accuracy after {label}",
                f"{entry['correct'] / entry['total']:.0%}",
                value_class="text-muted" if few else "",
                meta_left=f"{entry['correct']} of {entry['total']} correct"
                          + (", too few to judge" if few else ""),
                meta_right=html.Span(
                    f"Baseline {entry['baseline']:.0%}",
                    title="Score of always naming the direction that was most frequent"),
            )
        tiles.append(dbc.Col(tile, md=4))
    return dbc.Row(tiles, className="g-3")
