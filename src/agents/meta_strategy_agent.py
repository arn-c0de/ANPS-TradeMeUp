"""Agent 7: Meta-Strategy Agent - Ensemble predictions from multiple models."""
import logging
import math
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select

from src.agents.confidence_calibration_agent import confidence_calibrator
from src.models.database import SessionLocal
from src.models.predictions import Prediction, PredictionOutcome
from src.services.entity_queries import most_mentioned_companies
from src.services.outcome_queries import predictions_with_outcomes
from src.utils.json_helpers import ensure_dict
from src.utils.prediction_math import (
    direction_from_probabilities,
    direction_was_correct,
    flat_band_pct,
    get_predicted_direction,
    get_return_sigma_pct,
    news_freshness,
    normal_return_distribution,
)

logger = logging.getLogger(__name__)

# Used when there is no scored history to rank models by.
DEFAULT_MODEL_WEIGHTS = {'xgboost_baseline': 1.0}

# Typical results every model starts with when its weight is calculated
PRIOR_PREDICTIONS = 20

# How far back to look for the per-model predictions that make up an ensemble.
ENSEMBLE_LOOKBACK_HOURS = 24

ENSEMBLE_MODEL_VERSION = 'meta_ensemble'

# An ensemble of one is a copy, which counts the same call twice in the simulation
# and in every statistic.
MIN_ENSEMBLE_INPUTS = 2


class MetaStrategyAgent:
    """
    Agent 7: Meta-Strategy Agent

    Responsibilities:
    - Ensemble predictions from multiple models
    - Weight models by historical performance
    - Provide final aggregated predictions
    - Track ensemble performance
    """

    def __init__(self):
        """
        Initialize meta-strategy agent.

        Note: Uses scoped sessions internally for better isolation.
        """
        self._model_weights = {}

    def calculate_model_weights(self, lookback_days: int = 30) -> dict[str, float]:
        """
        Calculate weights for each model based on historical performance.

        Args:
            lookback_days: Historical period to evaluate

        Returns:
            Dictionary of model_id -> weight
        """
        try:
            with SessionLocal() as db:
                cutoff = datetime.now(UTC) - timedelta(days=lookback_days)

                rows = predictions_with_outcomes(
                    db,
                    PredictionOutcome.horizon_resolved_at >= cutoff,
                    # The ensemble is never one of its own inputs.
                    Prediction.model_version != ENSEMBLE_MODEL_VERSION,
                )

            if not rows:
                # Default equal weights
                return DEFAULT_MODEL_WEIGHTS.copy()

            # Long horizons are harder or easier than short ones, whatever the model:
            # measure each model by what all of them achieve over the same horizons.
            horizon_hits: dict[str, list[bool]] = defaultdict(list)
            hits_of_model: dict[str, list[tuple[str, bool]]] = defaultdict(list)
            for prediction in rows:
                if prediction.actual_return is None:
                    continue
                hit = direction_was_correct(prediction, prediction.actual_return)
                horizon_hits[prediction.horizon].append(hit)
                hits_of_model[prediction.model_version].append((prediction.horizon, hit))

            usual = {horizon: sum(hits) / len(hits) for horizon, hits in horizon_hits.items()}
            total_hits = sum(map(sum, horizon_hits.values()))
            if not total_hits:
                # Every model scored zero: there is nothing to rank them by
                return DEFAULT_MODEL_WEIGHTS.copy()

            # A few typical predictions are added to each model, or one lucky hit of a
            # new model would outweigh a hundred results of another one
            typical = PRIOR_PREDICTIONS * total_hits / sum(map(len, horizon_hits.values()))
            accuracies = {
                model_id: (sum(hit for _, hit in results) + typical)
                          / (sum(usual[horizon] for horizon, _ in results) + typical)
                for model_id, results in hits_of_model.items()
            }
            # Normalised into weights that sum to 1
            total = sum(accuracies.values())

            weights = {model_id: acc / total for model_id, acc in accuracies.items()}

            self._model_weights = weights
            logger.info(f"Calculated model weights: {weights}")

            return weights
        except Exception as e:
            logger.error(f"Error calculating model weights: {e}")
            return DEFAULT_MODEL_WEIGHTS.copy()

    @staticmethod
    def _confidence_in(pred: Prediction, direction: str) -> float:
        """Probability a prediction gives to ``direction`` being scored as right.

        Its confidence is that of its own call: 80% for a fall are 20% for a rise.
        """
        own = get_predicted_direction(pred)
        if own == direction:
            return pred.confidence
        stored = ensure_dict(pred.direction_probabilities, {})
        if direction == 'flat':
            return stored.get('flat') or 0.0
        if own == 'flat':
            # Any gain counts for "up" and any loss for "down", so half of flat does
            return (stored.get(direction) or 0.0) + (stored.get('flat') or 0.0) / 2
        return 1.0 - pred.confidence

    @staticmethod
    def _aggregate(
        model_predictions: list[Prediction], weights: dict[str, float], now: datetime | None = None,
    ) -> tuple[dict, float, dict[str, float]]:
        """Combine predictions into (return distribution in %, confidence, direction probabilities).

        Probabilities are averaged, not counted as votes: a single 45% "up" call
        used to become a 100% one. The variance is that of the mixture, so the
        interval widens when the inputs disagree. With ``now``, a prediction counts
        less the older it is: the ensemble speaks of the time from now on, and most
        of what a call of yesterday morning expected has happened or not by now.
        """
        # A model with no measured history still gets a say, at the weight of an
        # average model. The weights are per model, not per prediction.
        fallback_weight = sum(weights.values()) / len(weights) if weights else 1.0
        raw_weights = [
            weights.get(pred.model_version, fallback_weight) * MetaStrategyAgent._freshness(pred, now)
            for pred in model_predictions
        ]

        # ``weights`` sums to 1 over all models, not over these predictions: one
        # model usually contributes several (one per article), others none.
        # Without normalising, three +2% calls added up to an ensemble of +6%.
        total_weight = sum(raw_weights)
        if total_weight > 0:
            normalized = [weight / total_weight for weight in raw_weights]
        else:
            normalized = [1.0 / len(model_predictions)] * len(model_predictions)

        ensemble_return = 0.0
        flat_band = 0.0
        second_moment = 0.0
        probabilities = {'up': 0.0, 'down': 0.0, 'flat': 0.0}

        for pred, weight in zip(model_predictions, normalized, strict=True):
            ensemble_return += pred.predicted_return * weight

            flat_band += flat_band_pct(pred) * weight
            sigma = get_return_sigma_pct(pred) or 0.0
            second_moment += (sigma ** 2 + pred.predicted_return ** 2) * weight

            # Unknown directions are ignored rather than raising: the stored
            # probabilities are free-form JSON and may carry other keys.
            stored = ensure_dict(pred.direction_probabilities, {})
            for direction in probabilities:
                probabilities[direction] += (stored.get(direction) or 0.0) * weight

        total = sum(probabilities.values())
        if total > 0:
            probabilities = {d: p / total for d, p in probabilities.items()}
        else:
            # No usable direction anywhere - say so instead of dividing by zero.
            probabilities = {'up': 1 / 3, 'down': 1 / 3, 'flat': 1 / 3}

        sigma = math.sqrt(max(0.0, second_moment - ensemble_return ** 2))
        distribution = normal_return_distribution(ensemble_return, sigma, is_percentage=True)
        # The band the averaged probabilities belong to, not one that grows with disagreement
        distribution['flat_band'] = flat_band
        direction = direction_from_probabilities(probabilities)
        ensemble_confidence = sum(
            MetaStrategyAgent._confidence_in(pred, direction) * weight
            for pred, weight in zip(model_predictions, normalized, strict=True))
        return distribution, ensemble_confidence, probabilities

    @staticmethod
    def _freshness(pred: Prediction, now: datetime | None) -> float:
        made_at = getattr(pred, 'created_at', None)
        if now is None or made_at is None:
            return 1.0
        made_at = made_at if made_at.tzinfo else made_at.replace(tzinfo=UTC)
        return news_freshness((now - made_at).total_seconds() / 3600)

    def create_ensemble_prediction(
        self,
        entity_id: str,
        horizon: str = '1d',
        weights: dict[str, float] | None = None,
        calibrate: Callable[[float], float] | None = None,
    ) -> Prediction | None:
        """
        Create ensemble prediction from multiple models.

        Args:
            entity_id: Entity to predict for
            horizon: Prediction horizon
            weights: Pre-computed output of :meth:`calculate_model_weights`. Pass
                it when building many ensembles - recomputing it per entity
                re-scans the full lookback window every single time.
            calibrate: Output of :func:`confidence_calibrator`. Simulations use the
                ensemble before the calibration phase reaches it, if it ever does.

        Returns:
            Ensemble prediction, or None if there is nothing new to combine
        """
        if weights is None:
            weights = self.calculate_model_weights()

        try:
            with SessionLocal() as db:
                cutoff = datetime.now(UTC) - timedelta(hours=ENSEMBLE_LOOKBACK_HOURS)

                model_predictions = db.scalars(select(Prediction).where(
                    Prediction.entity_id == entity_id,
                    Prediction.horizon == horizon,
                    Prediction.created_at >= cutoff,
                    Prediction.model_version != ENSEMBLE_MODEL_VERSION,
                )).all()

                if len(model_predictions) < MIN_ENSEMBLE_INPUTS:
                    logger.debug(f"Too few predictions to combine for {entity_id} ({horizon})")
                    return None

                # The pipeline runs every few minutes over a 24h window. Only
                # build a new ensemble once there is a newer input.
                last_ensemble_at = db.scalar(select(func.max(Prediction.created_at)).where(
                    Prediction.entity_id == entity_id,
                    Prediction.horizon == horizon,
                    Prediction.model_version == ENSEMBLE_MODEL_VERSION,
                ))
                newest_input_at = max(pred.created_at for pred in model_predictions)
                if last_ensemble_at is not None and last_ensemble_at >= newest_input_at:
                    logger.debug(f"Ensemble for {entity_id} ({horizon}) is up to date")
                    return None

                now = datetime.now(UTC)
                expected_return, ensemble_confidence, probabilities = self._aggregate(
                    model_predictions, weights, now
                )

                ensemble = Prediction(
                    entity_id=entity_id,
                    horizon=horizon,
                    timestamp=now,
                    model_version=ENSEMBLE_MODEL_VERSION,
                    direction_probabilities=probabilities,
                    expected_return=expected_return,
                    confidence=ensemble_confidence,
                    calibrated_confidence=calibrate(ensemble_confidence) if calibrate else None,
                    model_contributions={'model_weights': weights},
                    created_at=now
                )

                db.add(ensemble)
                db.commit()
                db.refresh(ensemble)
                db.expunge(ensemble)

            logger.info(
                f"Created ensemble prediction for {entity_id}: "
                f"{max(probabilities, key=probabilities.get)} ({expected_return['mean']:.4f}%)"
            )
            return ensemble
        except Exception as e:
            logger.error(f"Error creating ensemble prediction for {entity_id}: {e}")
            return None

    def process_batch(self, limit: int = 10) -> dict:
        """
        Create ensemble predictions for top entities.

        Args:
            limit: Number of entities to process

        Returns:
            Statistics
        """
        stats = {'processed': 0, 'skipped': 0, 'errors': 0}

        try:
            with SessionLocal() as db:
                top_entities = most_mentioned_companies(db, limit)

            logger.info(f"Creating ensemble predictions for {len(top_entities)} entities")

            # Computed once for the whole batch. Letting each call recompute it
            # re-ran a 30-day scan per entity.
            weights = self.calculate_model_weights()

            calibrate = confidence_calibrator()

            for entity_id in top_entities:
                # An entity with no recent per-model predictions is skipped,
                # not failed - there is simply nothing to ensemble yet.
                if self.create_ensemble_prediction(entity_id, '1d', weights=weights, calibrate=calibrate):
                    stats['processed'] += 1
                else:
                    stats['skipped'] += 1

            logger.info(f"Ensemble creation complete. Stats: {stats}")
            return stats
        except Exception as e:
            logger.error(f"Error in process_batch: {e}")
            return {'processed': 0, 'errors': 1, 'error': str(e)}

    def get_statistics(self) -> dict:
        """Get meta-strategy statistics."""
        try:
            with SessionLocal() as db:
                ensemble_count = db.scalar(select(func.count()).select_from(Prediction).where(
                    Prediction.model_version == ENSEMBLE_MODEL_VERSION
                ))

            return {
                'ensemble_predictions': ensemble_count,
                'current_model_weights': self._model_weights or self.calculate_model_weights()
            }
        except Exception as e:
            logger.error(f"Error getting statistics: {e}")
            return {'ensemble_predictions': 0, 'current_model_weights': {}}
