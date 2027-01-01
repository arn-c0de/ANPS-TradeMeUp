"""Parallel LLM calls, and the calls the pipeline must not make at all."""
import threading
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select

from scripts.run_continuous_pipeline import PHASES, ContinuousPipeline
from src.agents import entity_mapping_agent as entity_module
from src.agents.content_understanding_agent import ContentUnderstandingAgent
from src.agents.entity_mapping_agent import MAX_ENTITY_ATTEMPTS, EntityMappingAgent
from src.agents.fact_verification_agent import FactVerificationAgent
from src.models.analysis import FactVerification, ImpactScore
from src.models.database import SessionLocal
from src.models.entities import Entity, NewsEntityMapping
from src.models.processed_news import ProcessedNews
from src.models.raw_news import RawNews
from src.services.llm_service import LLMService, TokenUsage, _is_worth_retrying, map_llm_calls


def test_results_keep_their_order_and_failures_stay_separate():
    barrier = threading.Barrier(3, timeout=5)  # passes only if 3 calls overlap

    def call(item):
        barrier.wait()
        if item == 2:
            raise RuntimeError("boom")
        return item * 10

    first, second, third = map_llm_calls(call, [1, 2, 3], concurrency=3)
    assert (first, third) == (10, 30)
    assert isinstance(second, RuntimeError)
    assert map_llm_calls(call, [], concurrency=3) == []


def test_usage_is_attributed_to_the_calling_thread():
    service = object.__new__(LLMService)
    service.provider, service.model = "openai", "m"
    service.usage, service._usage_lock = TokenUsage(), threading.Lock()
    barrier = threading.Barrier(4, timeout=5)

    def call(tokens):
        service._record_usage(tokens, 0)
        barrier.wait()  # every call has recorded before any of them reads
        return service.last_usage["prompt_tokens"]

    assert map_llm_calls(call, [1, 2, 3, 4], concurrency=4) == [1, 2, 3, 4]
    assert service.get_usage()["prompt_tokens"] == 10


@pytest.mark.parametrize("status, expected", [
    (400, False), (401, False), (404, False), (408, True), (429, True), (500, True), (None, True),
])
def test_only_temporary_errors_are_retried(status, expected):
    error = RuntimeError()
    error.status_code = status
    assert _is_worth_retrying(error) is expected
    wrapped = RuntimeError()
    wrapped.response = SimpleNamespace(status_code=status)
    assert _is_worth_retrying(wrapped) is expected


def test_prompts_share_their_prefix_between_articles():
    """The article comes last, so a provider can reuse the cached instructions."""
    for agent in (ContentUnderstandingAgent(), EntityMappingAgent()):
        for template in (agent.prompt_template, agent._get_fallback_prompt()):
            assert template.index("{title}") > 0.75 * len(template)
            assert LLMService._asks_for_json(template.format(title="t", content="c"))


def test_feeds_are_not_fetched_again_while_working_off_a_backlog(monkeypatch):
    pipeline = ContinuousPipeline(check_interval=300)
    monkeypatch.setattr(pipeline, "_check_for_external_stop", lambda: None)
    fetches = []
    agent = SimpleNamespace(fetch_all_rss_feeds=lambda: fetches.append(1) or {"feed": 1})
    monkeypatch.setattr("scripts.run_continuous_pipeline.build_agent", lambda *_: agent)

    assert pipeline._run_phase(PHASES[0]) == {"feed": 1}
    assert pipeline._run_phase(PHASES[0]) is None
    pipeline._last_fetch -= 300
    assert pipeline._run_phase(PHASES[0]) == {"feed": 1}
    assert len(fetches) == 2


class FakeLLM:
    provider, model, concurrency = "openai", "fake", 4

    def __init__(self, reply):
        self.reply = reply
        self.prompts = []
        self.embedding_requests = 0

    @property
    def last_usage(self):
        return {"total_tokens": 1}

    def generate_json(self, prompt, **_):
        self.prompts.append(prompt)
        return self.reply(prompt)

    def get_embeddings_with_model(self, texts):
        self.embedding_requests += 1
        return [[float(len(text))] for text in texts], "fake-embedding"


@pytest.fixture
def articles():
    """Three stored articles; the agents are pointed at exactly these."""
    run = uuid.uuid4().hex
    now = datetime.now(UTC)
    ids = [uuid.uuid4() for _ in range(3)]
    with SessionLocal() as db:
        db.add_all([
            RawNews(news_id=i, source=run, title=f"{run}-{n}", full_text=f"body {n}",
                    url=f"http://test/{i}", content_hash=i.hex, published_at=now, fetched_at=now)
            for n, i in enumerate(ids)
        ])
        db.commit()
    yield SimpleNamespace(run=run, ids=ids)
    with SessionLocal() as db:
        for model in (FactVerification, ImpactScore, NewsEntityMapping, ProcessedNews, RawNews):
            db.execute(delete(model).where(model.news_id.in_(ids)))
        db.execute(delete(Entity).where(Entity.entity_id == run))
        db.commit()


def _stored(model, ids):
    with SessionLocal() as db:
        return {row.news_id: row for row in db.scalars(select(model).where(model.news_id.in_(ids)))}


@pytest.mark.requires_database
def test_content_batch_stores_what_succeeded_with_one_embedding_request(articles, monkeypatch):
    def reply(prompt):
        if f"{articles.run}-1" in prompt:
            raise ConnectionError("down")
        number = prompt.split(f"{articles.run}-")[1][0]
        return {"summary_short": f"s{number}", "event_type": "other", "sentiment": {"overall": 0.1}}

    agent = ContentUnderstandingAgent()
    agent.llm = FakeLLM(reply)
    monkeypatch.setattr(agent, "_find_unprocessed_articles", lambda db, limit: [
        db.get(RawNews, i) for i in articles.ids
    ])
    stats = agent.process_batch()

    assert (stats["processed"], stats["errors"]) == (2, 1)
    assert agent.llm.embedding_requests == 1
    stored = _stored(ProcessedNews, articles.ids)
    assert {str(i): row.summary_short for i, row in stored.items()} == {
        str(articles.ids[0]): "s0", str(articles.ids[2]): "s2"
    }
    metadata = next(iter(stored.values())).llm_metadata
    assert metadata["embedding_model"] == "fake-embedding"
    assert metadata["token_usage"] == {"total_tokens": 1}


@pytest.mark.requires_database
def test_articles_without_entities_are_not_sent_to_the_llm_again(articles, monkeypatch):
    with SessionLocal() as db:
        db.add_all([ProcessedNews(news_id=i, llm_metadata={"model": "m"}) for i in articles.ids])
        db.commit()

    def reply(prompt):
        if f"{articles.run}-0" in prompt:
            return {"entities": []}
        if f"{articles.run}-1" in prompt:
            raise ValueError("not JSON")
        raise ConnectionError("down")

    agent = EntityMappingAgent()
    agent.llm = FakeLLM(reply)
    monkeypatch.setattr(agent, "_extract_theme_mappings", lambda article: [])
    find = agent._find_articles_without_mappings
    monkeypatch.setattr(agent, "_find_articles_without_mappings", lambda db, limit, offset: [
        article for article in find(db, 10_000) if article.source == articles.run
    ])

    calls = []
    for _ in range(MAX_ENTITY_ATTEMPTS + 1):
        agent.llm.prompts.clear()
        agent.process_batch()
        calls.append(len(agent.llm.prompts))

    # Conclusive answer: once. Unusable reply: three times. Outage: always again.
    assert calls == [3, 2, 2, 1]
    rows = _stored(ProcessedNews, articles.ids)
    attempts = {str(i): row.llm_metadata.get("entity_attempts") for i, row in rows.items()}
    assert [attempts[str(i)] for i in articles.ids] == [MAX_ENTITY_ATTEMPTS, MAX_ENTITY_ATTEMPTS, None]
    assert all(row.llm_metadata["model"] == "m" for row in rows.values())


def test_confirmed_tickers_are_remembered_across_agents(monkeypatch):
    monkeypatch.setattr(EntityMappingAgent, "_verified_symbols", set())
    lookups = []

    def ticker(symbol):
        lookups.append(symbol)
        return SimpleNamespace(info={"symbol": symbol} if symbol == "GOOD" else {})

    monkeypatch.setattr(entity_module.yf, "Ticker", ticker)
    for _ in range(2):
        agent = EntityMappingAgent()
        assert agent._verify_ticker_online("GOOD") is True
        assert agent._verify_ticker_online("BAD") is False
    assert lookups == ["GOOD", "BAD", "BAD"]


@pytest.mark.requires_database
def test_only_important_articles_with_claims_are_verified_by_the_llm(articles):
    with SessionLocal() as db:
        db.add_all([
            ProcessedNews(news_id=i, key_facts=[{"fact": f"claim {n}"}] if n else [], sentiment={},
                          processing_timestamp=datetime(2999, 1, 1, tzinfo=UTC))
            for n, i in enumerate(articles.ids)
        ])
        db.add(Entity(entity_id=articles.run, entity_type="company", entity_name="x"))
        db.flush()
        db.add_all([
            ImpactScore(news_id=i, entity_id=articles.run, impact_score=score)
            for i, score in zip(articles.ids, (0.9, 0.9, 0.1), strict=True)
        ])
        db.commit()
    agent = FactVerificationAgent()
    agent.llm = FakeLLM(lambda _: {"claims_verified": [], "overall_credibility": 0.9})

    agent.process_batch(limit=3)
    (prompt,) = [p for p in agent.llm.prompts if articles.run in p]
    assert f"Article Title: {articles.run}-1" in prompt
    methods = {i: row.verification_method for i, row in _stored(FactVerification, articles.ids).items()}
    assert methods == {articles.ids[0]: "no_claims", articles.ids[1]: "llm_cross_check"}
