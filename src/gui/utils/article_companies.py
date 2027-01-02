"""Companies an article is about, as a row of logos."""
from collections import defaultdict

from dash import html
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.gui.utils.company_logos import company_logo
from src.models.entities import Entity, NewsEntityMapping
from src.services.entity_queries import stands_for_something

_LOGOS_PER_ARTICLE = 3


def companies_of(db: Session, news_ids: list) -> dict:
    """(symbol, name) of the companies each article is about, the most certain first."""
    companies = defaultdict(list)
    for news_id, entity_id, name in db.execute(
        select(NewsEntityMapping.news_id, Entity.entity_id, Entity.entity_name)
        .join(Entity, Entity.entity_id == NewsEntityMapping.entity_id)
        .where(NewsEntityMapping.news_id.in_(news_ids), Entity.entity_type == "company", stands_for_something())
        .order_by(NewsEntityMapping.confidence.desc().nulls_last(), Entity.entity_id)
    ):
        if (entity_id, name) not in companies[news_id]:
            companies[news_id].append((entity_id, name))
    return companies


def company_logos(companies: list[tuple[str, str]]) -> html.Div:
    more = companies[_LOGOS_PER_ARTICLE:]
    return html.Div([
        *(html.Span(company_logo(symbol, name), title=name) for symbol, name in companies[:_LOGOS_PER_ARTICLE]),
        html.Small(f"+{len(more)}", title=", ".join(name for _, name in more), className="text-muted") if more else None,
    ], className="logo-row")
