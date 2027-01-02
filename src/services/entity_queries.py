"""Entity lookups shared by several agents."""
from datetime import UTC, datetime, timedelta

from sqlalchemy import Float, Select, and_, cast, func, or_, select
from sqlalchemy.orm import Session

from src.config.settings import settings
from src.models.analysis import ImpactScore, SurpriseScore
from src.models.entities import Entity, NewsEntityMapping
from src.models.processed_news import ProcessedNews
from src.models.raw_news import RawNews


def most_mentioned_companies(db: Session, limit: int) -> list[str]:
    """Entity ids of the companies named in the most news mappings, most mentioned first."""
    return list(db.scalars(
        select(NewsEntityMapping.entity_id)
        .join(Entity, NewsEntityMapping.entity_id == Entity.entity_id)
        .where(Entity.entity_type == 'company')
        .group_by(NewsEntityMapping.entity_id)
        .order_by(func.count(NewsEntityMapping.mapping_id).desc())
        .limit(limit)
    ))


# The sentiment of an article is its effect on share prices. It says nothing
# usable about bonds, currencies and commodities, and volatility funds move
# against it.
NON_EQUITY_FUNDS = frozenset({
    'AGG', 'TLT', 'LQD', 'HYG',          # bonds
    'UUP', 'FXY',                        # currencies
    'GLD', 'SLV', 'USO', 'UNG', 'DBC',   # commodities
    'VXX',                               # volatility
})


# Articles without any sector were once mapped to this code. It stands for nothing in
# particular, got the name of whatever came first and would lead every list.
UNSORTED_ENTITY_ID = 'OTHER'


def stands_for_something():
    """SQL criterion on NewsEntityMapping: the entity is more than a remainder."""
    return NewsEntityMapping.entity_id != UNSORTED_ENTITY_ID


def priced_entity_ids() -> Select:
    """Entity ids that are tickers.

    The codes of sectors are not, but some look like one: TECH is Bio-Techne.
    """
    return select(Entity.entity_id).where(Entity.entity_type != 'sector')


def predictable_entity_ids() -> Select:
    """Entity ids whose price the news sentiment can say something about."""
    return priced_entity_ids().where(Entity.entity_id.not_in(NON_EQUITY_FUNDS))


def is_predictable(entity: Entity) -> bool:
    """The condition of :func:`predictable_entity_ids` for a loaded entity."""
    return entity.entity_type != 'sector' and entity.entity_id not in NON_EQUITY_FUNDS


def gives_direction():
    """SQL criterion on ImpactScore: the article says whether the price rises or falls.

    The impact only tells how much an article matters, and every new one matters
    enough. Without a sentiment or a surprise the prediction would be zero: a
    reader's letter by an employee of Walmart is no news on its shares.
    """
    own = cast(ImpactScore.impact_breakdown["entity_sentiment"].astext, Float)
    article = select(cast(ProcessedNews.sentiment["overall"].astext, Float)).where(
        ProcessedNews.news_id == ImpactScore.news_id
    ).correlate(ImpactScore).scalar_subquery()
    surprise = cast(ImpactScore.impact_breakdown["surprise_factor"].astext, Float)
    # A result exactly as expected has a factor as well, but no direction
    as_expected = select(SurpriseScore.surprise_id).where(
        SurpriseScore.news_id == ImpactScore.news_id, SurpriseScore.surprise_normalized == 0.0,
    ).correlate(ImpactScore).exists()
    return or_(func.coalesce(own, article, 0.0) != 0.0,
               and_(func.coalesce(surprise, 1.0) != 1.0, ~as_expected))


def awaits_prediction(since: datetime) -> tuple:
    """SQL criteria on ImpactScore: important and new enough for a prediction.

    Whether it already has one is not checked. The score does not shrink with
    the age of the article, so the age counts on its own.
    """
    oldest = datetime.now(UTC) - timedelta(hours=settings.max_prediction_news_age_hours)
    return (
        ImpactScore.impact_score >= settings.min_prediction_impact_threshold,
        ImpactScore.created_at >= since,
        ImpactScore.entity_id.in_(predictable_entity_ids()),
        gives_direction(),
        ~ImpactScore.news_id.in_(select(RawNews.news_id).where(RawNews.published_at < oldest)),
    )
