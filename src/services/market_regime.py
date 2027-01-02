"""The market regime that scores, predictions and simulations rely on."""
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.models.analysis import MarketRegime
from src.models.database import utc_now

# An older regime says nothing about the market any more
MAX_REGIME_AGE = timedelta(days=7)


def latest_regime(db: Session, as_of: datetime | None = None) -> MarketRegime | None:
    """The last measured regime, now or at a time in the past; None if there is none.

    If the prices cannot be loaded, the regime agent stores a placeholder for a calm
    market. It is left out here: during a crash, one failed download would end the crash.
    """
    as_of = as_of or utc_now()
    return db.scalar(
        select(MarketRegime)
        .where(
            MarketRegime.timestamp <= as_of,
            MarketRegime.timestamp >= as_of - MAX_REGIME_AGE,
            MarketRegime.regime_metadata["data_available"].astext.is_distinct_from("false"),
        )
        .order_by(MarketRegime.timestamp.desc())
        .limit(1)
    )
