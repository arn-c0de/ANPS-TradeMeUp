"""
Prediction Performance Service
Tracks and validates predictions against actual market data
"""
import logging
import math
import uuid
from datetime import UTC, datetime

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.models.entities import Entity
from src.models.predictions import Prediction, PredictionOutcome
from src.services.market_data import MAX_SYMBOL_LENGTH, period_covering
from src.utils.prediction_math import (
    direction_was_correct,
    get_actual_direction,
    get_expected_return_pct,
    get_predicted_direction,
    is_within_return_interval,
)
from src.utils.warning_filters import silence_third_party_warnings

silence_third_party_warnings()

logger = logging.getLogger(__name__)

# Entities that stand for no security
NO_TICKERS = ('OTHER', 'UNKNOWN', 'N/A', 'NONE', 'TEST', 'HEALTH', 'TAO')


def _convert_to_python_type(value):
    """Convert NumPy/pandas types to Python native types for database compatibility.

    PostgreSQL doesn't automatically handle NumPy types, so we need to convert them.
    """
    if value is None:
        return None

    # Handle NumPy scalars (has .item() method)
    if hasattr(value, 'item'):
        return value.item()

    # Handle pandas Timestamp
    if hasattr(value, 'to_pydatetime'):
        return value.to_pydatetime()

    # Already a Python native type
    if isinstance(value, (int, float, bool, str)):
        return value

    # Try to convert to float for numeric values
    try:
        return float(value)
    except (ValueError, TypeError):
        return value


def previous_close(bars: pd.DataFrame) -> float | None:
    """Last known close before the newest bar, which may still be open and without a close."""
    closes = bars['Close'].iloc[:-1].dropna()
    return float(closes.iloc[-1]) if len(closes) else None


def range_since(bars: pd.DataFrame, current_price: float) -> tuple[float, float]:
    """Lowest and highest price since the close of the first bar, which is the entry.

    The high and low of that bar itself came before its close.
    """
    later, known = bars.iloc[1:], [bars['Close'].iloc[0], current_price]
    return (float(min([*known, *later['Low'].dropna()])), float(max([*known, *later['High'].dropna()])))


def naive_utc_index(bars: pd.DataFrame) -> pd.DatetimeIndex:
    """Times of the bars in UTC without a time zone.

    The frame itself stays as it is: it comes from a shared cache, and localizing
    it in place made every later call fail on an already-naive index.
    """
    index = bars.index
    return index.tz_convert("UTC").tz_localize(None) if getattr(index, "tz", None) is not None else index


def entry_index(bars: pd.DataFrame, predicted_at: datetime) -> int:
    """Position of the last session at or before a prediction, whose close is the entry; -1 if there is none.

    'nearest' picked the *next* day's close for anything predicted after 12h into
    the session day, measuring the return from a price of the future. Both sides
    are compared as naive UTC: converting first (rather than dropping tzinfo) keeps
    a prediction made late in the day from matching the wrong session.
    """
    if predicted_at.tzinfo:
        predicted_at = predicted_at.astimezone(UTC).replace(tzinfo=None)
    return int(naive_utc_index(bars).get_indexer([predicted_at], method='pad')[0])


def has_market_price(ticker: str) -> bool:
    """False for placeholders, and for crypto tickers, which start with $."""
    if ticker.startswith('$'):
        logger.debug(f"Skipping crypto ticker: {ticker}")
        return False
    if ticker.upper() in NO_TICKERS or len(ticker) > MAX_SYMBOL_LENGTH:
        logger.debug(f"Skipping invalid ticker: {ticker}")
        return False
    return True


def trade_result(predicted_direction: str, actual_direction: str, total_return: float) -> str:
    """Would buy/sell have worked?"""
    if predicted_direction == 'up':
        return "BUY worked" if total_return > 0 else "BUY failed"
    if predicted_direction == 'down':
        return "SELL/SHORT worked" if total_return < 0 else "SELL/SHORT failed"
    return "FLAT predicted" if actual_direction == 'flat' else "FLAT wrong"


class PredictionPerformanceService:
    """Service to track prediction performance against actual market data"""

    def __init__(self):
        # Use the shared market_data instance to centralize rate limiting
        from src.services.market_data import market_data as _global_market_data
        self.market_data = _global_market_data

    def get_prediction_performance(
        self,
        prediction: Prediction,
        entity: Entity
    ) -> dict | None:
        """
        Calculate prediction performance vs actual market data

        Args:
            prediction: Prediction object
            entity: Entity object

        Returns:
            Dict with performance metrics or None
        """
        # Bound before the try block: the except handler logs it, and an
        # AttributeError on `entity` would otherwise raise NameError there
        # and hide the original failure.
        ticker = getattr(entity, "entity_id", None)
        try:
            if not ticker:
                logger.debug("No ticker found for entity")
                return None

            if not has_market_price(ticker):
                return None

            # Get current price
            logger.debug(f"Fetching live price for {ticker}")
            current_data = self.market_data.get_live_price(ticker)
            if not current_data or not current_data.get('price'):
                logger.warning(f"❌ No live price data available for {ticker} - Check if ticker exists/is listed")
                return None

            current_price = current_data['price']
            logger.debug(f"Current price for {ticker}: ${current_price}")

            # Get historical data to find price at prediction time
            # Fetch data from prediction date to now
            if not prediction.created_at:
                logger.warning("No created_at timestamp for prediction")
                return None

            # Use timezone-aware datetime for PostgreSQL compatibility
            now = datetime.now(UTC)
            created_at = prediction.created_at if prediction.created_at.tzinfo else prediction.created_at.replace(tzinfo=UTC)
            days_since_prediction = (now - created_at).days
            # Buffer days, and at least the month the simulation needs for its
            # exit levels, so that both share one download.
            period = period_covering(max(days_since_prediction + 5, 30))

            logger.debug(f"Fetching {period} historical data for {ticker}")
            # Get historical data
            hist_data = self.market_data.get_historical_data(
                ticker,
                period=period,
                interval="1d"
            )

            if hist_data is None or hist_data.empty:
                logger.warning(f"❌ No historical data available for {ticker} (period={period}) - Check ticker validity or market data source")
                return None

            yesterday_price = previous_close(hist_data)
            # A session without a close gave a NaN return, stored as a wrong prediction
            hist_data = hist_data.dropna(subset=['Close'])
            if hist_data.empty:
                logger.warning("No closing prices for %s", ticker)
                return None

            logger.debug(f"Got {len(hist_data)} historical data points for {ticker}")

            closest_idx = entry_index(hist_data, created_at)
            if closest_idx < 0:
                logger.warning(f"❌ Could not find historical price near prediction date {created_at} for {ticker} - Insufficient historical data")
                return None

            prediction_price = hist_data.iloc[closest_idx]['Close']

            if not prediction_price or prediction_price <= 0:
                logger.warning(f"❌ Non-positive reference price for {ticker}: {prediction_price}")
                return None

            # Calculate returns
            total_return = ((current_price - prediction_price) / prediction_price) * 100

            # Get 24h performance
            if yesterday_price and yesterday_price > 0:
                return_24h = ((current_price - yesterday_price) / yesterday_price) * 100
            else:
                return_24h = None  # a single session has no day before

            # Determine if prediction was correct
            predicted_direction = get_predicted_direction(prediction, default='unknown')
            actual_direction = get_actual_direction(total_return, prediction)

            # Same rule as the final score at the end of the horizon. Comparing
            # the directions instead marked an "up" call with +0.5% as wrong
            # here and as correct once the horizon had ended.
            is_correct = bool(direction_was_correct(prediction, total_return))

            since_prediction = hist_data.iloc[closest_idx:]
            low, high = range_since(since_prediction, current_price)

            return {
                'ticker': ticker,
                'current_price': current_price,
                'currency': current_data.get('currency'),
                'prediction_price': prediction_price,
                'prediction_date': naive_utc_index(hist_data)[closest_idx],
                'total_return_pct': total_return,
                'return_24h_pct': return_24h,
                'expected_return_pct': get_expected_return_pct(prediction),
                'predicted_direction': predicted_direction,
                'actual_direction': actual_direction,
                'is_correct': is_correct,
                'within_confidence_interval': is_within_return_interval(prediction, total_return),
                'strategy_result': trade_result(predicted_direction, actual_direction, total_return),
                'days_since_prediction': days_since_prediction,
                'timestamp': datetime.now(UTC),
                # Additional data
                'high_since_prediction': high,
                'low_since_prediction': low,
                'volatility': since_prediction['Close'].pct_change().std() * 100,
            }

        except Exception as e:
            logger.error(f"Error calculating prediction performance for {ticker}: {type(e).__name__}: {e}")
            logger.debug("Full traceback:", exc_info=True)
            return None

    def get_batch_performance(
        self,
        predictions: list[Prediction],
        db_session: Session
    ) -> dict[str, dict]:
        """
        Get performance for multiple predictions

        Args:
            predictions: List of Prediction objects
            db_session: Database session to query entities

        Returns:
            Dict mapping prediction_id to performance data
        """
        results = {}
        # One query for all entities, not one per prediction
        entities = {
            entity.entity_id: entity for entity in db_session.scalars(
                select(Entity).where(Entity.entity_id.in_({pred.entity_id for pred in predictions}))
            )
        } if predictions else {}

        for pred in predictions:
            entity = entities.get(pred.entity_id)

            if not entity:
                continue

            perf = self.get_prediction_performance(pred, entity)
            if perf:
                results[str(pred.prediction_id)] = perf

        return results

    def get_prediction_accuracy_stats(
        self,
        predictions: list[Prediction],
        db_session: Session
    ) -> dict:
        """
        Calculate overall accuracy statistics for a set of predictions

        Args:
            predictions: List of predictions
            db_session: Database session

        Returns:
            Dict with accuracy metrics
        """
        results = self.get_batch_performance(predictions, db_session)

        if not results:
            return {
                'total': 0,
                'correct': 0,
                'accuracy': 0,
                'avg_return': 0,
                'win_rate': 0
            }

        correct = sum(1 for r in results.values() if r['is_correct'])
        # A short call wins when the price falls.
        winning_calls = sum(
            1 for r in results.values()
            if (r['predicted_direction'] == 'up' and r['total_return_pct'] > 0)
            or (r['predicted_direction'] == 'down' and r['total_return_pct'] < 0)
        )
        avg_return = sum(r['total_return_pct'] for r in results.values()) / len(results)
        # A flat call takes no position, so it can neither win nor lose
        directional_calls = sum(
            1 for r in results.values() if r['predicted_direction'] in ('up', 'down')
        )

        return {
            'total': len(results),
            'correct': correct,
            'accuracy': (correct / len(results)) * 100 if results else 0,
            'avg_return': avg_return,
            'win_rate': (winning_calls / directional_calls) * 100 if directional_calls else 0,
            'by_direction': self._stats_by_direction(results)
        }

    def _stats_by_direction(self, results: dict) -> dict:
        """Calculate stats broken down by predicted direction"""
        by_dir = {'up': [], 'down': [], 'flat': []}

        for perf in results.values():
            direction = perf['predicted_direction']
            if direction in by_dir:
                by_dir[direction].append(perf)

        stats = {}
        for direction, perfs in by_dir.items():
            if perfs:
                correct = sum(1 for p in perfs if p['is_correct'])
                stats[direction] = {
                    'count': len(perfs),
                    'correct': correct,
                    'accuracy': (correct / len(perfs)) * 100,
                    'avg_return': sum(p['total_return_pct'] for p in perfs) / len(perfs)
                }
            else:
                stats[direction] = {
                    'count': 0,
                    'correct': 0,
                    'accuracy': 0,
                    'avg_return': 0
                }

        return stats

    def save_prediction_performance(
        self,
        prediction_id: str,
        performance_data: dict,
        db_session: Session
    ) -> bool:
        """
        Save prediction performance to PredictionOutcome table

        Args:
            prediction_id: Prediction UUID
            performance_data: Performance metrics from get_prediction_performance
            db_session: Database session

        Returns:
            True if saved successfully
        """
        try:
            # Convert all values from NumPy/pandas types to Python native types
            actual_return_value = _convert_to_python_type(performance_data.get('total_return_pct'))
            # Saved as zero or NaN, an unknown return counts as a result and spoils the averages
            if actual_return_value is None or not math.isfinite(actual_return_value):
                logger.warning("Unknown return of prediction %s is not saved", prediction_id)
                return False
            actual_return_value = float(actual_return_value)
            is_correct_value = bool(performance_data.get('is_correct', False))

            # None when the prediction stores no p05/p95 interval
            within_interval = performance_data.get('within_confidence_interval')

            # Prediction error is |predicted - actual|. Storing |actual| instead
            # reported a large error for every accurate prediction of a big move.
            expected_return_value = _convert_to_python_type(
                performance_data.get('expected_return_pct')
            )
            error_value = (
                abs(float(expected_return_value) - actual_return_value)
                if expected_return_value is not None
                else abs(actual_return_value)
            )

            logger.info(f"💾 Saving to DB: prediction_id={prediction_id}, actual_return={actual_return_value}, is_correct={is_correct_value}")

            # Serialize saves for this prediction across the GUI and worker processes.
            locked_prediction = db_session.scalar(
                select(Prediction.prediction_id)
                .where(Prediction.prediction_id == prediction_id)
                .with_for_update()
            )
            if locked_prediction is None:
                db_session.rollback()
                return False

            existing = db_session.scalar(select(PredictionOutcome).where(
                PredictionOutcome.prediction_id == prediction_id
            ).limit(1))

            if existing:
                # Update existing - use proper SQLAlchemy update
                from sqlalchemy import update
                logger.info(f"📝 Updating existing outcome (current value: {existing.actual_return})")
                db_session.execute(
                    update(PredictionOutcome)
                    .where(PredictionOutcome.prediction_id == prediction_id)
                    .values(
                        actual_return=actual_return_value,
                        error=error_value,
                        direction_correct=is_correct_value,
                        within_confidence_interval=within_interval,
                        sharpe_contribution=0.0,
                        evaluation_timestamp=_convert_to_python_type(performance_data.get('timestamp', datetime.now(UTC)))
                    )
                )
                logger.info(f"✅ Updated existing outcome for prediction {prediction_id} with value {actual_return_value}")
            else:
                # Create new
                logger.info("📝 Creating new outcome")
                outcome = PredictionOutcome(
                    outcome_id=uuid.uuid4(),
                    prediction_id=prediction_id,
                    actual_return=actual_return_value,
                    error=error_value,
                    direction_correct=is_correct_value,
                    within_confidence_interval=within_interval,
                    sharpe_contribution=0,  # TODO: calculate
                    evaluation_timestamp=_convert_to_python_type(performance_data.get('timestamp', datetime.now(UTC))),
                    created_at=datetime.now(UTC)
                )
                db_session.add(outcome)
                logger.info(f"✅ Created new outcome for prediction {prediction_id} with value {actual_return_value}")

            db_session.commit()
            logger.info(f"💾 Committed changes to database for prediction {prediction_id}")
            return True

        except Exception as e:
            logger.error("Error saving prediction performance (%s)", type(e).__name__)
            db_session.rollback()
            return False

    def calculate_and_save_performance(self, engine, prediction_id: str) -> dict:
        """
        Combined method to calculate and save prediction performance

        Args:
            engine: SQLAlchemy engine
            prediction_id: Prediction UUID

        Returns:
            Dict with performance metrics
        """
        with Session(engine) as db:
            try:
                # Get prediction and entity
                prediction = db.scalar(select(Prediction).where(
                    Prediction.prediction_id == prediction_id
                ).limit(1))

                if not prediction:
                    logger.warning(f"Prediction {prediction_id} not found")
                    return {"status": "error", "error": "Prediction not found"}

                entity = db.scalar(select(Entity).where(
                    Entity.entity_id == prediction.entity_id
                ).limit(1))

                if not entity:
                    logger.warning(f"Entity {prediction.entity_id} not found")
                    return {"status": "error", "error": "Entity not found"}

                # Calculate performance
                performance = self.get_prediction_performance(prediction, entity)

                logger.info(f"📊 Performance calculated for {prediction_id}: {performance}")

                if not performance:
                    logger.warning(f"No performance data calculated for {prediction_id}")
                    return {"status": "no_data", "error": "No market data available"}

                logger.info(f"💾 Saving performance: total_return_pct={performance.get('total_return_pct')}, is_correct={performance.get('is_correct')}")

                # Save performance (this will commit internally)
                success = self.save_prediction_performance(prediction_id, performance, db)

                logger.info(f"✅ Save operation result for {prediction_id}: success={success}")

                if success:
                    return {
                        "status": "success",
                        "total_return_pct": performance.get('total_return_pct', 0),
                        "is_correct": performance.get('is_correct', False)
                    }
                else:
                    return {"status": "error", "error": "Failed to save performance"}

            except Exception as e:
                logger.error("Error calculating and saving performance (%s)", type(e).__name__)
                db.rollback()
                return {"status": "error", "error": "Failed to calculate or save performance"}


# Global instance
prediction_performance_service = PredictionPerformanceService()
