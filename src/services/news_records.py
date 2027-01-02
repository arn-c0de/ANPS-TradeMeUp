"""Processing state of news articles, and removal of everything derived from them."""
from datetime import timedelta

from sqlalchemy import Text, case, cast, delete, func, literal, select
from sqlalchemy.dialects.postgresql import insert

from src.config.settings import settings
from src.models.analysis import FactVerification, ImpactScore, SignalDecayModel, SurpriseScore
from src.models.data_quality import MIN_ANALYSIS_QUALITY, DataQualityScore
from src.models.database import utc_now
from src.models.entities import NewsEntityMapping, NewsRelation, NewsTopic
from src.models.news_fingerprint import NewsFingerprint
from src.models.processed_news import ProcessedNews
from src.models.raw_news import RawNews

# Tables whose rows point at raw_news.news_id. They have to be emptied before the
# article, or PostgreSQL rejects the delete with a foreign-key violation.
NEWS_CHILDREN = (DataQualityScore, ProcessedNews, NewsEntityMapping, ImpactScore,
                 SurpriseScore, SignalDecayModel, FactVerification, NewsRelation, NewsTopic)

# Results of processing_state()
PROCESSING_STATES = ("analyzed", "failed", "duplicate", "skipped", "outdated", "waiting")


def is_recent():
    """SQL criterion: the article is new enough to be worth model calls."""
    return RawNews.published_at >= utc_now() - timedelta(days=settings.max_news_age_days)


def processing_state():
    """What happened to an article, as a SQL expression.

    The statement has to outer join ProcessedNews and DataQualityScore.
    """
    return case(
        (ProcessedNews.llm_metadata["fallback"].astext == "true", "failed"),
        (ProcessedNews.news_id.isnot(None), "analyzed"),
        (DataQualityScore.duplicate_of.isnot(None), "duplicate"),
        (DataQualityScore.quality_score < MIN_ANALYSIS_QUALITY, "skipped"),
        (~is_recent(), "outdated"),
        else_="waiting",
    )


def count_missing(db, related_model, *criteria) -> int:
    """Number of ProcessedNews rows without a matching row in ``related_model``."""
    return db.scalar(select(func.count()).select_from(select(ProcessedNews).outerjoin(
        related_model, ProcessedNews.news_id == related_model.news_id
    ).where(related_model.news_id.is_(None), *criteria).subquery()))


def lock_unchanged(db, articles) -> set[str]:
    """Ids of the articles that are still stored in the version that was loaded.

    Model calls run without a transaction, so an article can be updated or
    deleted meanwhile. A result for the old version must not be stored: it would
    describe another text, or fail on the foreign key and take the batch with it.
    The rows stay locked until the transaction ends.
    """
    loaded = {article.news_id: article.content_hash for article in articles}
    return {
        str(news_id) for news_id, content_hash in db.execute(
            select(RawNews.news_id, RawNews.content_hash)
            .where(RawNews.news_id.in_(loaded)).order_by(RawNews.news_id).with_for_update()
        ) if content_hash == loaded[news_id]
    }


def delete_news_analysis(db, news_ids) -> int:
    """Delete the analysis of articles, so that the pipeline would start them over.

    ``news_ids`` is a list or a select(). Returns the number of deleted
    processed_news rows. Does not commit.
    """
    # Articles set aside as reprints of these are assessed again: one of them may
    # now be the only report of the story.
    db.execute(delete(DataQualityScore).where(DataQualityScore.duplicate_of.in_(news_ids)))
    processed = 0
    for model in NEWS_CHILDREN:
        deleted = db.execute(delete(model).where(model.news_id.in_(news_ids))).rowcount
        if model is ProcessedNews:
            processed = deleted
    return processed


def delete_news(db, *conditions) -> tuple[int, int]:
    """Delete articles matching the conditions (all if none) and their analysis.

    Their fingerprints stay, so the articles are not fetched again. Does not commit.
    Returns (raw_news_deleted, processed_news_deleted).
    """
    # Articles from an import may have no fingerprint yet
    url_hash = func.encode(func.sha256(func.convert_to(RawNews.url, "UTF8")), "hex")
    db.execute(insert(NewsFingerprint).from_select(
        ["content_hash", "url_hash", "first_seen_at"],
        select(func.coalesce(RawNews.content_hash, cast(literal(""), Text)), url_hash,
               RawNews.fetched_at).where(*conditions),
    ).on_conflict_do_nothing())
    processed = delete_news_analysis(db, select(RawNews.news_id).where(*conditions))
    return db.execute(delete(RawNews).where(*conditions)).rowcount, processed
