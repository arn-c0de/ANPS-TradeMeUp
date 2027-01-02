"""Articles as a list: title with link, source, age and sentiment."""
from collections.abc import Collection
from datetime import timedelta

from dash import html
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.gui.utils.icons import icon
from src.gui.utils.time_format import format_time_ago, local_time
from src.models.data_quality import DataQualityScore
from src.models.database import utc_now
from src.models.entities import NewsEntityMapping
from src.models.processed_news import SENTIMENT_THRESHOLD, ProcessedNews, sentiment_overall_sql
from src.models.raw_news import RawNews
from src.utils.urls import public_web_link


def mood_icon(score: float | None):
    """Face for a sentiment from -1 to 1, or None if it is unknown."""
    if score is None:
        return None
    name, tone, label = (("smile", "text-success", "Positive") if score > SENTIMENT_THRESHOLD else
                         ("frown", "text-danger", "Negative") if score < -SENTIMENT_THRESHOLD else
                         ("meh", "text-muted", "Neutral"))
    return html.Span(icon(name, tone), title=f"{label} ({score:+.2f})")


def articles_about(db: Session, entity_ids: Collection[str], days: int, limit: int = 12) -> list[dict]:
    """Latest articles naming any of the entities, each once and without reprints.

    ``sentiment`` is the one towards these entities, ``entities`` names which of them it is about.
    """
    if not entity_ids:
        return []
    mood = func.avg(func.coalesce(NewsEntityMapping.sentiment, sentiment_overall_sql()))
    rows = db.execute(
        select(RawNews.news_id, RawNews.title, RawNews.url, RawNews.source, RawNews.published_at,
               mood.label("sentiment"), func.array_agg(NewsEntityMapping.entity_id.distinct()).label("entities"))
        .join(NewsEntityMapping, NewsEntityMapping.news_id == RawNews.news_id)
        .outerjoin(ProcessedNews, ProcessedNews.news_id == RawNews.news_id)
        .outerjoin(DataQualityScore, DataQualityScore.news_id == RawNews.news_id)
        .where(NewsEntityMapping.entity_id.in_(list(entity_ids)), DataQualityScore.duplicate_of.is_(None),
               RawNews.published_at >= utc_now() - timedelta(days=days))
        .group_by(RawNews.news_id).order_by(RawNews.published_at.desc()).limit(limit)
    )
    return [dict(row._mapping) for row in rows]


def article_row(row: dict, companies=None) -> html.Div:
    """One article; ``companies`` is shown in front of its sentiment."""
    return html.Div([
        html.Div([
            html.A(row["title"], href=public_web_link(row["url"]), target="_blank", rel="noopener noreferrer",
                   className="news-title"),
            html.Div(f"{row['source']}, {format_time_ago(utc_now() - row['published_at'])}", className="news-source",
                     title=f"{local_time(row['published_at']):%Y-%m-%d %H:%M}"),
        ], className="article-main"),
        companies,
        mood_icon(row["sentiment"]),
    ], className="article-row")
