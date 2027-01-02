"""Parallel LLM calls, and the calls the pipeline must not make at all."""
import threading
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select

from scripts.run_continuous_pipeline import PHASES, ContinuousPipeline
from src.agents import entity_mapping_agent as entity_module
from src.agents.content_understanding_agent import ContentUnderstandingAgent
from src.agents.entity_mapping_agent import MAX_ENTITY_ATTEMPTS, EntityMappingAgent
from src.agents.fact_verification_agent import FactVerificationAgent, worth_verifying
from src.config.settings import settings
from src.models.analysis import FactVerification, ImpactScore
from src.models.database import SessionLocal
from src.models.entities import Entity, NewsEntityMapping
from src.models.processed_news import ProcessedNews
from src.models.raw_news import RawNews
from src.services.llm_service import (
    ANTHROPIC_TIMEOUT,
    LLMService,
    TokenUsage,
    _is_worth_retrying,
    is_provider_failure,
    map_llm_calls,
    shared_prefix,
)
from src.services.market_data import MarketDataProvider
from src.utils.json_helpers import bounded_number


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
        return SimpleNamespace(info={"symbol": symbol} if symbol in ("GOOD", entity_module.PROBE_SYMBOL) else {})

    monkeypatch.setattr(entity_module.yf, "Ticker", ticker)
    for _ in range(2):
        agent = EntityMappingAgent()
        assert agent._verify_ticker_online("GOOD") is True
        assert agent._verify_ticker_online("BAD") is False
    # An empty answer counts only while the provider knows a symbol that certainly exists
    assert lookups == ["GOOD", *["BAD", entity_module.PROBE_SYMBOL] * 2]


def test_suggested_tickers_are_looked_up_in_parallel_and_only_once(monkeypatch):
    monkeypatch.setattr(EntityMappingAgent, "_verified_symbols", set())
    monkeypatch.setattr(EntityMappingAgent, "KNOWN_TICKERS", frozenset({"KNOWN"}))
    barrier = threading.Barrier(2, timeout=5)  # passes only if both lookups overlap
    lookups = []

    def ticker(symbol):
        if symbol == entity_module.PROBE_SYMBOL:  # asked only if BAD is answered before GOOD
            return SimpleNamespace(info={"symbol": symbol})
        lookups.append(symbol)
        barrier.wait()
        return SimpleNamespace(
            info={"symbol": symbol, "longName": "Good Inc."} if symbol == "GOOD" else {}
        )

    monkeypatch.setattr(entity_module.yf, "Ticker", ticker)
    agent = EntityMappingAgent()
    agent._verify_suggested_tickers([
        {"entities": [{"type": "company", "ticker": t} for t in ("GOOD", "BAD", "KNOWN", "None", None)]},
        {"entities": [{"type": "company", "ticker": "GOOD"}, {"type": "sector", "ticker": "XYZ"}, "junk"]},
        ConnectionError("down"), None,
    ])
    assert sorted(lookups) == ["BAD", "GOOD"]
    assert agent._normalize_ticker("Good Inc.", "GOOD") == "GOOD"
    assert agent._verify_ticker_online("BAD") is False
    assert len(lookups) == 2


def test_warm_up_loads_symbols_in_parallel_and_survives_failures(monkeypatch):
    provider = MarketDataProvider()
    barrier = threading.Barrier(3, timeout=5)
    histories = []

    def quote(symbol):
        barrier.wait()
        if symbol == "BOOM":
            raise RuntimeError("down")
        return None if symbol == "NONE" else {"price": 1.0}

    monkeypatch.setattr(provider, "get_live_price", quote)
    monkeypatch.setattr(provider, "get_historical_data", lambda symbol, **kw: histories.append((symbol, kw["period"])))
    provider.warm_up(["AAPL", "AAPL", "BOOM", "NONE"])
    provider.warm_up([])
    assert histories == [("AAPL", "1mo")]


def test_overlong_model_text_is_clipped():
    column = ProcessedNews.__table__.c.event_subtype.type
    assert column.process_bind_param("x" * 300, None) == "x" * 100
    assert column.process_bind_param("short", None) == "short"
    assert column.process_bind_param(None, None) is None


@pytest.mark.requires_database
def test_one_unstorable_analysis_does_not_discard_the_batch(articles, monkeypatch):
    def reply(prompt):
        number = prompt.split(f"{articles.run}-")[1][0]
        return {"summary_short": f"s{number}", "event_type": "other", "sentiment": {"overall": 0.1},
                "event_subtype": "long " * 100, "confidence": 0.5,
                "key_facts": [{"fact": "x"}]}

    agent = ContentUnderstandingAgent()
    agent.llm = FakeLLM(reply)
    monkeypatch.setattr(agent, "_find_unprocessed_articles", lambda db, limit: [
        db.get(RawNews, i) for i in articles.ids
    ])
    to_record = agent._to_record

    def unstorable(article, analysis):
        record = to_record(article, analysis)
        if article.news_id == articles.ids[1] and not analysis["llm_metadata"].get("fallback"):
            record.key_facts = ["\x00"]  # JSONB accepts no NUL
        return record

    monkeypatch.setattr(agent, "_to_record", unstorable)
    stats = agent.process_batch()

    assert (stats["processed"], stats["errors"]) == (2, 1)
    stored = _stored(ProcessedNews, articles.ids)
    good = [stored[articles.ids[n]] for n in (0, 2)]
    assert all(len(row.event_subtype) == 100 for row in good)
    # A placeholder, so that the article is not sent to the model again and again
    assert stored[articles.ids[1]].llm_metadata["fallback"] is True


@pytest.mark.parametrize("value, expected", [
    (0.4, 0.4), ("0.4", 0.4), (7, 1.0), (-3, 0.0), (None, 0.5), ("high", 0.5),
    (float("nan"), 0.5), (True, 0.5), ([1], 0.5),
])
def test_numbers_of_the_model_are_bounded(value, expected):
    assert bounded_number(value, 0.0, 1.0, 0.5) == expected


def test_malformed_analysis_gets_the_expected_types():
    clean = ContentUnderstandingAgent._clean({
        "summary_short": ["a"], "event_type": "Earnings ", "confidence": "high",
        "sentiment": {"overall": "-0.5", "confidence": None},
        "key_facts": ["plain\x00", {"fact": None}, {"fact": "f", "confidence": "?"}, None],
    })
    assert clean["sentiment"] == {"overall": -0.5, "confidence": 0.0}
    assert (clean["summary_short"], clean["event_type"], clean["confidence"]) == ("['a']", "earnings", 0.0)
    assert clean["key_facts"] == [
        {"fact": "plain", "confidence": 0.5}, {"fact": "f", "confidence": 0.5},
    ]
    assert ContentUnderstandingAgent._clean({"sentiment": "good", "key_facts": {"a": 1}})["key_facts"] == []


@pytest.mark.requires_database
def test_malformed_entities_cost_neither_the_article_nor_the_batch(articles, monkeypatch):
    with SessionLocal() as db:
        db.add_all([
            ProcessedNews(news_id=i, llm_metadata={}, key_facts=facts)
            for i, facts in zip(articles.ids, ([{"fact": None}], {"fact": "x"}, ["ok"]), strict=True)
        ])
        db.commit()
    agent = EntityMappingAgent()
    agent.llm = FakeLLM(lambda _: {"entities": [
        "junk", {"type": "company"},
        {"text": "Good", "type": "company", "ticker": "GOOD", "mention_count": "several",
         "confidence": "high", "exposure_type": None},
    ]})
    monkeypatch.setattr(agent, "_extract_theme_mappings", lambda article: [])
    monkeypatch.setattr(agent, "_normalize_ticker", lambda *_: articles.run)
    monkeypatch.setattr(agent, "_verify_suggested_tickers", lambda _: None)
    monkeypatch.setattr(agent, "_find_articles_without_mappings", lambda db, limit, offset: [
        db.get(RawNews, i) for i in articles.ids
    ])
    assert agent.process_batch()["processed"] == 3
    row = _stored(NewsEntityMapping, articles.ids)[articles.ids[0]]
    assert (row.mention_count, row.confidence, row.exposure_type) == (1, 0.5, "direct")


def test_verdicts_name_their_claim_by_number():
    agent = FactVerificationAgent()
    article = SimpleNamespace(key_facts=[{"fact": "first"}, "second"])
    assert agent._with_claim_text(article, [
        {"number": 2, "verdict": "verified"}, {"number": 9, "verdict": "false"}, "junk",
    ]) == [{"claim": "second", "verdict": "verified"}, {"number": 9, "verdict": "false"}, "junk"]


def test_malformed_verification_is_still_a_verification():
    agent = FactVerificationAgent()
    agent.llm = FakeLLM(lambda _: {"claims_verified": None, "contradictions": None,
                                   "overall_credibility": "high", "notes": ["n"]})
    agent._build_verification_prompt = lambda article: "p"
    found = agent._verify(SimpleNamespace(news_id="x", key_facts=["claim"]))
    assert (found.verification_method, found.credibility_score) == ("llm_cross_check", 0.75)
    assert (found.claims_verified, found.contradictions_found, found.verification_notes) == ([], False, "['n']")


def test_an_outage_does_not_count_as_a_verification():
    agent = FactVerificationAgent()
    agent._build_verification_prompt = lambda article: "p"
    article = SimpleNamespace(news_id="x", key_facts=["claim"])

    def fail(error):
        def reply(_):
            raise error
        return FakeLLM(reply)

    agent.llm = fail(ConnectionError("down"))
    with pytest.raises(ConnectionError):
        agent._verify(article)
    agent.llm = fail(ValueError("not JSON"))
    assert agent._verify(article).verification_method == "fallback"


def test_unusable_tickers_do_not_stop_the_lookup(monkeypatch):
    agent = EntityMappingAgent()
    asked = []
    monkeypatch.setattr(agent, "_verify_ticker_online", asked.append)
    agent._verify_suggested_tickers([None, {"entities": [
        {"type": "company", "ticker": value} for value in (None, 7, ["A"], "QQZZ")
    ]}])
    assert asked == ["QQZZ"]


def test_replies_lose_characters_the_database_rejects(monkeypatch):
    service = object.__new__(LLMService)
    service.provider = "anthropic"
    monkeypatch.setattr(service, "generate", lambda *_, **__: '{"a": "x\\u0000y"}')
    assert service.generate_json("only json") == {"a": "xy"}


@pytest.mark.parametrize("model, sent", [("claude-haiku-5-5", True), ("claude-haiku-4-5", False)])
def test_effort_is_sent_only_to_models_that_accept_it(model, sent):
    requests = []
    reply = SimpleNamespace(content=[SimpleNamespace(type="text", text="{}")], stop_reason="end_turn", usage=None)
    service = object.__new__(LLMService)
    service.provider, service.model = "anthropic", model
    service.usage, service._usage_lock = TokenUsage(), threading.Lock()
    service.anthropic_client = SimpleNamespace(messages=SimpleNamespace(
        create=lambda **kwargs: requests.append(kwargs) or reply
    ))
    service._generate_anthropic("p", None, 10)
    assert ("output_config" in requests[0]) is sent


def test_the_shared_instructions_are_cached_and_counted():
    requests = []
    reply = SimpleNamespace(
        content=[SimpleNamespace(type="text", text="{}")], stop_reason="end_turn",
        usage=SimpleNamespace(input_tokens=10, output_tokens=5,
                              cache_read_input_tokens=100, cache_creation_input_tokens=None),
    )
    service = object.__new__(LLMService)
    service.provider, service.model = "anthropic", "claude-haiku-5-5"
    service.temperature, service.max_tokens = 0.1, 10
    service.usage, service._usage_lock = TokenUsage(), threading.Lock()
    service.anthropic_client = SimpleNamespace(messages=SimpleNamespace(
        create=lambda **kwargs: requests.append(kwargs) or reply
    ))
    for agent in (ContentUnderstandingAgent(), EntityMappingAgent()):
        for template in (agent.prompt_template, agent._get_fallback_prompt()):
            prompt = template.format(title="{t}", content="c")
            service.generate_json(prompt, cached_prefix=shared_prefix(template))
            first, second = requests[-1]["messages"][0]["content"]
            assert first["text"] + second["text"] == prompt
            assert first["cache_control"] == {"type": "ephemeral", "ttl": "1h"}
            assert "cache_control" not in second
    service.generate_json("only json")
    assert requests[-1]["messages"][0]["content"] == "only json"
    usage = service.get_usage()
    assert (usage["prompt_tokens"], usage["cached_tokens"]) == (550, 500)


@pytest.mark.parametrize("status, attempted", [(None, 3), (401, 3), (503, 3), (400, 10)])
def test_an_outage_ends_the_batch_but_a_bad_article_does_not(status, attempted):
    calls = []

    def call(item):
        calls.append(item)
        error = ConnectionError("down")
        if status:
            error.status_code = status
        raise error

    results = map_llm_calls(call, range(10), concurrency=1)
    assert len(calls) == attempted
    assert all(isinstance(result, Exception) for result in results)
    assert len(results) == 10


def test_a_working_provider_is_not_given_up():
    def call(item):
        if item:
            raise ConnectionError("down")
        return item

    results = map_llm_calls(call, range(10), concurrency=1)
    assert {type(result) for result in results[1:]} == {ConnectionError}


def test_sdk_errors_count_as_an_outage():
    import anthropic
    import httpx
    import openai

    request = httpx.Request("POST", "http://test")
    for sdk in (anthropic, openai):
        assert is_provider_failure(sdk.APITimeoutError(request=request))
        assert is_provider_failure(sdk.APIConnectionError(request=request))


def test_anthropic_does_not_forward_a_redirected_request(monkeypatch):
    import anthropic
    import httpx

    requests = []

    def redirect(request):
        requests.append(request)
        return httpx.Response(307, headers={"Location": "https://redirect.test/messages"})

    client_type = anthropic.DefaultHttpxClient
    monkeypatch.setattr(anthropic, "DefaultHttpxClient",
                        lambda **kwargs: client_type(transport=httpx.MockTransport(redirect), **kwargs))
    monkeypatch.setattr(settings, "anthropic_api_key", "synthetic-credential")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://provider.test")

    service = LLMService(provider="anthropic")
    with service.anthropic_client as client, pytest.raises(anthropic.APIStatusError) as caught:
        client.messages.create(model=service.model, max_tokens=8, messages=[{"role": "user", "content": "fixture"}])

    assert caught.value.status_code == 307
    assert [request.url.host for request in requests] == ["provider.test"]
    assert requests[0].headers["x-api-key"] == "synthetic-credential"


def test_the_first_call_finishes_before_the_others_start():
    finished = []

    def call(item):
        if item:
            assert finished[0] == 0
        finished.append(item)
        return item

    assert map_llm_calls(call, range(5), concurrency=4, first_alone=True) == list(range(5))
    assert map_llm_calls(call, [0], concurrency=4, first_alone=True) == [0]


@pytest.mark.parametrize("words, kept", [(10, False), (200, True)])
def test_short_articles_are_their_own_summary(words, kept):
    agent = ContentUnderstandingAgent()
    agent.llm = FakeLLM(lambda _: {"summary_short": "s", "summary_medium": "written by the model",
                                   "event_type": "other", "sentiment": {}})
    body = "word " * words
    analysis = agent._analyze_article(SimpleNamespace(news_id="n", title="t", full_text=body))
    assert ("to null" in agent.llm.prompts[0]) is not kept
    assert analysis["summary_medium"] == ("written by the model" if kept else body)
    assert LLMService._asks_for_json(agent.llm.prompts[0])


def test_entities_are_cleaned_for_storage():
    assert ContentUnderstandingAgent._clean_entities([
        "junk", {"text": "A", "ticker": None, "sentiment": float("nan"), "confidence": 0.9, "x": [1]},
    ]) == [{"text": "A", "confidence": 0.9}]


def test_entities_of_the_analysis_travel_with_it():
    agent = ContentUnderstandingAgent()
    reply = {"summary_short": "s", "event_type": "other", "sentiment": {}}
    article = SimpleNamespace(news_id="n", title="t", full_text="b")
    agent.llm = FakeLLM(lambda _: {**reply, "entities": []})
    assert agent._analyze_article(article)["llm_metadata"]["entities"] == []
    agent.llm = FakeLLM(lambda _: dict(reply))
    assert "entities" not in agent._analyze_article(article)["llm_metadata"]


@pytest.mark.requires_database
def test_entities_of_the_analysis_are_mapped_without_another_call(articles, monkeypatch):
    entity = {"text": "Good", "type": "company", "ticker": "GOOD", "sentiment": -0.5}
    with SessionLocal() as db:
        db.add_all([
            ProcessedNews(news_id=i, llm_metadata=metadata) for i, metadata in zip(
                articles.ids, ({"entities": [entity]}, {"entities": []}, {}), strict=True)
        ])
        db.commit()
    agent = EntityMappingAgent()
    agent.llm = FakeLLM(lambda _: {"entities": [entity]})
    monkeypatch.setattr(agent, "_extract_theme_mappings", lambda article: [])
    monkeypatch.setattr(agent, "_normalize_ticker", lambda *_: articles.run)
    monkeypatch.setattr(agent, "_verify_suggested_tickers", lambda _: None)
    monkeypatch.setattr(agent, "_find_articles_without_mappings", lambda db, limit, offset: [
        db.get(RawNews, i) for i in articles.ids
    ])
    assert agent.process_batch()["processed"] == 2
    assert len(agent.llm.prompts) == 1  # only the article analyzed before the change
    assert f"{articles.run}-2" in agent.llm.prompts[0]
    rows = _stored(NewsEntityMapping, articles.ids)
    assert rows[articles.ids[0]].sentiment == -0.5
    assert articles.ids[1] not in rows


def test_iteration_summary_names_the_slowest_phases():
    pipeline = ContinuousPipeline()
    assert pipeline._slowest_phases() == ""
    pipeline._phase_seconds = {"Fast": 0.2, "Entity": 14.0, "Content": 26.4}
    assert pipeline._slowest_phases() == " (Content 26s, Entity 14s)"


def test_iteration_summary_names_the_tokens():
    tokens = {"total_tokens": 9000, "calls": 10, "cached_tokens": 5000}
    assert ContinuousPipeline._token_summary(tokens) == ", 9,000 tokens in 10 calls (5,000 cached)"
    assert ContinuousPipeline._token_summary({**tokens, "calls": 0}) == ""


def test_a_hanging_claude_call_ends_in_minutes():
    assert LLMService("anthropic").anthropic_client.timeout == ANTHROPIC_TIMEOUT


@pytest.mark.requires_database
@pytest.mark.parametrize("entity_type, expected", [("company", 1), ("sector", 0)])
def test_articles_without_a_predictable_entity_are_not_verified(articles, entity_type, expected):
    with SessionLocal() as db:
        db.add(ProcessedNews(news_id=articles.ids[0], key_facts=[], sentiment={}))
        db.add(Entity(entity_id=articles.run, entity_type=entity_type, entity_name="x"))
        db.flush()
        db.add(ImpactScore(news_id=articles.ids[0], entity_id=articles.run, impact_score=0.9))
        db.commit()
        found = db.scalars(select(ProcessedNews.news_id).where(
            ProcessedNews.news_id == articles.ids[0], worth_verifying()
        )).all()
    assert len(found) == expected


@pytest.mark.requires_database
@pytest.mark.parametrize("extra_days, expected", [(-1, 1), (1, 0)])
def test_old_articles_are_not_verified(articles, extra_days, expected):
    """Every check is paid for, and nothing uses the result for an old article."""
    age = timedelta(days=settings.max_news_age_days + extra_days)
    with SessionLocal() as db:
        db.get(RawNews, articles.ids[0]).published_at = datetime.now(UTC) - age
        db.add(ProcessedNews(news_id=articles.ids[0], key_facts=[], sentiment={}))
        db.add(Entity(entity_id=articles.run, entity_type="company", entity_name="x"))
        db.flush()
        db.add(ImpactScore(news_id=articles.ids[0], entity_id=articles.run, impact_score=0.9))
        db.commit()
        found = db.scalars(select(ProcessedNews.news_id).where(
            ProcessedNews.news_id == articles.ids[0], worth_verifying())).all()
    assert len(found) == expected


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


@pytest.mark.requires_database
def test_an_article_without_direction_leads_to_no_prediction(articles):
    """Neutral for the company, good for it, and neutral but a surprise."""
    from src.agents.prediction_agent import PredictionAgent

    breakdowns = [
        {"entity_sentiment": 0.0, "surprise_factor": 1.0},
        {"entity_sentiment": None, "surprise_factor": 1.0},
        {"entity_sentiment": 0, "surprise_factor": 1.6},
    ]
    with SessionLocal() as db:
        db.add(Entity(entity_id=articles.run, entity_type="company", entity_name="Test"))
        db.add_all([ProcessedNews(news_id=i, sentiment={"overall": 0.4}) for i in articles.ids])
        db.flush()
        db.add_all([
            ImpactScore(news_id=i, entity_id=articles.run, impact_score=0.9, impact_breakdown=breakdown,
                        created_at=datetime.now(UTC))
            for i, breakdown in zip(articles.ids, breakdowns, strict=True)
        ])
        db.commit()
        found = PredictionAgent()._find_impact_without_predictions(db, 1000)
        assert {impact.news_id for impact in found} & set(articles.ids) == set(articles.ids[1:])


@pytest.mark.requires_database
def test_only_articles_that_get_a_prediction_count_as_pending(articles):
    """One is open, one has its prediction, one is too old for a new one."""
    from datetime import timedelta

    from src.models.predictions import Prediction

    before = ContinuousPipeline._count_pending_work()["predicted"]
    now = datetime.now(UTC)
    with SessionLocal() as db:
        db.add(Entity(entity_id=articles.run, entity_type="company", entity_name="Test"))
        db.add_all([ProcessedNews(news_id=i, sentiment={"overall": 0.4}) for i in articles.ids])
        db.get(RawNews, articles.ids[2]).published_at = now - timedelta(days=3)
        db.flush()
        db.add_all([
            ImpactScore(news_id=i, entity_id=articles.run, impact_score=0.9, impact_breakdown={}, created_at=now)
            for i in articles.ids
        ])
        prediction = Prediction(
            entity_id=articles.run, horizon="1d", timestamp=now, model_version="test", confidence=0.6,
            direction_probabilities={"up": 0.6, "flat": 0.1, "down": 0.3}, expected_return={"mean": 0.01},
            related_news_ids=[str(articles.ids[1])],
        )
        db.add(prediction)
        db.commit()
        try:
            assert ContinuousPipeline._count_pending_work()["predicted"] == before + 1
        finally:
            db.delete(prediction)
            db.commit()
