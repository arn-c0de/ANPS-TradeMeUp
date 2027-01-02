"""Train the direction classifier used by the prediction agent.

Builds a labelled dataset from historical impact scores, fits an XGBoost
classifier on the realised forward direction, and writes it to the path the
PredictionAgent loads from. Without a model on disk the agent falls back to
its heuristic and labels its predictions ``heuristic_v1``. Every horizon gets
its own model.

The model is judged on the newest samples, by its probabilities as well as by
its hits, and against the share of each direction before. Its probabilities are
tempered with what models of earlier periods got wrong about later ones.

Usage:
    python scripts/train_prediction_model.py --days 180
    python scripts/train_prediction_model.py --horizon 5 --dry-run
"""
import argparse
import json
import logging
import math
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

# Add project root to path
project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

import numpy as np
import pandas as pd
from scipy.optimize import minimize_scalar

from src.config.settings import settings
from src.ml.feature_engineering import FeatureEngineer
from src.models.database import SessionLocal
from src.services.horizon_outcomes import HORIZON_SESSIONS
from src.utils.prediction_math import temper
from src.utils.script_logging import configure_script_logging

configure_script_logging()
logger = logging.getLogger(__name__)

# Label encoding. Must stay in sync with
# PredictionAgent.CLASS_LABEL_ALIASES, which maps the numeric classes_ the
# fitted model exposes back onto direction names.
DIRECTION_TO_CLASS = {'down': 0, 'flat': 1, 'up': 2}

# Below this the fit is not worth trusting; reported rather than enforced so
# a deliberate smoke test can still run with --min-samples.
DEFAULT_MIN_SAMPLES = 200

# Fraction of the (time-ordered) dataset held out for evaluation.
TEST_FRACTION = 0.2

# Parts of the time before the test period. Each but the first is predicted by a
# model of the parts before it, which shows how far its probabilities can be trusted.
WALK_FORWARD_PARTS = 4
# Fewer samples say too little to fit on, or to correct probabilities with
MIN_FOLD_SAMPLES = 30
MIN_CALIBRATION_SAMPLES = 100
TEMPERATURE_RANGE = (0.25, 10.0)


def build_dataset(days: int, horizon: int):
    """Build the labelled training frame."""
    end_date = datetime.now(UTC)
    start_date = end_date - timedelta(days=days)

    with SessionLocal() as db:
        engineer = FeatureEngineer(db)
        df = engineer.create_training_dataset(
            start_date=start_date,
            end_date=end_date,
            horizon_days=horizon,
        )
        return df, engineer.get_feature_names()


def label_span(horizon: int) -> timedelta:
    """Calendar time until the outcome of a sample is known, with room for a holiday."""
    return timedelta(days=math.ceil(horizon * 7 / 5) + 3)


def event_weights(df: pd.DataFrame) -> pd.Series:
    """Weight of each sample, so that all articles on one company and day count as one.

    Thirty articles about one report share one price move. Counted thirty times,
    the busiest days decide what the model learns.
    """
    if 'entity_id' not in df.columns:
        return pd.Series(1.0, index=df.index)
    days = pd.to_datetime(df['timestamp'], utc=True).dt.floor('D')
    return 1.0 / df.groupby([df['entity_id'], days])['timestamp'].transform('size')


def fit(X, y, sample_weights=None):
    """Fit a classifier that knows all three directions."""
    from xgboost import XGBClassifier

    model = XGBClassifier(
        n_estimators=200,
        max_depth=4,
        learning_rate=0.05,
        subsample=0.8,
        colsample_bytree=0.8,
        objective='multi:softprob',
        num_class=len(DIRECTION_TO_CLASS),
        eval_metric='mlogloss',
        random_state=42,
        # A few hundred rows train in under a second on one thread. One thread per
        # core is far slower on a busy machine, where they wait for each other.
        n_jobs=1,
    )
    # XGBClassifier rejects labels with a gap, e.g. a window without any "flat"
    # move. One weightless row per missing class keeps all three without
    # influencing the fit.
    missing = sorted(set(DIRECTION_TO_CLASS.values()) - set(y))
    if missing:
        logger.warning("No training samples for class(es) %s", missing)
    X_fit = pd.concat([X, *[X.iloc[[0]]] * len(missing)], ignore_index=True)
    y_fit = [*y, *missing]
    weights = [*([1.0] * len(X) if sample_weights is None else sample_weights), *[0.0] * len(missing)]
    model.fit(X_fit, y_fit, sample_weight=weights)
    return model


def finished_before(timestamps: pd.Series, start, horizon: int) -> np.ndarray:
    """Samples whose outcome was known at ``start``.

    Later ones share price moves with what follows ``start`` and flatter a score.
    """
    return (timestamps <= start - label_span(horizon)).to_numpy()


def walk_forward(X, y, timestamps: pd.Series, horizon: int, weights: pd.Series) -> tuple[np.ndarray, np.ndarray]:
    """Probabilities for later samples from models that only saw earlier, finished ones.

    Returns them with their labels; both are empty if the samples span too little time.
    """
    probabilities, labels = [np.empty((0, len(DIRECTION_TO_CLASS)))], [np.empty(0, dtype=int)]
    for part in np.array_split(np.arange(len(X)), WALK_FORWARD_PARTS)[1:]:
        if not len(part):
            continue
        known = finished_before(timestamps, timestamps.iloc[part[0]], horizon)
        if known.sum() < MIN_FOLD_SAMPLES or y[known].nunique() < 2:
            continue
        probabilities.append(fit(X[known], y[known], weights[known]).predict_proba(X.iloc[part]))
        labels.append(y.iloc[part].to_numpy())
    return np.concatenate(probabilities), np.concatenate(labels)


def log_losses(probabilities: np.ndarray, labels: np.ndarray) -> np.ndarray:
    """Surprise of each outcome: 0 if it was certain, 1.1 for a third."""
    return -np.log(np.clip(probabilities[np.arange(len(labels)), labels], 1e-12, None))


def fit_temperature(probabilities: np.ndarray, labels: np.ndarray) -> float:
    """Temperature at which the probabilities fit the outcomes best; 1 with too few of them."""
    if len(labels) < MIN_CALIBRATION_SAMPLES:
        return 1.0
    found = minimize_scalar(
        lambda temperature: log_losses(temper(probabilities, temperature), labels).mean(),
        bounds=TEMPERATURE_RANGE, method="bounded")
    return round(float(found.x), 3)


def lead_over_prior(probabilities: np.ndarray, prior: np.ndarray, labels: np.ndarray,
                    days: pd.Series) -> tuple[float, float]:
    """How much less the outcomes surprise the model than the shares before, and the error of that.

    Samples of one day share the move of the market, so the error counts days, not samples.
    """
    lead = pd.Series(log_losses(np.tile(prior, (len(labels), 1)), labels) - log_losses(probabilities, labels))
    per_day = lead.groupby(days.to_numpy()).agg(["sum", "count"])
    if len(per_day) < 2:
        return float(lead.mean()), math.inf
    spread = ((per_day["sum"] - per_day["count"] * lead.mean()) ** 2).sum()
    error = math.sqrt(spread * len(per_day) / (len(per_day) - 1)) / len(lead)
    return float(lead.mean()), float(error)


def train(df, feature_names, min_samples: int, horizon: int = 5):
    """Fit the classifier and return (model, metrics).

    The metrics come from a model that has not seen the newest samples. The
    returned model is fitted on all of them.
    """
    if df.empty:
        raise SystemExit(
            "No labelled samples. Either there are no impact scores in the "
            "window, or none of them are old enough for the horizon to have "
            "elapsed."
        )

    if 'target_direction' not in df.columns:
        raise SystemExit("Dataset has no target_direction column.")

    if len(df) < min_samples:
        logger.warning(
            "Only %d labelled samples (below %d). The model will be fitted, "
            "but treat its accuracy as noise.",
            len(df),
            min_samples,
        )

    # Order by time and split chronologically. A random split would let the
    # model learn from the future, which is the standard way to produce a
    # backtest that cannot be reproduced live.
    df = df.sort_values('timestamp').reset_index(drop=True)

    y = df['target_direction'].map(DIRECTION_TO_CLASS)
    unusable = y.isna().sum()
    if unusable:
        logger.warning("Dropping %d rows with an unrecognised label", unusable)
        keep = y.notna()
        df, y = df[keep], y[keep]

    X = df[feature_names].astype(float).fillna(0.0)
    y = y.astype(int)
    weights = event_weights(df)

    distribution = y.value_counts().to_dict()
    logger.info(
        "Label distribution: %s",
        {name: distribution.get(code, 0) for name, code in DIRECTION_TO_CLASS.items()},
    )
    if y.nunique() < 2:
        raise SystemExit(
            "Every sample carries the same label - nothing to learn. Widen the "
            "window or lower the impact threshold."
        )

    split = max(1, int(len(df) * (1 - TEST_FRACTION)))
    X_test, y_test = X.iloc[split:], y.iloc[split:]
    # Leave out samples whose outcome was not known yet when the test period
    # began. They share price moves with the test samples and flatter the score.
    known = finished_before(df['timestamp'], df['timestamp'].iloc[split], horizon) \
        if len(X_test) else np.full(len(X), True)
    X_train, y_train = X[known], y[known]
    if X_train.empty:
        raise SystemExit("The samples span too little time to hold out a test period.")

    logger.info(
        "Training on %d samples, evaluating on %d (chronological split)",
        len(X_train),
        len(X_test),
    )

    model = fit(X_train, y_train, weights[known])

    metrics = {'train_samples': len(X_train), 'test_samples': len(X_test)}
    # The temperature that is judged knows nothing of the test period
    earlier = walk_forward(
        X.iloc[:split], y.iloc[:split], df['timestamp'].iloc[:split], horizon, weights.iloc[:split])
    temperature = fit_temperature(*earlier)

    if len(X_test):
        raw = model.predict_proba(X_test)
        probabilities, labels = temper(raw, temperature), y_test.to_numpy()
        # What someone states who only knows how often each direction came before
        counts = np.bincount(y_train, minlength=len(DIRECTION_TO_CLASS)) + 1.0
        prior = counts / counts.sum()
        days = pd.to_datetime(df['timestamp'].iloc[split:], utc=True).dt.floor('D')
        lead, error = lead_over_prior(probabilities, prior, labels, days)
        outcomes = np.eye(len(DIRECTION_TO_CLASS))[labels]
        metrics.update({
            'log_loss': float(log_losses(probabilities, labels).mean()),
            'prior_log_loss': float(log_losses(np.tile(prior, (len(labels), 1)), labels).mean()),
            'brier': float(((probabilities - outcomes) ** 2).sum(axis=1).mean()),
            'prior_brier': float(((prior - outcomes) ** 2).sum(axis=1).mean()),
            'log_loss_lead': lead,
            'log_loss_lead_error': error,
        })
        logger.info(
            "Hold-out log loss: %.3f (shares before: %.3f), lead %.3f +/- %.3f at temperature %.2f",
            metrics['log_loss'], metrics['prior_log_loss'], lead, error, temperature)
        # The model that is saved has seen the test period, so its temperature may as well
        temperature = fit_temperature(
            np.concatenate([earlier[0], raw]), np.concatenate([earlier[1], labels]))

        predicted = model.predict(X_test)
        accuracy = float((predicted == y_test.to_numpy()).mean())
        # Always-predict-the-most-common-class baseline. An accuracy at or
        # below this means the model has learned nothing useful.
        baseline = float(y_test.value_counts(normalize=True).max())
        metrics['accuracy'] = accuracy
        metrics['majority_baseline'] = baseline
        logger.info("Hold-out accuracy: %.3f (majority baseline %.3f)", accuracy, baseline)
        if accuracy <= baseline:
            logger.warning(
                "The model does not beat always predicting the majority class. "
                "Do not put this into production."
            )

    metrics['temperature'] = temperature
    model = fit(X, y, weights)

    importances = sorted(
        zip(feature_names, model.feature_importances_, strict=True),
        key=lambda pair: pair[1],
        reverse=True,
    )
    logger.info("Top features: %s", [f"{n}={v:.3f}" for n, v in importances[:5]])

    return model, metrics


def is_useful(metrics: dict, min_samples: int) -> bool:
    """Whether the model learned more than the most frequent direction.

    The lead has to exceed the standard error of the accuracy, otherwise every
    few retrainings a worthless model passes by chance. Its probabilities have
    to beat the shares of the directions before as well: the expected return and
    the confidence of a prediction come from them, not from the hits.
    """
    tests = metrics['test_samples']
    if not tests or metrics['train_samples'] + tests < min_samples:
        return False
    if metrics.get('log_loss_lead', math.inf) <= metrics.get('log_loss_lead_error', 0.0):
        return False
    accuracy = metrics['accuracy']
    standard_error = math.sqrt(accuracy * (1 - accuracy) / tests)
    return accuracy - metrics['majority_baseline'] > standard_error


def save_model(model, model_version: str, metrics: dict | None = None) -> Path:
    """Write the fitted model where PredictionAgent looks for it.

    ``metrics`` go into a file next to it, from which the agent reads the temperature.
    """
    model_dir = Path(settings.model_path)
    model_dir.mkdir(parents=True, exist_ok=True)
    model_path = model_dir / f"{model_version}.ubj"
    if model_path.parent != model_dir or "/" in model_version or "\\" in model_version:
        raise ValueError("Model version must be a filename stem")

    with TemporaryDirectory(dir=model_dir) as temporary_dir:
        temporary_path = Path(temporary_dir) / model_path.name
        model.save_model(temporary_path)
        details_path = Path(temporary_dir) / "details.json"
        # Without metrics the temperature of an earlier model must not stay
        details_path.write_text(json.dumps(
            {**(metrics or {}), "trained_at": datetime.now(UTC).isoformat()}, indent=2), encoding="utf-8")
        details_path.replace(model_path.with_suffix(".json"))
        temporary_path.replace(model_path)

    logger.info("Saved model to %s", model_path)
    return model_path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--days', type=int, default=180,
                        help='How far back to pull impact scores (default: 180)')
    parser.add_argument('--horizon', type=int, choices=sorted(HORIZON_SESSIONS.values()),
                        help='Train only the model for this many trading days (default: all)')
    parser.add_argument('--model-version', default='xgboost_v1.0',
                        help='Filename stem under MODEL_PATH (default: xgboost_v1.0)')
    parser.add_argument('--min-samples', type=int, default=DEFAULT_MIN_SAMPLES,
                        help=f'Warn below this many samples (default: {DEFAULT_MIN_SAMPLES})')
    parser.add_argument('--dry-run', action='store_true',
                        help='Train and report, but do not write the model')
    parser.add_argument('--only-if-useful', action='store_true',
                        help='Keep the current state unless there are enough samples and '
                             'the model beats the majority baseline')
    args = parser.parse_args()

    for name, sessions in HORIZON_SESSIONS.items():
        if args.horizon in (None, sessions):
            train_horizon(args, name, sessions)


def train_horizon(args, name: str, sessions: int) -> None:
    """Train, judge and save the model of one horizon."""
    logger.info("Building dataset (%d days, %s horizon)", args.days, name)
    df, feature_names = build_dataset(args.days, sessions)

    try:
        model, metrics = train(df, feature_names, args.min_samples, sessions)
    except SystemExit as reason:
        # Another horizon may have enough samples; asked for alone, it is an error
        if not args.only_if_useful and args.horizon is not None:
            raise
        logger.warning("No %s model trained: %s", name, reason)
        return

    if args.dry_run:
        logger.info("Dry run - model not saved. Metrics: %s", metrics)
        return

    if args.only_if_useful and not is_useful(metrics, args.min_samples):
        logger.info("%s model not saved, it is not useful yet. Metrics: %s", name, metrics)
        return

    save_model(model, f"{args.model_version}_{name}", metrics)
    logger.info(
        "Done. PredictionAgent will now use this model for %s predictions and label them "
        "'%s' instead of 'heuristic_v1'. Metrics: %s",
        name,
        args.model_version,
        metrics,
    )


if __name__ == "__main__":
    main()
