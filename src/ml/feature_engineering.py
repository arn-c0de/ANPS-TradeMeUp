"""Feature engineering for prediction models."""
import logging
import math
from datetime import datetime

import numpy as np
import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.models.analysis import ImpactScore, SurpriseScore
from src.models.entities import NewsEntityMapping
from src.models.processed_news import ProcessedNews
from src.services.entity_queries import predictable_entity_ids
from src.services.horizon_outcomes import (
    completed_bars,
    forward_return,
    naive_utc,
    normalize_daily_bars,
)
from src.services.market_data import market_data
from src.services.market_regime import latest_regime
from src.utils.prediction_math import FLAT_BAND_SIGMAS, FLAT_RETURN_TOLERANCE_PCT

logger = logging.getLogger(__name__)


class FeatureEngineer:
    """Feature engineering for ML models."""

    # Cap on rows pulled into a training dataset, spread over the whole period. The
    # newest ones alone covered a few days of a busy feed, too few to hold out a test.
    MAX_TRAINING_SAMPLES = 5000

    # History window fetched per ticker, for price features and training labels.
    PRICE_HISTORY_PERIOD = "1y"

    # Decay of the volatility estimate. Of several windows and decays, this one
    # described the returns of 26 stocks and ETFs over two years best.
    VOLATILITY_DECAY = 0.97

    # Price features need this many returns to mean anything.
    MIN_RETURNS_FOR_PRICE_FEATURES = 20

    def __init__(self, db: Session):
        """
        Initialize feature engineer.

        Args:
            db: Database session
        """
        self.db = db
        # One price history per ticker, for as long as this instance lives
        self._price_history: dict[str, pd.DataFrame | None] = {}

    def extract_features_for_prediction(
        self,
        entity_id: str,
        news_id: str,
        as_of_date: datetime,
        impact: ImpactScore | None = None,
        surprises_until: datetime | None = None,
    ) -> dict:
        """
        Extract features for a single prediction.

        Args:
            entity_id: Entity ticker
            news_id: News article ID
            as_of_date: Date to extract features
            impact: Impact score of the pair, looked up if omitted
            surprises_until: Ignore surprises scored later. Not for the backtest,
                which analyzes old articles long after their date

        Returns:
            Feature dictionary
        """
        features = {}

        try:
            # 1. Impact score features
            if impact is None:
                impact = self.db.scalar(select(ImpactScore).where(
                    ImpactScore.news_id == news_id,
                    ImpactScore.entity_id == entity_id
                ).limit(1))

            if impact:
                features['impact_score'] = impact.impact_score
                features['impact_confidence'] = impact.confidence
                features['expected_volatility'] = impact.expected_volatility_impact

                # Impact breakdown
                breakdown = impact.impact_breakdown or {}
                features['news_importance'] = breakdown.get('news_importance', 0.5)
                features['regime_sensitivity'] = breakdown.get('regime_sensitivity', 1.0)
                features['sector_sensitivity'] = breakdown.get('sector_sensitivity', 1.0)
                features['surprise_factor'] = breakdown.get('surprise_factor', 1.0)
            else:
                # Default values if no impact score
                features['impact_score'] = 0.5
                features['impact_confidence'] = 0.5
                features['expected_volatility'] = 0.0
                features['news_importance'] = 0.5
                features['regime_sensitivity'] = 1.0
                features['sector_sensitivity'] = 1.0
                features['surprise_factor'] = 1.0

            # 2. Sentiment features
            processed = self.db.get(ProcessedNews, impact.news_id if impact else news_id)

            if processed and processed.sentiment:
                features['sentiment_overall'] = processed.sentiment.get('overall', 0.0)
                features['sentiment_confidence'] = processed.sentiment.get('confidence', 0.5)
            else:
                features['sentiment_overall'] = 0.0
                features['sentiment_confidence'] = 0.5

            # One article can be good news for one company and bad for another
            entity_sentiment = ((impact.impact_breakdown or {}) if impact else {}).get('entity_sentiment')
            if entity_sentiment is not None:
                features['sentiment_overall'] = entity_sentiment

            # Event type (one-hot encoding)
            if processed:
                event_type = processed.event_type or 'other'
                features['event_earnings'] = 1 if event_type == 'earnings' else 0
                features['event_ma'] = 1 if event_type == 'm_and_a' else 0
                features['event_regulation'] = 1 if event_type == 'regulation' else 0
                features['event_macro'] = 1 if event_type == 'macro' else 0
            else:
                features['event_earnings'] = 0
                features['event_ma'] = 0
                features['event_regulation'] = 0
                features['event_macro'] = 0

            # 3. Surprise features
            # It belongs to the company that reported, not to others in the article
            surprise = self.db.scalar(select(SurpriseScore).join(
                NewsEntityMapping, NewsEntityMapping.news_id == SurpriseScore.news_id
            ).where(
                SurpriseScore.news_id == news_id,
                NewsEntityMapping.entity_id == entity_id,
                NewsEntityMapping.exposure_type == 'direct',
                *([] if surprises_until is None else [SurpriseScore.created_at <= surprises_until]),
            ).limit(1))

            if surprise and surprise.surprise_normalized is not None:
                features['has_surprise'] = 1
                features['surprise_magnitude'] = abs(surprise.surprise_normalized)
                features['surprise_direction'] = (
                    (surprise.surprise_normalized > 0) - (surprise.surprise_normalized < 0)
                )
            else:
                features['has_surprise'] = 0
                features['surprise_magnitude'] = 0.0
                features['surprise_direction'] = 0

            # 4. Regime features
            regime = latest_regime(self.db, as_of_date)

            if regime:
                reg_data = regime.regime or {}
                features['regime_volatility_high'] = 1 if reg_data.get('volatility') == 'high' else 0
                features['regime_trend_bear'] = 1 if reg_data.get('trend') in ('bear', 'strong_bear') else 0
                features['regime_risk_off'] = 1 if reg_data.get('risk_appetite') == 'risk_off' else 0

                # VIX level
                metadata = regime.regime_metadata or {}
                features['vix_level'] = metadata.get('vix_level', 20.0)
            else:
                features['regime_volatility_high'] = 0
                features['regime_trend_bear'] = 0
                features['regime_risk_off'] = 0
                features['vix_level'] = 20.0

            # 5. Price features
            features.update(self._price_features(entity_id, as_of_date))

            # 6. Time features
            features['news_age_hours'] = self._news_age_hours(impact, as_of_date)
            features['hour_of_day'] = as_of_date.hour
            features['day_of_week'] = as_of_date.weekday()

            return features

        except Exception as e:
            logger.error(f"Error extracting features: {e}")
            # Return default features
            return self._get_default_features()

    # A week; older articles are not analysed at all
    MAX_NEWS_AGE_HOURS = 168.0

    def _news_age_hours(self, impact: ImpactScore | None, as_of: datetime | None = None) -> float:
        """Age of the article at ``as_of``, in hours; without it, when its impact was scored.

        0.0 when unknown, and for scores from before the age was stored: those
        already contain the decay, which must not be applied a second time.
        """
        age = ((impact.impact_breakdown or {}) if impact else {}).get('news_age_hours')
        if not isinstance(age, (int, float)) or isinstance(age, bool):
            return 0.0
        scored_at = getattr(impact, 'created_at', None)
        if as_of and scored_at:
            # An article can wait for its prediction, and its effect fades meanwhile
            age += max(0.0, (as_of - scored_at).total_seconds() / 3600)
        return float(min(max(age, 0.0), self.MAX_NEWS_AGE_HOURS))

    def _price_features(self, ticker: str, as_of: datetime) -> dict:
        """Volatility and momentum from the sessions completed before ``as_of``.

        ``daily_volatility`` is a decimal fraction. Momentum is measured in
        standard deviations, so that a bond fund and a chip maker are comparable.
        All values are 0.0 when the history is missing or too short.
        """
        features = {'daily_volatility': 0.0, 'momentum_5d': 0.0, 'momentum_20d': 0.0}
        bars = self._get_price_history(ticker, self._price_history)
        if bars is None:
            return features

        closes = completed_bars(bars, as_of)['Close']
        closes = closes[closes > 0]
        returns = closes.pct_change().dropna()
        if len(returns) < self.MIN_RETURNS_FOR_PRICE_FEATURES:
            return features

        variance = (returns ** 2).ewm(alpha=1 - self.VOLATILITY_DECAY).mean().iloc[-1]
        volatility = math.sqrt(variance)
        if volatility <= 0:
            return features

        features['daily_volatility'] = volatility
        for sessions in (5, 20):
            move = closes.iloc[-1] / closes.iloc[-1 - sessions] - 1
            features[f'momentum_{sessions}d'] = float(move / (volatility * math.sqrt(sessions)))
        return features

    def _get_default_features(self) -> dict:
        """Get default feature values."""
        return {
            'impact_score': 0.5,
            'impact_confidence': 0.5,
            'expected_volatility': 0.0,
            'news_importance': 0.5,
            'regime_sensitivity': 1.0,
            'sector_sensitivity': 1.0,
            'surprise_factor': 1.0,
            'sentiment_overall': 0.0,
            'sentiment_confidence': 0.5,
            'event_earnings': 0,
            'event_ma': 0,
            'event_regulation': 0,
            'event_macro': 0,
            'has_surprise': 0,
            'surprise_magnitude': 0.0,
            'surprise_direction': 0,
            'regime_volatility_high': 0,
            'regime_trend_bear': 0,
            'regime_risk_off': 0,
            'vix_level': 20.0,
            'daily_volatility': 0.0,
            'momentum_5d': 0.0,
            'momentum_20d': 0.0,
            'news_age_hours': 0.0,
            'hour_of_day': 12,
            'day_of_week': 2
        }

    def create_training_dataset(
        self,
        start_date: datetime,
        end_date: datetime,
        horizon_days: int = 5
    ) -> pd.DataFrame:
        """
        Create training dataset with features and targets.

        Args:
            start_date: Start date for dataset
            end_date: End date for dataset
            horizon_days: Forward return horizon

        Returns:
            DataFrame with features and targets
        """
        logger.info(f"Creating training dataset from {start_date} to {end_date}")

        data = []
        skipped_no_label = 0

        # Get all impact scores in date range
        impact_scores = self.db.scalars(select(ImpactScore).where(
            ImpactScore.created_at >= start_date,
            ImpactScore.created_at <= end_date,
            ImpactScore.entity_id.in_(predictable_entity_ids())
        ).order_by(ImpactScore.created_at.desc())).all()

        logger.info(f"Found {len(impact_scores)} impact scores to process")

        # Labels first: a sample without a realised outcome is not training data, must
        # not use up the limit, and computing its features would be wasted work.
        labelled = []
        for impact in impact_scores:
            try:
                target_return = self._forward_return(
                    ticker=impact.entity_id,
                    as_of_date=impact.created_at,
                    horizon_days=horizon_days,
                    price_history=self._price_history,
                )
            except Exception as e:
                logger.error(f"Error labelling impact score: {e}")
                continue
            if target_return is None:
                skipped_no_label += 1
            else:
                labelled.append((impact, target_return))
        if len(labelled) > self.MAX_TRAINING_SAMPLES:
            logger.warning("Taking %d of %d labelled samples, evenly over the period",
                           self.MAX_TRAINING_SAMPLES, len(labelled))
            labelled = [labelled[place] for place in
                        np.linspace(0, len(labelled) - 1, self.MAX_TRAINING_SAMPLES).round().astype(int)]

        for impact, target_return in labelled:
            try:
                features = self.extract_features_for_prediction(
                    entity_id=impact.entity_id,
                    news_id=str(impact.news_id),
                    as_of_date=impact.created_at,
                    impact=impact,
                    surprises_until=impact.created_at,  # the live prediction could not know later ones
                )

                # Add identifiers
                features['news_id'] = str(impact.news_id)
                features['entity_id'] = impact.entity_id
                features['timestamp'] = impact.created_at

                # Realised return over the horizon, as a decimal fraction
                features['target_return'] = target_return
                features['target_direction'] = self._return_to_direction(
                    target_return, features.get('daily_volatility'), horizon_days
                )

                data.append(features)

            except Exception as e:
                logger.error(f"Error processing impact score: {e}")
                continue

        df = pd.DataFrame(data)
        logger.info(
            "Created dataset with %d samples (%d skipped: no realised %dd outcome yet)",
            len(df),
            skipped_no_label,
            horizon_days,
        )

        return df

    def _return_to_direction(
        self, return_fraction: float, daily_volatility: float | None = None, horizon_days: int = 1
    ) -> str:
        """Bucket a realised return into the up/flat/down label space.

        The band is the one predictions are scored with: FLAT_BAND_SIGMAS
        deviations of the stock over the horizon, from the volatility known
        before the article. Without a price history it is the fixed band.
        """
        if daily_volatility and daily_volatility > 0:
            threshold = FLAT_BAND_SIGMAS * daily_volatility * math.sqrt(horizon_days)
        else:
            threshold = FLAT_RETURN_TOLERANCE_PCT / 100.0
        if return_fraction > threshold:
            return 'up'
        if return_fraction < -threshold:
            return 'down'
        return 'flat'

    def _get_price_history(
        self,
        ticker: str,
        price_history: dict,
    ) -> pd.DataFrame | None:
        """Fetch (and memoise) a ticker's daily bars with a naive UTC index."""
        if ticker in price_history:
            return price_history[ticker]

        frame = None
        try:
            frame = normalize_daily_bars(market_data.get_historical_data(
                ticker, period=self.PRICE_HISTORY_PERIOD, interval="1d"
            ))
        except Exception as e:
            logger.debug(f"No price history for {ticker}: {e}")
        if frame is None:
            # Otherwise only the identical figures of unlike stocks would show it
            logger.warning("No price history for %s: its volatility is assumed", ticker)

        price_history[ticker] = frame
        return frame

    def _forward_return(
        self,
        ticker: str,
        as_of_date: datetime,
        horizon_days: int,
        price_history: dict,
    ) -> float | None:
        """Realised return from ``as_of_date`` over ``horizon_days`` sessions.

        Shared with the scoring of predictions, so that training labels and
        accuracy measure the same thing.

        Returns None when the ticker has no usable history, or when the
        horizon has not elapsed yet - an unlabelled sample is dropped rather
        than guessed at.
        """
        bars = self._get_price_history(ticker, price_history)
        # Without an earlier bar, the history starts late and the entry would be too
        if bars is None or naive_utc(as_of_date) < bars.index[0]:
            return None
        result = forward_return(bars, as_of_date, horizon_days)
        return result.fraction if result else None

    @staticmethod
    def get_feature_names() -> list[str]:
        """Get list of feature names for models."""
        return [
            'impact_score',
            'impact_confidence',
            'expected_volatility',
            'news_importance',
            'regime_sensitivity',
            'sector_sensitivity',
            'surprise_factor',
            'sentiment_overall',
            'sentiment_confidence',
            'event_earnings',
            'event_ma',
            'event_regulation',
            'event_macro',
            'has_surprise',
            'surprise_magnitude',
            'surprise_direction',
            'regime_volatility_high',
            'regime_trend_bear',
            'regime_risk_off',
            'vix_level',
            'daily_volatility',
            'momentum_5d',
            'momentum_20d',
            'news_age_hours',
            'hour_of_day',
            'day_of_week'
        ]
