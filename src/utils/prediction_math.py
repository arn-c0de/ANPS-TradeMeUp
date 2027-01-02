"""Shared interpretation of the numbers stored on a Prediction row.

The prediction tables store direction probabilities and expected returns as
free-form JSON, so reading them takes a little care. Keeping that logic here
means the simulator and the performance service cannot drift apart on what a
given prediction actually predicts.
"""
import logging

from src.utils.json_helpers import ensure_dict

logger = logging.getLogger(__name__)

# Expected returns are stored either as decimals (0.02 == 2%) or as percentages
# (2.0 == 2%). Anything within +/-50% is read as a decimal; real predictions
# rarely exceed that, while decimal-format values cluster well below it.
DECIMAL_FORMAT_LIMIT = 0.50

# A "flat" prediction counts as correct when the realised move stays inside
# this band. Percent, matching how actual_return is stored. Several agents
# used a bare 0.01 here, which reads as 0.01% and made "flat" effectively
# impossible to get right.
FLAT_RETURN_TOLERANCE_PCT = 1.0

# Quantiles of the standard normal distribution
Z_P75 = 0.674
Z_P95 = 1.645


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
    """Return the most likely direction for a stored probabilities payload."""
    probabilities = ensure_dict(raw_probabilities, {})

    # Ignore entries without a comparable probability: max() would raise on a
    # None value, and a stored null carries no information anyway.
    usable = {
        key: value for key, value in probabilities.items()
        if isinstance(value, (int, float)) and not isinstance(value, bool)
    }
    if not usable:
        return default

    return max(usable, key=usable.get)


def get_actual_direction(actual_return_pct: float) -> str:
    """Classify a realised move into 'up' / 'down' / 'flat'.

    The flat band is :data:`FLAT_RETURN_TOLERANCE_PCT` wide, so this is the
    exact counterpart of :func:`get_predicted_direction`.
    """
    if actual_return_pct > FLAT_RETURN_TOLERANCE_PCT:
        return "up"
    if actual_return_pct < -FLAT_RETURN_TOLERANCE_PCT:
        return "down"
    return "flat"


def direction_was_correct(prediction, actual_return_pct: float | None) -> bool:
    """Whether the predicted direction matched the realised move.

    A missing return counts as incorrect: an unresolved prediction cannot be
    scored as a hit. ``actual_return_pct`` is a percentage (2.0 means +2%), so
    the flat band is compared against :data:`FLAT_RETURN_TOLERANCE_PCT`.
    """
    if actual_return_pct is None:
        return False

    predicted = get_predicted_direction(prediction)

    if predicted == "up":
        return actual_return_pct > 0
    if predicted == "down":
        return actual_return_pct < 0
    # Inclusive, as in get_actual_direction: exactly 1% is still flat
    return abs(actual_return_pct) <= FLAT_RETURN_TOLERANCE_PCT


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
        'is_percentage': is_percentage,
    }


def get_return_sigma_pct(prediction) -> float | None:
    """Standard deviation implied by the stored p05-p95 interval, in percent."""
    expected_return = ensure_dict(getattr(prediction, "expected_return", None), {})
    low, high = expected_return.get("p05"), expected_return.get("p95")
    if not all(isinstance(bound, (int, float)) for bound in (low, high)):
        return None
    scale = 1.0 if expected_return.get("is_percentage") else 100.0
    return abs(high - low) * scale / (2 * Z_P95)


def is_within_return_interval(prediction, actual_return_pct: float) -> bool | None:
    """Whether the realised move lies inside the predicted p05-p95 interval.

    Returns None when the prediction stores no usable interval.
    """
    expected_return = ensure_dict(getattr(prediction, "expected_return", None), {})
    low, high = expected_return.get("p05"), expected_return.get("p95")
    if not all(isinstance(bound, (int, float)) for bound in (low, high)):
        return None

    # p05 is only written together with an explicit is_percentage flag.
    scale = 1.0 if expected_return.get("is_percentage") else 100.0
    return bool(low * scale <= actual_return_pct <= high * scale)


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
