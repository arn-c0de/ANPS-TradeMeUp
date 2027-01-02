"""API endpoints for predictions."""
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import Numeric, case, cast, func, select

from src.api.database import ApiSession
from src.api.date_range import DateBound, range_bounds
from src.api.parameters import DatabaseText
from src.models.entities import Entity
from src.models.predictions import Prediction
from src.utils.json_helpers import ensure_dict
from src.utils.prediction_math import direction_from_probabilities

router = APIRouter(prefix="/predictions", tags=["predictions"])


class PredictionResponse(BaseModel):
    """Response model for predictions."""
    prediction_id: str
    entity_id: str
    entity_name: str | None = None
    timestamp: datetime  # when it was made; its horizon starts here
    horizon: str
    direction_probabilities: dict
    expected_return: dict
    confidence: float
    model_version: str

    model_config = ConfigDict(from_attributes=True)


@router.get("/", response_model=list[PredictionResponse])
def list_predictions(
    db: ApiSession,
    entity_id: Annotated[DatabaseText | None, Query(max_length=50, description="Filter by entity")] = None,
    min_confidence: Annotated[float, Query(ge=0.0, le=1.0, description="Minimum confidence")] = 0.0,
    horizon: Annotated[DatabaseText | None, Query(max_length=10, description="Filter by horizon (1d, 5d, 20d)")] = None,
    start_date: Annotated[DateBound | None, Query(description="Start date")] = None,
    end_date: Annotated[DateBound | None, Query(description="End date (a plain date includes that day)")] = None,
    limit: Annotated[int, Query(ge=1, le=200, description="Maximum results")] = 50,
):
    """
    List predictions with optional filters.

    - **entity_id**: Filter by specific entity/ticker
    - **min_confidence**: Minimum confidence threshold
    - **horizon**: Prediction horizon (1d, 5d, 20d)
    - **start_date**: Start date for filtering
    - **end_date**: End date for filtering
    - **limit**: Maximum number of results
    """
    start, end = range_bounds(start_date, end_date)
    stmt = select(
        Prediction.prediction_id, Prediction.entity_id, Entity.entity_name, Prediction.created_at,
        Prediction.horizon, Prediction.direction_probabilities, Prediction.expected_return,
        Prediction.confidence, Prediction.model_version,
    ).outerjoin(Entity, Prediction.entity_id == Entity.entity_id)

    # Apply filters
    if entity_id:
        stmt = stmt.where(Prediction.entity_id == entity_id)

    if min_confidence > 0:
        stmt = stmt.where(Prediction.confidence >= min_confidence)

    if horizon:
        stmt = stmt.where(Prediction.horizon == horizon)

    if start is not None:
        stmt = stmt.where(Prediction.created_at >= start)

    if end is not None:
        stmt = stmt.where(Prediction.created_at <= end)

    predictions = db.execute(
        stmt.order_by(Prediction.created_at.desc(), Prediction.prediction_id).limit(limit)
    )

    return [
        PredictionResponse(
            prediction_id=str(pred.prediction_id),
            entity_id=pred.entity_id,
            entity_name=pred.entity_name,
            timestamp=pred.created_at,
            horizon=pred.horizon,
            # ensure_dict: JSONB columns can come back as strings on rows
            # carried over from the SQLite era, which would fail validation.
            direction_probabilities=ensure_dict(pred.direction_probabilities, {}),
            expected_return=ensure_dict(pred.expected_return, {}),
            confidence=pred.confidence,
            model_version=pred.model_version
        )
        for pred in predictions
    ]


@router.get("/{prediction_id}", response_model=PredictionResponse)
def get_prediction(
    prediction_id: UUID,
    db: ApiSession
):
    """Get detailed information for a specific prediction."""
    prediction = db.scalars(
        select(Prediction).where(Prediction.prediction_id == prediction_id)
    ).first()

    if not prediction:
        raise HTTPException(status_code=404, detail="Prediction not found")

    entity = db.get(Entity, prediction.entity_id)

    return PredictionResponse(
        prediction_id=str(prediction.prediction_id),
        entity_id=prediction.entity_id,
        entity_name=entity.entity_name if entity else None,
        timestamp=prediction.created_at,
        horizon=prediction.horizon,
        direction_probabilities=ensure_dict(prediction.direction_probabilities, {}),
        expected_return=ensure_dict(prediction.expected_return, {}),
        confidence=prediction.confidence,
        model_version=prediction.model_version
    )


@router.get("/statistics/summary")
def get_statistics(db: ApiSession):
    """Get overall prediction statistics."""
    # Compare JSON numbers at PostgreSQL's native numeric precision. A large
    # JSON number can exceed the range of a double precision cast.
    missing = Decimal("-Infinity")
    up, down, flat = (
        case(
            (func.jsonb_typeof(Prediction.direction_probabilities[key]) == 'number',
             cast(Prediction.direction_probabilities[key].astext, Numeric)),
            else_=missing,
        )
        for key in ('up', 'down', 'flat')
    )
    yesterday = datetime.now(UTC) - timedelta(days=1)
    confidence = Prediction.confidence
    legacy = func.jsonb_typeof(Prediction.direction_probabilities) == 'string'
    total, bullish, bearish, avg_confidence, recent, legacy_rows = db.execute(select(
        func.count(),
        func.count().filter(up > down, up > flat),
        func.count().filter(down > up, down > flat),
        func.avg(cast(confidence, Numeric)).filter(
            confidence > float("-inf"), confidence < float("inf"),
        ),
        func.count().filter(Prediction.created_at >= yesterday),
        func.count().filter(legacy),
    )).one()

    # Rows carried over from the SQLite era hold the payload as a JSON string.
    # Counted above, so that a database without them is read only once.
    for raw_probabilities in db.scalars(
        select(Prediction.direction_probabilities).where(legacy)
    ) if legacy_rows else ():
        direction = direction_from_probabilities(raw_probabilities)
        bullish += direction == 'up'
        bearish += direction == 'down'

    return {
        "total_predictions": total,
        "bullish_predictions": bullish,
        "bearish_predictions": bearish,
        "neutral_predictions": total - bullish - bearish,
        "average_confidence": float(avg_confidence) if avg_confidence else 0.0,
        "predictions_last_24h": recent
    }
