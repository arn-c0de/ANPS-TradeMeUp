"""Shared interpretation of the numbers stored on a Prediction row.

The prediction tables store direction probabilities and expected returns as
free-form JSON, so reading them takes a little care. Keeping that logic here
means the simulator and the performance service cannot drift apart on what a
given prediction actually predicts.
"""
import logging
import math

import numpy as np

from src.utils.json_helpers import ensure_dict

logger = logging.getLogger(__name__)

# Expected returns are stored either as decimals (0.02 == 2%) or as percentages
# (2.0 == 2%). Anything within +/-50% is read as a decimal; real predictions
# rarely exceed that, while decimal-format values cluster well below it.
DECIMAL_FORMAT_LIMIT = 0.50

# A move counts as "flat" while it stays inside this share of the standard
# deviation the prediction states for its stock and horizon. A fixed 1% was
# most of a day's range for a bond fund and noise for a chip maker, and over
# 20 days hardly any stock stayed inside it. At 0.44 deviations an undecided
# prediction gives each of the three outcomes about a third, whatever the
# horizon, with "flat" just ahead: no signal is no direction.
FLAT_BAND_SIGMAS = 0.44

# The band in percent for predictions that state no distribution, as all did
# before the band followed the volatility.
FLAT_RETURN_TOLERANCE_PCT = 1.0

# Daily volatility of an average stock, as a decimal fraction. Stands in for a
# stock without a price history.
ASSUMED_DAILY_VOLATILITY = 0.018

# Quantiles of the standard normal distribution
Z_P75 = 0.674
Z_P95 = 1.645


# Share of the effect of an article that is left after this many hours. Daily
# news predicts returns for one or two sessions, not for a week.
NEWS_HALF_LIFE_HOURS = 14.0
MIN_NEWS_FRESHNESS = 0.1


def news_freshness(age_hours: float | None) -> float:
    """Part of an article's effect that is not yet priced in, between 0.1 and 1.

    Unknown ages and timestamps in the future count as fresh.
    """
    if age_hours is None or age_hours <= 0:
        return 1.0
    return max(MIN_NEWS_FRESHNESS, 0.5 ** (age_hours / NEWS_HALF_LIFE_HOURS))


def temper(probabilities, temperature: float) -> np.ndarray:
    """Class probabilities made less certain by a temperature above 1, more certain below.

    The order of the classes stays. Boosted trees trained on a few hundred noisy
    samples state probabilities near 0 and 1 that the outcomes do not bear out.
    Takes one row or one row per sample.
    """
    logs = np.log(np.clip(np.asarray(probabilities, dtype=float), 1e-12, None)) / temperature
    scaled = np.exp(logs - logs.max(axis=-1, keepdims=True))
    return scaled / scaled.sum(axis=-1, keepdims=True)


def get_predicted_direction(prediction, default: str = "flat") -> str:
    """Return the most likely direction ('up' / 'down' / 'flat').

    Args:
        prediction: Prediction object with a ``direction_probabilities`` mapping.
        default: Value to return when no usable probabilities are stored.
    """
    return direction_from_probabilities(
        getattr(prediction, "direction_probabilities", None), default
    )


def direction_from_probabilities(raw_probabilities, default: str = "flat") -> str:
    """Return the most likely direction for a stored probabilities payload.

    A rise and a fall that are equally likely are no signal, so the answer is "flat",
    as it is if "flat" is as likely as either. ``followed_position()`` in
    src/services/outcome_queries.py is the same rule in SQL.
    """
    probabilities = ensure_dict(raw_probabilities, {})

    # Ignore entries without a comparable probability: max() would raise on a
    # None value, and a stored null carries no information anyway.
    usable = {
        key: value for key, value in probabilities.items()
        if isinstance(value, (int, float)) and not isinstance(value, bool)
    }
    if not usable:
        return default

    highest = max(usable.values())
    likeliest = [key for key, value in usable.items() if value == highest]
    return likeliest[0] if len(likeliest) == 1 else "flat"


def flat_band_pct(prediction=None) -> float:
    """Half-width of the flat band of a prediction, in percent.

    Every prediction stores the band its probabilities were priced with.
    Older ones store none and keep :data:`FLAT_RETURN_TOLERANCE_PCT`, so
    their score does not change in hindsight.
    """
    expected_return = ensure_dict(getattr(prediction, "expected_return", None), {})
    band = expected_return.get("flat_band")
    if not isinstance(band, (int, float)) or isinstance(band, bool) or band <= 0:
        return FLAT_RETURN_TOLERANCE_PCT
    return band * (1.0 if expected_return.get("is_percentage") else 100.0)


def get_actual_direction(actual_return_pct: float, prediction=None) -> str:
    """Classify a realised move into 'up' / 'down' / 'flat'.

    The flat band is that of ``prediction`` (see :func:`flat_band_pct`), so
    this is the exact counterpart of :func:`get_predicted_direction`.
    """
    band = flat_band_pct(prediction)
    if actual_return_pct > band:
        return "up"
    if actual_return_pct < -band:
        return "down"
    return "flat"


def direction_was_correct(prediction, actual_return_pct: float | None) -> bool:
    """Whether the predicted direction matched the realised move.

    A missing return counts as incorrect: an unresolved prediction cannot be
    scored as a hit. ``actual_return_pct`` is a percentage (2.0 means +2%), as
    is the flat band of the prediction (see :func:`flat_band_pct`).
    """
    if actual_return_pct is None:
        return False

    predicted = get_predicted_direction(prediction)

    if predicted == "up":
        return actual_return_pct > 0
    if predicted == "down":
        return actual_return_pct < 0
    # Inclusive, as in get_actual_direction: the edge of the band is still flat
    return abs(actual_return_pct) <= flat_band_pct(prediction)


def normal_return_distribution(mean: float, sigma: float, is_percentage: bool) -> dict:
    """Payload of ``Prediction.expected_return`` for a normal distribution.

    The unit is stated explicitly; readers otherwise have to infer it from the
    magnitude.
    """
    return {
        'mean': float(mean),
        'median': float(mean),
        'p05': float(mean - Z_P95 * sigma),
        'p25': float(mean - Z_P75 * sigma),
        'p75': float(mean + Z_P75 * sigma),
        'p95': float(mean + Z_P95 * sigma),
        'sigma': float(sigma),
        # Same unit as the rest; see flat_band_pct()
        'flat_band': float(FLAT_BAND_SIGMAS * sigma),
        'is_percentage': is_percentage,
    }


def _return_interval_pct(prediction) -> tuple[float, float] | None:
    """Stored p05-p95 interval in percent, or None without a usable one."""
    expected_return = ensure_dict(getattr(prediction, "expected_return", None), {})
    low, high = expected_return.get("p05"), expected_return.get("p95")
    if not all(isinstance(bound, (int, float)) for bound in (low, high)):
        return None
    # p05 is only written together with an explicit is_percentage flag.
    scale = 1.0 if expected_return.get("is_percentage") else 100.0
    return low * scale, high * scale


def get_return_sigma_pct(prediction) -> float | None:
    """Standard deviation implied by the stored p05-p95 interval, in percent."""
    interval = _return_interval_pct(prediction)
    return None if interval is None else abs(interval[1] - interval[0]) / (2 * Z_P95)


def get_daily_volatility(prediction, sessions: int) -> tuple[float, bool] | None:
    """Daily volatility in percent a prediction was made with, and whether it was only assumed."""
    stated = ensure_dict(getattr(prediction, "expected_return", None), {})
    sigma = stated.get("sigma")
    if not isinstance(sigma, (int, float)) or sigma <= 0 or sessions <= 0:
        return None
    daily = sigma / math.sqrt(sessions) * (1 if stated.get("is_percentage") else 100)
    return daily, math.isclose(daily, ASSUMED_DAILY_VOLATILITY * 100, rel_tol=1e-6)


def is_within_return_interval(prediction, actual_return_pct: float) -> bool | None:
    """Whether the realised move lies inside the predicted p05-p95 interval.

    Returns None when the prediction stores no usable interval.
    """
    interval = _return_interval_pct(prediction)
    if interval is None:
        return None
    return bool(interval[0] <= actual_return_pct <= interval[1])


def get_expected_return_pct(prediction) -> float:
    """Return the predicted return as a percentage (2.0 means +2%).

    Honours an explicit ``is_percentage`` flag on the stored payload and falls
    back to :data:`DECIMAL_FORMAT_LIMIT` as a format heuristic otherwise.
    """
    expected_return = ensure_dict(getattr(prediction, "expected_return", None), {})

    mean_value = expected_return.get("mean")
    if mean_value is None:
        return 0.0

    try:
        mean_value = float(mean_value)
    except (TypeError, ValueError):
        logger.warning("Non-numeric expected_return.mean: %r", mean_value)
        return 0.0

    is_percentage = expected_return.get("is_percentage")
    if is_percentage is True:
        return mean_value
    if is_percentage is False:
        return mean_value * 100.0

    if abs(mean_value) <= DECIMAL_FORMAT_LIMIT:
        return mean_value * 100.0

    if abs(mean_value) > 100:
        logger.warning(
            "Unusually large expected return %.4f for prediction %s - treating as percentage",
            mean_value,
            getattr(prediction, "prediction_id", "<unknown>"),
        )
    return mean_value
