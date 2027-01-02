"""Entity lookups shared by several agents."""
from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from src.models.entities import Entity, NewsEntityMapping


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
