#!/usr/bin/env python3
"""Find relations and topics in articles analyzed before the Graph tab existed.

Without a flag it only counts the articles; no model is asked.

    python3 scripts/backfill_relations.py --days 30              # how many calls it would take
    python3 scripts/backfill_relations.py --days 30 --preview 3  # ask for 3 articles, store nothing
    python3 scripts/backfill_relations.py --days 30 --apply      # one model call per article

Add --topics to include articles naming a single company. They state no relation, but
their topics connect the company with others.

In Docker: docker compose exec gui python scripts/backfill_relations.py --days 30
"""
import argparse
import sys
from datetime import timedelta
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import func, select

from src.agents.content_understanding_agent import ANALYSIS_CONTENT_TOKENS
from src.agents.entity_mapping_agent import EntityMappingAgent
from src.models.database import get_scoped_session, utc_now
from src.models.entities import Entity, NewsEntityMapping
from src.models.processed_news import ProcessedNews
from src.models.raw_news import RawNews
from src.services.llm_service import llm_service, map_llm_calls, truncate_for_prompt
from src.services.news_records import lock_unchanged
from src.utils.news_relations import (
    RELATIONS_KEY,
    TOPICS_KEY,
    clean_relations,
    clean_topics,
    resolve_relations,
)

BATCH_SIZE = 20


def instructions() -> str:
    """The rules for relations and topics, as the content analysis gets them."""
    template = (PROJECT_ROOT / "config/prompts/content_understanding.txt").read_text(encoding="utf-8")
    shape = template[template.index('  "relations": ['):template.index("}}\n\nList at most 6 key facts")]
    rules = template[template.index("Relations - at most 5"):template.index("Article Title:")]
    return (
        "You are a financial news analyst. Find the relations between companies and the topics of the "
        "article at the end.\n\nReturn a JSON object with exactly this shape:\n\n{{\n" + shape + "}}\n\n" + rules
    ).format()


def pending(days: int, companies: int = 2):
    """Articles naming at least so many companies that were never searched for relations."""
    several = (
        select(NewsEntityMapping.news_id).join(Entity, Entity.entity_id == NewsEntityMapping.entity_id)
        .where(Entity.entity_type == "company")
        .group_by(NewsEntityMapping.news_id).having(func.count() >= companies)
    )
    return (
        select(RawNews).join(ProcessedNews, ProcessedNews.news_id == RawNews.news_id)
        .where(RawNews.published_at >= utc_now() - timedelta(days=days), RawNews.news_id.in_(several),
               func.coalesce(ProcessedNews.llm_metadata.has_key(RELATIONS_KEY), False).is_(False))
        .order_by(RawNews.published_at.desc())
    )


def load(days: int, limit: int, minimum: int = 2) -> tuple[list[RawNews], dict]:
    """The next articles, and the companies of each: lower-case name and ticker to entity id."""
    with get_scoped_session() as db:
        articles = list(db.scalars(pending(days, minimum).limit(limit)))
        companies: dict = {article.news_id: {} for article in articles}
        for news_id, entity_id, name in db.execute(
            select(NewsEntityMapping.news_id, Entity.entity_id, Entity.entity_name)
            .join(Entity, Entity.entity_id == NewsEntityMapping.entity_id)
            .where(NewsEntityMapping.news_id.in_(companies), Entity.entity_type == "company")
        ):
            companies[news_id] |= {name.casefold(): entity_id, entity_id.casefold(): entity_id}
        db.expunge_all()
    return articles, companies


def ask(articles, companies) -> list:
    """The reply for each article, or the exception that prevented it."""
    prefix = instructions()

    def call(article):
        named = ", ".join(sorted(set(companies[article.news_id].values())))
        text = truncate_for_prompt(article.full_text, ANALYSIS_CONTENT_TOKENS)
        return llm_service.generate_json(
            f"{prefix}\nCompanies in \"entities\": {named}\n\nArticle Title: {article.title}\n"
            f"Article Content: {text}\n\nRespond ONLY with the JSON object, no additional text.",
            temperature=0.1, cached_prefix=prefix)

    return map_llm_calls(call, articles, llm_service.concurrency, first_alone=True)


def store(articles, companies, replies) -> tuple[int, int, int]:
    """Save the replies. Returns the numbers of articles, relations and topics."""
    saved = relations = topics = 0
    with get_scoped_session() as db:
        unchanged = lock_unchanged(db, articles)
        for article, reply in zip(articles, replies, strict=True):
            if isinstance(reply, Exception) or str(article.news_id) not in unchanged:
                continue
            found = {RELATIONS_KEY: clean_relations(reply.get(RELATIONS_KEY)),
                     TOPICS_KEY: clean_topics(reply.get(TOPICS_KEY))}
            records = EntityMappingAgent._relations_and_topics(article, found, companies[article.news_id])
            processed = db.get(ProcessedNews, article.news_id)
            # Also marks an article without relations as searched
            processed.llm_metadata = {**(processed.llm_metadata or {}), **found}
            db.add_all(records)
            saved += 1
            topics += len(found[TOPICS_KEY])
            relations += len(records) - len(found[TOPICS_KEY])
    return saved, relations, topics


def preview(articles, companies, replies) -> None:
    for article, reply in zip(articles, replies, strict=True):
        print(f"\n{article.title}")
        if isinstance(reply, Exception):
            print(f"  failed ({type(reply).__name__})")
            continue
        for relation in resolve_relations(reply.get(RELATIONS_KEY), companies[article.news_id]):
            print(f"  {relation['from']} {relation['type']} {relation['to']}, effect {relation['effect']}, "
                  f"confidence {relation['confidence']}\n    why: {relation['mechanism']}\n    text: {relation['evidence']}")
        print(f"  topics: {', '.join(clean_topics(reply.get(TOPICS_KEY))) or 'none'}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--days", type=int, default=30, help="age of the oldest article (default: 30)")
    parser.add_argument("--limit", type=int, default=500, help="most articles to process (default: 500)")
    parser.add_argument("--topics", action="store_true", help="also articles naming a single company")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--preview", type=int, metavar="N", help="ask for N articles and print the result only")
    action.add_argument("--apply", action="store_true", help="ask for all of them and store the result")
    args = parser.parse_args()
    minimum = 1 if args.topics else 2

    with get_scoped_session() as db:
        open_articles = db.scalar(select(func.count()).select_from(pending(args.days, minimum).subquery()))
    calls = min(open_articles, args.limit)
    print(f"{open_articles} articles of the last {args.days} days to search")
    if args.preview:
        articles, companies = load(args.days, args.preview, minimum)
        preview(articles, companies, ask(articles, companies))
        return 0
    if not args.apply:
        print(f"--apply would make {calls} model calls; --preview 3 shows examples first")
        return 0

    done = 0
    while done < calls:
        articles, companies = load(args.days, min(BATCH_SIZE, calls - done), minimum)
        if not articles:
            break
        replies = ask(articles, companies)
        saved, relations, topics = store(articles, companies, replies)
        done += saved
        print(f"{done}/{calls} articles, {relations} relations and {topics} topics in this batch", flush=True)
        if saved < len(articles):
            failures = sorted({type(reply).__name__ for reply in replies if isinstance(reply, Exception)})
            print(f"Stopped: {len(articles) - saved} articles failed ({', '.join(failures) or 'changed meanwhile'}). "
                  "Run it again to continue.")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
