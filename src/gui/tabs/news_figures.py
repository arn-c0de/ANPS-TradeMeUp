"""News Feed tab: key figures of the latest articles."""
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.gui.components import metric_card
from src.gui.utils.key_figures import counted, figure_filter
from src.models.analysis import ImpactScore
from src.models.data_quality import DataQualityScore
from src.models.database import utc_now
from src.models.processed_news import SENTIMENT_THRESHOLD, ProcessedNews, sentiment_overall_sql
from src.models.raw_news import RawNews
from src.services.news_records import processing_state
from src.utils.cache import cached_query

_TTL = 30
# From here on the feed highlights the impact of an article
STRONG_IMPACT = 0.4


@cached_query(key_prefix="news:figures", ttl=_TTL)
def load_news_figures(engine) -> dict:
    """What came in during the last 24 hours, compared with the 24 hours before."""
    now = utc_now()
    day_ago = now - timedelta(hours=24)
    score, state = sentiment_overall_sql(), processing_state()
    with Session(engine) as db:
        states = dict(db.execute(
            select(state, func.count()).select_from(RawNews)
            .outerjoin(ProcessedNews, ProcessedNews.news_id == RawNews.news_id)
            .outerjoin(DataQualityScore, DataQualityScore.news_id == RawNews.news_id)
            .where(RawNews.fetched_at >= day_ago).group_by(state)
        ).tuples().all())
        before = db.scalar(select(func.count()).select_from(RawNews).where(
            RawNews.fetched_at >= day_ago - timedelta(hours=24), RawNews.fetched_at < day_ago))
        mood, positive, negative = db.execute(
            select(func.avg(score), func.count().filter(score > SENTIMENT_THRESHOLD),
                   func.count().filter(score < -SENTIMENT_THRESHOLD))
            .select_from(ProcessedNews).join(RawNews, RawNews.news_id == ProcessedNews.news_id)
            .where(RawNews.fetched_at >= day_ago)
        ).one()
        event = db.execute(
            select(ProcessedNews.event_type, func.count())
            .join(RawNews, RawNews.news_id == ProcessedNews.news_id)
            .where(RawNews.fetched_at >= day_ago, ProcessedNews.event_type.is_not(None),
                   ProcessedNews.event_type != "other")
            .group_by(ProcessedNews.event_type).order_by(func.count().desc(), ProcessedNews.event_type).limit(1)
        ).first()
        strong = db.scalar(
            select(func.count(ImpactScore.news_id.distinct()))
            .join(RawNews, RawNews.news_id == ImpactScore.news_id)
            .where(RawNews.fetched_at >= day_ago, ImpactScore.impact_score >= STRONG_IMPACT))
    return {"states": states, "before": before or 0, "mood": None if mood is None else float(mood),
            "positive": positive, "negative": negative, "event": event and list(event), "strong": strong or 0}


def news_figures(data: dict, event_types: dict[str, str]) -> list:
    states = data["states"]
    total, analyzed = sum(states.values()), states.get("analyzed", 0)
    waiting, failed = states.get("waiting", 0), states.get("failed", 0)
    left_out = sum(states.get(name, 0) for name in ("duplicate", "skipped", "outdated"))
    mood, event = data["mood"], data["event"]
    tone = "" if mood is None else "text-success" if mood > SENTIMENT_THRESHOLD else \
        "text-danger" if mood < -SENTIMENT_THRESHOLD else ""
    return [
        metric_card("newspaper", "Articles, 24 hours", f"{total:,}", meta_left=f"{data['before']:,} the day before"),
        metric_card("brain", "Analyzed", f"{analyzed:,}", "text-warning" if failed else "",
                    meta_left=[figure_filter("news", "state", "waiting", f"{waiting:,} waiting"),
                               *([", ", figure_filter("news", "state", "failed", f"{failed:,} failed")] if failed else [])],
                    meta_right=f"{left_out:,} left out" if left_out else None),
        metric_card("smile", "Average mood", "\u2014" if mood is None else f"{mood:+.2f}", tone,
                    meta_left=figure_filter("news", "sentiment", "positive", f"{data['positive']:,} positive"),
                    meta_right=figure_filter("news", "sentiment", "negative", f"{data['negative']:,} negative")),
        metric_card("zap", "Strong impact", f"{data['strong']:,}",
                    meta_left=f"Articles with an impact of {STRONG_IMPACT} or more"),
        metric_card("layers", "Most frequent event",
                    event_types.get(event[0], event[0]) if event else "\u2014",
                    meta_left=figure_filter("news", "event", event[0], counted(event[1], "article")) if event else "No analyzed event"),
    ]
