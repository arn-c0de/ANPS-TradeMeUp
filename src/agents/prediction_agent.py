"""
Agent 6: Market Prediction Agent - Generate predictions using ML models

OPTIMIZED VERSION:
- ✅ Scoped sessions with context manager (no shared session)
- ✅ Batch transactions (1 commit per batch instead of N)
- ✅ Proper error handling with rollback
- ✅ No session state leaks between batches
"""
import logging
import math
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import xgboost as xgb
from sqlalchemy import any_, cast, select
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Session

from src.agents.confidence_calibration_agent import ConfidenceCalibrationAgent
from src.config.settings import settings
from src.ml.feature_engineering import FeatureEngineer
from src.models.analysis import ImpactScore
from src.models.database import get_scoped_session
from src.models.entities import Entity
from src.models.predictions import Prediction
from src.models.processed_news import ProcessedNews
from src.services.entity_queries import awaits_prediction, is_predictable
from src.services.market_data import market_data
from src.utils.json_helpers import ensure_list
from src.utils.prediction_math import (
    FLAT_BAND_SIGMAS,
    FLAT_RETURN_TOLERANCE_PCT,
    direction_from_probabilities,
    news_freshness,
    normal_return_distribution,
)

logger = logging.getLogger(__name__)


def _normal_cdf(z: float) -> float:
    """Standard normal CDF. Avoids pulling in scipy for one function."""
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


class PredictionAgent:
    """
    Agent 6: Market Prediction & Ensemble Agent

    Responsibilities:
    - Generate predictions using ML models
    - Calculate direction probabilities
    - Estimate expected returns
    - Store predictions with confidence

    PERFORMANCE OPTIMIZATIONS:
    - Uses scoped sessions for isolation
    - Batch commits (creates all predictions in single transaction)
    - Continues processing even if individual items fail
    """

    # Recorded as model_version when no trained model is on disk, so that
    # heuristic output is never counted as model output.
    HEURISTIC_MODEL_VERSION = "heuristic_v1"

    # Trading days per horizon, used to scale both the expected move and the
    # width of its distribution.
    HORIZON_TRADING_DAYS = {'1d': 1, '5d': 5, '20d': 20}
    DEFAULT_HORIZON_DAYS = 5

    # Label spellings a trained classifier might use for each direction.
    CLASS_LABEL_ALIASES = {
        'down': 'down', '-1': 'down', 'bearish': 'down', '0': 'down',
        'flat': 'flat', 'neutral': 'flat', '1': 'flat',
        'up': 'up', 'bullish': 'up', '2': 'up',
    }

    # Confidence decays with horizon: a 20-day call is a weaker claim than a
    # 1-day one from the same signal. Multiplier applied to the raw score.
    HORIZON_CONFIDENCE_FACTOR = {'1d': 1.0, '5d': 0.92, '20d': 0.80}

    # Daily volatility of an average stock, as a decimal fraction. Used when a
    # ticker has no price history, and as the reference for the two moves below.
    ASSUMED_DAILY_VOLATILITY = 0.018

    # Keeps a halted ticker or a bad tick from producing absurd distributions.
    DAILY_VOLATILITY_RANGE = (0.001, 0.15)

    # Size of the move a full-impact, fully one-sided signal implies for an
    # average stock, as a decimal fraction at the default horizon. Applied
    # symmetrically to both directions - see _predict_with_heuristics.
    HEURISTIC_MOVE_PER_IMPACT = 0.05

    # How far sentiment and the surprise direction can each push the
    # up/down split. Their sum bounds the tilt into [-1, 1].
    SENTIMENT_TILT_WEIGHT = 0.7
    SURPRISE_TILT_WEIGHT = 0.3

    # Magnitude of the move implied by a fully confident directional call
    # from the trained classifier for an average stock, as a decimal fraction
    # at the default horizon. Symmetric by construction.
    MODEL_MOVE_PER_UNIT_EDGE = 0.03

    def __init__(self, model_version: str = "xgboost_v1.0"):
        """
        Initialize prediction agent.

        NOTE: No database session parameter!
        Sessions are created per-operation for isolation.

        Args:
            model_version: Model version to use
        """
        self.model_version = model_version

        # Define horizons
        self.horizons = ['1d', '5d', '20d']

        # One model per horizon: what follows from an article within a day says
        # little about the next month. Horizons without one use the heuristic.
        self.models = {horizon: self._load_model(horizon) for horizon in self.horizons}

    def _load_model(self, horizon: str) -> xgb.XGBClassifier | None:
        """
        Load the trained model of one horizon from disk.

        Returns:
            Loaded model or None
        """
        model_path = Path(settings.model_path) / f"{self.model_version}_{horizon}.ubj"

        if model_path.exists():
            try:
                model = xgb.XGBClassifier()
                model.load_model(model_path)
                expected = len(FeatureEngineer.get_feature_names())
                if model.n_features_in_ != expected:
                    logger.warning(
                        "Ignoring %s: trained on %d features instead of %d, train it again",
                        model_path, model.n_features_in_, expected,
                    )
                    return None
                logger.info(f"Loaded model from {model_path}")
                return model
            except Exception as e:
                logger.error(f"Error loading model: {e}")
                return None
        else:
            logger.info(f"No model at {model_path}, {horizon} predictions use heuristics")
            return None

    def _horizon_days(self, horizon: str) -> int:
        """Trading days covered by a horizon label."""
        return self.HORIZON_TRADING_DAYS.get(horizon, self.DEFAULT_HORIZON_DAYS)

    def _horizon_return_scale(self, horizon: str) -> float:
        """Scale factor applied to the expected move for a given horizon.

        News impact does not accumulate linearly with time - most of the move
        happens early and then decays. Square-root-of-time is the standard
        first approximation, normalised so the 5-day horizon (the pipeline's
        default) keeps the historical magnitude.
        """
        return math.sqrt(self._horizon_days(horizon) / self.DEFAULT_HORIZON_DAYS)

    def _horizon_adjusted_confidence(self, raw_confidence: float, horizon: str) -> float:
        """Damp confidence for longer horizons and keep it in a sane band."""
        factor = self.HORIZON_CONFIDENCE_FACTOR.get(horizon, 0.92)
        # Damp what the call claims beyond a coin flip. Multiplying the whole
        # value turned an even 20-day call into a confidence of 0.40.
        if raw_confidence > 0.5:
            raw_confidence = 0.5 + (raw_confidence - 0.5) * factor
        return float(np.clip(raw_confidence, 0.30, 0.95))

    def _daily_volatility(self, features: dict) -> float:
        """Daily volatility of the ticker, or that of an average stock if unknown."""
        volatility = features.get('daily_volatility') or self.ASSUMED_DAILY_VOLATILITY
        return float(np.clip(volatility, *self.DAILY_VOLATILITY_RANGE))

    def _move_scale(self, features: dict, horizon: str) -> float:
        """Factor from the move of an average stock over 5 days to this ticker and horizon.

        The same news moves a bond fund far less than a chip maker.
        """
        relative = self._daily_volatility(features) / self.ASSUMED_DAILY_VOLATILITY
        return relative * self._horizon_return_scale(horizon)

    def _build_return_distribution(
        self, expected_mean: float, horizon: str, daily_volatility: float
    ) -> dict:
        """Build the expected-return payload around ``expected_mean``.

        The quantiles used to be fixed +/-0.01 offsets, which carried no
        distributional information and were identical for every horizon. They
        are now derived from the ticker's volatility scaled by sqrt(time).
        Values are decimal fractions (0.02 == 2%).
        """
        sigma = self._horizon_sigma(horizon, daily_volatility)
        return normal_return_distribution(expected_mean, sigma, is_percentage=False)

    def _map_class_probabilities(self, model, probas) -> dict:
        """Map a model's probability vector onto up/flat/down.

        Reads the model's own ``classes_`` rather than assuming the column
        order is [down, flat, up]. A model trained with a different label
        order would otherwise have every direction silently inverted.
        """
        direction_probabilities = {'down': 0.0, 'flat': 0.0, 'up': 0.0}

        classes = getattr(model, 'classes_', None)
        if classes is not None and len(classes) == len(probas):
            matched = False
            labels = [str(label).lower() for label in classes]
            aliases = self.CLASS_LABEL_ALIASES
            if '-1' in labels:
                # Signed labels: here 0 is flat and 1 is up, not down and flat.
                aliases = {**aliases, '0': 'flat', '1': 'up'}
            for label, probability in zip(labels, probas, strict=True):
                key = aliases.get(label)
                if key:
                    direction_probabilities[key] = float(probability)
                    matched = True
            if matched:
                return direction_probabilities

        # No usable classes_: fall back to the documented order, but say so.
        logger.warning(
            "Model exposes no recognisable classes_ (%r); assuming [down, flat, up]",
            classes,
        )
        order = ['down', 'flat', 'up']
        for key, probability in zip(order, probas, strict=False):
            direction_probabilities[key] = float(probability)
        return direction_probabilities

    def _predict_with_model(self, features: dict, feature_engineer: FeatureEngineer, horizon: str) -> dict:
        """
        Generate prediction using trained model.

        Args:
            features: Feature dictionary
            feature_engineer: Feature engineer instance
            horizon: Prediction horizon ('1d', '5d', '20d')

        Returns:
            Prediction results
        """
        model = self.models.get(horizon)
        if model is None:
            return self._predict_with_heuristics(features, horizon)

        try:
            # Convert features to array
            feature_names = feature_engineer.get_feature_names()
            X = np.array([[features.get(f, 0.0) for f in feature_names]])

            # Get probabilities
            probas = model.predict_proba(X)[0]
            direction_probabilities = self._map_class_probabilities(model, probas)

            # Expected return, scaled to ticker and horizon (see _move_scale).
            # Driven by the model's directional edge, with the same magnitude
            # on both legs: the previous +0.03 / -0.02 pair meant even a
            # perfectly undecided model returned a positive expected move.
            edge = direction_probabilities['up'] - direction_probabilities['down']
            base_mean = edge * self.MODEL_MOVE_PER_UNIT_EDGE
            expected_mean = base_mean * self._move_scale(features, horizon)

            # Feature importance (if available)
            if hasattr(model, 'feature_importances_'):
                importances = model.feature_importances_
                key_drivers = [
                    {'driver': feature_names[i], 'importance': float(importances[i])}
                    for i in np.argsort(importances)[-5:][::-1]
                ]
            else:
                key_drivers = []

            # Any gain is right for "up" and any loss for "down" (see
            # _probability_call_is_right), so half of the flat outcomes count as well
            direction = direction_from_probabilities(direction_probabilities)
            confidence = direction_probabilities[direction]
            if direction != 'flat':
                confidence += direction_probabilities['flat'] / 2

            return {
                'direction_probabilities': direction_probabilities,
                'expected_return': self._build_return_distribution(
                    expected_mean, horizon, self._daily_volatility(features)
                ),
                'confidence': self._horizon_adjusted_confidence(float(confidence), horizon),
                'key_drivers': key_drivers,
                'source': 'model',
            }

        except Exception as e:
            logger.error(f"Error in model prediction: {e}")
            return self._predict_with_heuristics(features, horizon)

    def _directional_tilt(self, features: dict) -> float:
        """Signed lean of the heuristic, in [-1, 1]; +1 is fully bullish.

        Only signed features belong here. ``impact_score`` is deliberately
        absent: it measures how much an article matters, not whether it is
        good or bad news, and adding it to the bullish side made a
        maximally negative story predict a rise.
        """
        sentiment = float(features.get('sentiment_overall', 0.0))

        # surprise_direction is -1/0/+1; weight it by how big the surprise was
        # so a marginal beat does not count the same as a large one.
        surprise_direction = float(features.get('surprise_direction', 0.0))
        surprise_magnitude = float(features.get('surprise_magnitude', 0.0))
        surprise = np.clip(surprise_direction, -1.0, 1.0) * np.clip(
            surprise_magnitude, 0.0, 1.0
        )

        tilt = (
            self.SENTIMENT_TILT_WEIGHT * np.clip(sentiment, -1.0, 1.0)
            + self.SURPRISE_TILT_WEIGHT * surprise
        )
        return float(np.clip(tilt, -1.0, 1.0))

    def _horizon_sigma(self, horizon: str, daily_volatility: float) -> float:
        """Standard deviation of the return over ``horizon``, as a fraction."""
        return daily_volatility * math.sqrt(self._horizon_days(horizon))

    def _direction_probabilities_from_distribution(
        self, expected_mean: float, horizon: str, daily_volatility: float
    ) -> dict:
        """Derive up/flat/down from a normal return distribution.

        'flat' is not a free parameter: it is the probability that the move
        lands inside the tolerance band that :mod:`src.utils.prediction_math`
        uses when deciding whether a prediction was right. Choosing it
        independently, as this agent used to, meant the stated probabilities
        and the scoring rule disagreed - a prediction could be graded against
        a band it had never priced.
        """
        sigma = self._horizon_sigma(horizon, daily_volatility)
        band = FLAT_BAND_SIGMAS * sigma

        if sigma <= 0:
            band = FLAT_RETURN_TOLERANCE_PCT / 100.0
            # Degenerate, but do not divide by zero: everything is the mean.
            if expected_mean > band:
                return {'up': 1.0, 'flat': 0.0, 'down': 0.0}
            if expected_mean < -band:
                return {'up': 0.0, 'flat': 0.0, 'down': 1.0}
            return {'up': 0.0, 'flat': 1.0, 'down': 0.0}

        down = _normal_cdf((-band - expected_mean) / sigma)
        up = 1.0 - _normal_cdf((band - expected_mean) / sigma)
        flat = max(0.0, 1.0 - up - down)

        total = up + flat + down
        return {
            'up': float(up / total),
            'flat': float(flat / total),
            'down': float(down / total),
        }

    def _probability_call_is_right(
        self, direction_probabilities: dict, expected_mean: float, horizon: str,
        daily_volatility: float,
    ) -> float:
        """Probability that the most likely direction is scored as correct.

        Follows ``prediction_math.direction_was_correct``: "up" is right for
        any gain, "down" for any loss, "flat" inside the tolerance band.
        """
        direction = direction_from_probabilities(direction_probabilities)
        if direction == 'flat':
            return float(direction_probabilities['flat'])
        sigma = self._horizon_sigma(horizon, daily_volatility)
        if sigma <= 0:
            return 1.0
        signed_mean = expected_mean if direction == 'up' else -expected_mean
        return _normal_cdf(signed_mean / sigma)

    def _predict_with_heuristics(self, features: dict, horizon: str) -> dict:
        """
        Generate prediction using simple heuristics (when no model).

        Args:
            features: Feature dictionary
            horizon: Prediction horizon ('1d', '5d', '20d')

        Returns:
            Prediction results
        """
        # Impact says how big the move is, not which way it goes. Sentiment
        # and the surprise direction are the only signed inputs available, so
        # they set the direction while impact scales the size of the move.
        impact = float(features.get('impact_score', 0.5))
        tilt = self._directional_tilt(features)

        # What is left of the effect at the age of the article
        freshness = news_freshness(features.get('news_age_hours'))

        expected_mean = (
            tilt * impact * freshness * self.HEURISTIC_MOVE_PER_IMPACT
            * self._move_scale(features, horizon)
        )
        volatility = self._daily_volatility(features)

        # Read the direction probabilities off the same distribution the
        # expected return describes, rather than inventing a second, unrelated
        # set of numbers. They now also agree with how the prediction is later
        # graded: prediction_math classifies a realised move as flat inside
        # the same tolerance band.
        direction_probabilities = self._direction_probabilities_from_distribution(
            expected_mean, horizon, volatility
        )

        # Key drivers (heuristic)
        key_drivers = [
            {'driver': 'impact_score', 'importance': 0.40},
            {'driver': 'sentiment_overall', 'importance': 0.30},
            {'driver': 'surprise_direction', 'importance': 0.20},
            {'driver': 'regime_sensitivity', 'importance': 0.10}
        ]

        # Confidence is the probability that the call turns out right, read off
        # the same distribution. The former score (0.40 plus small bonuses for
        # impact and edge) stayed below the 0.55 the simulator asks for even
        # for a clear signal, and meant nothing the calibration could check.
        confidence = np.clip(
            self._probability_call_is_right(
                direction_probabilities, expected_mean, horizon, volatility
            ),
            0.40, 0.85,
        )

        return {
            'direction_probabilities': direction_probabilities,
            'expected_return': self._build_return_distribution(expected_mean, horizon, volatility),
            'confidence': self._horizon_adjusted_confidence(float(confidence), horizon),
            'key_drivers': key_drivers,
            'source': 'heuristic',
        }

    def generate_prediction(
        self,
        entity_id: str,
        news_id: str,
        horizon: str = '5d'
    ) -> Prediction | None:
        """
        Generate a single prediction for an entity based on a news article.

        PUBLIC API: Use this for single predictions with auto-commit.
        For batch processing, use process_batch() instead.

        Args:
            entity_id: Entity ticker/identifier
            news_id: UUID of news article
            horizon: Prediction horizon ('1d', '5d', '20d')

        Returns:
            Prediction object or None if failed
        """
        with get_scoped_session() as db:
            try:
                # Get impact score for this news
                impact = db.scalar(select(ImpactScore).where(
                    ImpactScore.news_id == news_id,
                    ImpactScore.entity_id == entity_id
                ).limit(1))

                if not impact:
                    logger.warning(f"No impact score found for {entity_id}/{news_id}")
                    return None

                # Create feature engineer
                feature_engineer = FeatureEngineer(db)

                # Generate prediction
                prediction = self._generate_prediction_no_commit(
                    db=db,
                    feature_engineer=feature_engineer,
                    entity_id=entity_id,
                    news_id=news_id,
                    horizon=horizon,
                    impact=impact
                )

                if prediction:
                    db.add(prediction)
                    db.commit()
                    logger.info(f"✓ Created prediction for {entity_id} ({horizon})")
                    return prediction
                else:
                    return None

            except Exception as e:
                logger.error(f"Error generating prediction: {e}")
                db.rollback()
                return None

    def process_batch(self, limit: int = 20) -> dict:
        """
        Generate predictions for high-impact news.

        PERFORMANCE: Single transaction for entire batch (30x faster)
        SAFETY: Isolated session with automatic cleanup
        STABILITY: Continues processing even if individual items fail

        Args:
            limit: Maximum number of impact scores to process

        Returns:
            Statistics dictionary
        """
        # Download prices in parallel, and before the batch opens its transaction
        with get_scoped_session() as db:
            tickers = {i.entity_id for i in self._find_impact_without_predictions(db, limit)}
        market_data.warm_up(tickers, period=FeatureEngineer.PRICE_HISTORY_PERIOD)
        calibrate = self._confidence_calibrator() if tickers else None

        # Use scoped session for isolation
        with get_scoped_session() as db:
            # Create feature engineer with this session
            feature_engineer = FeatureEngineer(db)

            # Find high-impact scores without predictions
            impact_scores = self._find_impact_without_predictions(db, limit)

            stats = {
                'processed': 0,
                'predictions_created': 0,
                'skipped_low_confidence': 0,
                'errors': 0
            }

            if not impact_scores:
                logger.info("No impact scores to process for predictions")
                return stats

            logger.info(f"Generating predictions for {len(impact_scores)} impact scores")

            all_predictions = []

            # Horizon coverage for the selected impacts, in one query.
            covered = self._existing_horizons_by_news(db, impact_scores)

            # Keep a reference to these rows: db.get() then finds them in the
            # session instead of querying once per impact.
            preloaded = list(db.scalars(select(Entity).where(
                Entity.entity_id.in_({impact.entity_id for impact in impact_scores})
            )))
            preloaded += db.scalars(select(ProcessedNews).where(
                ProcessedNews.news_id.in_({impact.news_id for impact in impact_scores})
            ))

            # Process all impact scores WITHOUT committing
            for impact in impact_scores:
                try:
                    # Reuse the coverage map built during selection instead of
                    # reloading every prediction for this entity a second time.
                    existing_horizons = covered.get(
                        (impact.entity_id, str(impact.news_id)), set()
                    )

                    # The features describe the article, not the horizon. They are those
                    # of now: the prediction counts from now, however long it waited.
                    features = feature_engineer.extract_features_for_prediction(
                        entity_id=impact.entity_id,
                        news_id=str(impact.news_id),
                        as_of_date=datetime.now(UTC),
                        impact=impact
                    )

                    # Generate predictions for missing horizons
                    for horizon in self.horizons:
                        if horizon in existing_horizons:
                            continue  # Skip if already exists

                        # Generate prediction (without commit)
                        prediction = self._generate_prediction_no_commit(
                            db,
                            feature_engineer,
                            entity_id=impact.entity_id,
                            news_id=str(impact.news_id),
                            horizon=horizon,
                            impact=impact,
                            features=features
                        )

                        if prediction:
                            if calibrate:
                                prediction.calibrated_confidence = calibrate(prediction.confidence)
                            all_predictions.append(prediction)
                            stats['predictions_created'] += 1

                    stats['processed'] += 1

                except Exception as e:
                    # Log error but CONTINUE processing other items
                    logger.error(f"Error processing impact {impact.score_id}: {e}")
                    stats['errors'] += 1
                    continue

            # ✅ CRITICAL: Bulk save all predictions
            if all_predictions:
                db.bulk_save_objects(all_predictions)
                logger.info(f"Bulk saved {len(all_predictions)} predictions")

            # ✅ SINGLE COMMIT for entire batch
            # (Happens automatically in context manager on success)

            logger.info(f"Prediction generation complete. Stats: {stats}")
            return stats

    @staticmethod
    def _confidence_calibrator():
        """Function that calibrates a confidence, or None if that is switched off.

        Simulations are made right after the predictions, long before the
        calibration phase, which also covers only the newest few.
        """
        if not settings.enable_calibration:
            return None
        agent = ConfidenceCalibrationAgent()
        calibration = agent.calculate_calibration_error(lookback_days=90)
        if 'error' in calibration:
            return None
        return lambda confidence: agent.calibrate_confidence(confidence, calibration=calibration)

    def _find_impact_without_predictions(
        self,
        db: Session,
        limit: int
    ) -> list[ImpactScore]:
        """
        Find high-impact scores without predictions.

        Args:
            db: Database session
            limit: Maximum number to return

        Returns:
            List of ImpactScore objects
        """
        # Get high-impact scores that are recent (last 7 days)
        # Use UTC to match impact score timestamps
        cutoff_date = datetime.now(UTC) - timedelta(days=7)

        # Use configurable threshold (default 0.4, can be lowered to 0.3 for more predictions)
        min_impact_threshold = settings.min_prediction_impact_threshold

        impact_scores = db.scalars(select(ImpactScore).where(
            *awaits_prediction(cutoff_date)
        ).order_by(
            ImpactScore.created_at.desc()  # Newest first
        ).limit(limit * 5)).all()  # Get more candidates for filtering

        if not impact_scores:
            logger.info(f"No high-impact scores found (impact >= {min_impact_threshold})")
            return []

        logger.info(f"Found {len(impact_scores)} high-impact scores to check")

        # Build the coverage map once for every candidate entity. This used to
        # be a query per candidate per horizon - roughly 300 round trips, each
        # loading every prediction the entity ever had.
        covered = self._existing_horizons_by_news(db, impact_scores)

        # Filter out those that already have predictions for ALL horizons
        to_predict = []
        all_horizons = set(self.horizons)

        for impact in impact_scores:
            key = (impact.entity_id, str(impact.news_id))
            missing_horizons = all_horizons - covered.get(key, set())
            if missing_horizons:
                logger.debug(f"Entity {impact.entity_id} missing predictions for {missing_horizons}")
                to_predict.append(impact)
                if len(to_predict) >= limit:
                    break

        logger.info(f"Found {len(to_predict)} impact scores needing predictions")
        return to_predict

    def _existing_horizons_by_news(self, db: Session, impacts: list[ImpactScore]) -> dict:
        """Map (entity_id, news_id) -> set of horizons already predicted.

        One query for all impacts. Only predictions that reference one of their
        articles are read, through the GIN index on related_news_ids; reading
        everything an entity ever had grew with the age of the database.
        """
        if not impacts:
            return {}

        articles = {str(impact.news_id) for impact in impacts}
        rows = db.execute(select(
            Prediction.entity_id,
            Prediction.horizon,
            Prediction.related_news_ids,
        ).where(
            Prediction.entity_id.in_({impact.entity_id for impact in impacts}),
            Prediction.related_news_ids.contains(
                any_(cast([[news_id] for news_id in articles], ARRAY(JSONB)))
            ),
        )).all()

        covered: dict[tuple, set] = {}
        for entity_id, horizon, related_news_ids in rows:
            for news_id in ensure_list(related_news_ids, []):
                covered.setdefault((entity_id, str(news_id)), set()).add(horizon)
        return covered

    def _generate_prediction_no_commit(
        self,
        db: Session,
        feature_engineer: FeatureEngineer,
        entity_id: str,
        news_id: str,
        horizon: str,
        impact: ImpactScore,
        features: dict | None = None
    ) -> Prediction | None:
        """
        Generate prediction for entity WITHOUT committing.

        This allows batching multiple predictions into a single transaction.

        Args:
            db: Database session
            feature_engineer: Feature engineer instance
            entity_id: Entity ticker
            news_id: News article ID
            horizon: Prediction horizon (1d, 5d, 20d)
            impact: ImpactScore object
            features: Extracted features, computed if omitted

        Returns:
            Prediction object (not yet committed) or None
        """
        try:
            # Check if entity exists
            entity = db.get(Entity, entity_id)
            if not entity:
                logger.warning(f"Entity {entity_id} not found")
                return None
            if not is_predictable(entity):
                logger.debug(f"News sentiment says nothing about the price of {entity_id}")
                return None

            # Only predict if impact score is significant
            # Use configurable threshold (default 0.4, can be lowered to 0.3 for more predictions)
            min_impact_threshold = settings.min_prediction_impact_threshold
            if impact.impact_score < min_impact_threshold:
                logger.debug(f"Impact score too low ({impact.impact_score:.2f} < {min_impact_threshold}), skipping prediction")
                return None

            # Extract features
            if features is None:
                features = feature_engineer.extract_features_for_prediction(
                    entity_id=entity_id,
                    news_id=news_id,
                    as_of_date=datetime.now(UTC),
                    impact=impact
                )

            # Generate prediction
            result = self._predict_with_model(features, feature_engineer, horizon)

            # Record which path actually produced this. Labelling a heuristic
            # as the XGBoost model made the performance monitor and the A/B
            # tests compare something that never ran.
            source = result.get('source', 'heuristic')
            if source == 'model':
                model_version = self.model_version
                model_contributions = {self.model_version: 1.0}
            else:
                model_version = self.HEURISTIC_MODEL_VERSION
                model_contributions = {self.HEURISTIC_MODEL_VERSION: 1.0}

            # Create prediction record
            prediction = Prediction(
                prediction_id=uuid.uuid4(),
                entity_id=entity_id,
                timestamp=impact.created_at,
                horizon=horizon,
                direction_probabilities=result['direction_probabilities'],
                expected_return=result['expected_return'],
                confidence=result['confidence'],
                model_contributions=model_contributions,
                key_drivers=result['key_drivers'],
                model_version=model_version,
                related_news_ids=[news_id],
                created_at=datetime.now(UTC)
            )

            logger.debug(
                f"Generated prediction for {entity_id} ({horizon}): "
                f"up={result['direction_probabilities']['up']:.2f}, "
                f"expected_return={result['expected_return']['mean']:.3f}"
            )

            return prediction

        except Exception as e:
            logger.error(f"Error generating prediction for {entity_id}/{news_id}: {e}", exc_info=True)
            return None

    def get_statistics(self) -> dict:
        """
        Get prediction statistics.

        Uses scoped session for isolation.
        """
        from sqlalchemy import func

        with get_scoped_session() as db:
            total_predictions = db.scalar(select(func.count()).select_from(Prediction))

            # Count by horizon
            by_horizon = db.execute(select(
                Prediction.horizon,
                func.count(Prediction.prediction_id).label('count'),
                func.avg(Prediction.confidence).label('avg_confidence')
            ).group_by(Prediction.horizon)).all()

            # High confidence predictions (>= 0.7)
            high_confidence = db.scalar(select(func.count()).select_from(Prediction).where(
                Prediction.confidence >= 0.7
            ))

            return {
                'total_predictions': total_predictions,
                'high_confidence_count': high_confidence,
                'by_horizon': {
                    horizon: {'count': count, 'avg_confidence': float(avg_conf)}
                    for horizon, count, avg_conf in by_horizon
                }
            }
