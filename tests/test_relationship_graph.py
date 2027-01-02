"""Relationship graph: what the agents store, and which nodes and links follow from it."""
import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select

from src.agents.entity_mapping_agent import EntityMappingAgent
from src.models.data_quality import DataQualityScore
from src.models.database import SessionLocal, utc_now
from src.models.entities import (
    Entity,
    EntityRelationship,
    NewsEntityMapping,
    NewsRelation,
    NewsTopic,
)
from src.models.processed_news import ProcessedNews
from src.models.raw_news import RawNews
from src.services.news_records import delete_news_analysis
from src.services.relationship_graph import (
    articles_of,
    bridge_scores,
    build_graph,
    find_communities,
    find_path,
    sector_code,
    spread_shock,
)
from src.utils.news_relations import RELATION_TYPES, TOPICS, clean_topics, resolve_relations


def _link(source, target, strength=0.8, kind="news", **extra):
    return {"source": source, "target": target, "strength": strength, "kind": kind, **extra}


def _relation(source, target, kind, strength=1.0):
    return _link(source, target, strength, "relation", type=kind)


# ----- Replies of the model -----

def test_relations_need_two_known_companies_and_a_known_type():
    ids = {"tsmc": "TSM", "tsm": "TSM", "nvidia": "NVDA"}
    good = {"from": "TSMC", "to": "Nvidia", "type": "Supplies", "effect": -3, "confidence": "high"}
    found = resolve_relations([
        good, {**good, "from": "TSM"}, {**good, "to": "Unknown"}, {**good, "to": "TSM"},
        {**good, "type": "likes"}, "text", None,
    ], ids)
    assert len(found) == 1
    assert (found[0]["from"], found[0]["to"], found[0]["type"]) == ("TSM", "NVDA", "supplies")
    assert (found[0]["effect"], found[0]["confidence"]) == (-1.0, 0.5)
    assert resolve_relations(None, ids) == resolve_relations({"a": 1}, ids) == []


def test_topics_are_limited_to_the_known_ones():
    assert clean_topics(["AI", "ai", "weather", None, 3, "oil"]) == ["ai", "oil"]
    assert clean_topics("ai") == clean_topics(None) == []


def test_prompt_names_every_relation_type_and_topic():
    from src.agents.content_understanding_agent import ContentUnderstandingAgent

    agent = ContentUnderstandingAgent()
    for prompt in (agent.prompt_template, agent._get_fallback_prompt()):
        text = prompt.format(title="T", content="C")
        assert [word for word in (*RELATION_TYPES, *TOPICS) if word not in text] == []


# ----- Analysis without a database -----

def test_sector_names_of_yahoo_lead_to_the_sector_nodes():
    assert sector_code({"sector": "Financial Services"}) == "FIN"
    assert sector_code({"sector": None}) is sector_code(None) is sector_code({"sector": "Other"}) is None
    assert sector_code({"sector": "Communication Services"}) == "TELECOM"


def test_communities_separate_two_clusters():
    triangle = [("a", "b"), ("b", "c"), ("a", "c")]
    links = [_link(x, y) for x, y in triangle] + [_link(x.upper(), y.upper()) for x, y in triangle]
    links += [_link("a", "A", 0.1), _link("x", "y")]
    groups = find_communities(links)
    assert groups["a"] == groups["b"] == groups["c"] != groups["A"] == groups["B"] == groups["C"]
    assert "x" not in groups  # a mere pair is no group
    assert find_communities([]) == {}


def test_bridge_is_the_node_between_the_others():
    scores = bridge_scores([_link("a", "hub"), _link("b", "hub"), _link("c", "hub")])
    assert scores["hub"] == 1.0
    assert scores["a"] == 0.0
    assert bridge_scores([]) == {}


def test_bridges_share_paths_of_equal_length():
    # a - b - (c or d) - e: two shortest ways from b to e
    scores = bridge_scores([_link("a", "b"), _link("b", "c"), _link("b", "d"), _link("c", "e"), _link("d", "e")])
    # Pairs that lead through b: a-c, a-d, a-e, half of c-d; through c and d: half of a-e and b-e each
    assert scores == pytest.approx({"a": 0, "b": 1, "c": 1 / 3.5, "d": 1 / 3.5, "e": 0.5 / 3.5})


def test_shock_follows_direction_and_sign():
    links = [
        _relation("maker", "buyer", "acquires"), _relation("buyer", "rival", "competes_with"),
        _link("maker", "twin", 0.9, "correlation", sign=-1), _link("maker", "namesake", 1.0),
    ]
    hit = spread_shock(links, "maker")
    assert hit["maker"] == {"effect": -1.0, "step": 0, "via": None}
    assert hit["buyer"]["effect"] == -0.6
    assert hit["rival"]["effect"] == 0.36 and hit["rival"]["via"] == "buyer"
    assert hit["twin"]["effect"] == 0.54
    assert "namesake" not in hit  # sharing an article is no influence
    assert "rival" not in spread_shock(links, "maker", steps=1)
    assert set(spread_shock(links, "rival")) == {"rival", "buyer"}  # nothing flows back to the maker


def test_path_prefers_what_the_news_state_over_weak_links():
    links = [_link("a", "d", 0.05), _relation("b", "a", "supplies"), _relation("b", "c", "supplies"),
             _link("c", "d", 0.9), _link("a", "e", kind="sector"), _link("e", "x", kind="sector")]
    path = find_path(links, "a", "d")
    assert [(link["source"], link["target"]) for link in path] == [("b", "a"), ("b", "c"), ("c", "d")]
    assert find_path(links, "a", "x") == find_path(links, "a", "a") == find_path(links, "a", "?") == []


# ----- With a database -----

class World:
    """Companies and articles with ids of their own, removed afterwards."""

    def __init__(self):
        self.run = uuid.uuid4().hex[:6].upper()
        self.news = []

    def id(self, name):
        return f"{self.run}{name}"

    def companies(self, db, *names, sector=None):
        db.add_all(Entity(entity_id=self.id(name), entity_type="company", entity_name=name,
                          metadata_={"sector": sector}) for name in names)
        db.flush()

    def article(self, db, *names, days_ago=0.1, sentiment=0.5, event="other", duplicate_of=None, metadata=None):
        news_id = uuid.uuid4()
        self.news.append(news_id)
        db.add(RawNews(news_id=news_id, source="test", title=f"{self.run} {len(self.news)}", full_text="text",
                       url=f"https://test/{news_id}", content_hash=news_id.hex,
                       published_at=utc_now() - timedelta(days=days_ago)))
        db.flush()
        db.add(ProcessedNews(news_id=news_id, sentiment={"overall": sentiment}, event_type=event,
                             llm_metadata=metadata or {}))
        db.add(DataQualityScore(news_id=news_id, quality_score=1, validation_flags={}, duplicate_of=duplicate_of))
        db.add_all(NewsEntityMapping(news_id=news_id, entity_id=self.id(name), exposure_type="direct",
                                     confidence=1, sentiment=sentiment) for name in names)
        db.flush()
        return news_id

    def correlation(self, db, a, b, strength, recent=None):
        db.add_all(EntityRelationship(entity_from=self.id(x), entity_to=self.id(y), strength=strength,
                                      relationship_type="correlation",
                                      metadata_={"direction": "positive", "recent_correlation": recent})
                   for x, y in ((a, b), (b, a)))
        db.flush()

    def links(self, graph, kind):
        return {(link["source"].removeprefix(self.run), link["target"].removeprefix(self.run)): link
                for link in graph["links"] if link["kind"] == kind
                and any(link[end].startswith(self.run) for end in ("source", "target"))}


@pytest.fixture
def world():
    world = World()
    with SessionLocal() as db:
        yield world, db
        db.rollback()  # nothing of it was committed


@pytest.mark.requires_database
def test_shared_articles_connect_companies_and_reprints_do_not(world):
    world, db = world
    world.companies(db, "A", "B", "C", "OLD", sector="Technology")
    world.companies(db, *(f"M{n}" for n in range(13)))
    first = world.article(db, "A", "B", days_ago=20)
    world.article(db, "A", "B", days_ago=1)
    world.article(db, "B", "C", days_ago=2, event="legal")
    world.article(db, "A", "C", days_ago=1, duplicate_of=first)
    world.article(db, "A", "OLD", days_ago=20)
    world.article(db, *(f"M{n}" for n in range(13)))  # a roundup

    graph = build_graph(db, 7)
    links = world.links(graph, "news")
    assert set(links) == {("A", "B"), ("B", "C")}
    assert links["A", "B"]["count"] == 1 and not links["A", "B"]["new"]
    assert links["B", "C"]["new"]
    nodes = {node["id"]: node for node in graph["nodes"]}
    assert nodes[world.id("A")]["sector"] == "TECH"
    assert world.id("OLD") not in nodes

    assert set(world.links(build_graph(db, 30), "news")) == {("A", "B"), ("B", "C"), ("A", "OLD")}
    assert set(world.links(build_graph(db, 7, ["legal"]), "news")) == {("B", "C")}
    assert len(articles_of(db, world.id("A"), 7)) == 1
    assert len(articles_of(db, world.id("B"), 30, other=world.id("A"))) == 2


@pytest.mark.requires_database
def test_correlations_give_one_link_candidates_and_breaks(world):
    world, db = world
    world.companies(db, "HIT", "QUIET", "FAR")
    world.article(db, "HIT", sentiment=-1.0, days_ago=0.01)
    world.correlation(db, "HIT", "QUIET", 0.9, recent=0.1)
    world.correlation(db, "HIT", "FAR", 0.3)
    graph = build_graph(db, 7)
    links = world.links(graph, "correlation")
    assert set(links) == {("HIT", "QUIET")}
    assert links["HIT", "QUIET"]["broken"]
    candidate = next(item for item in graph["candidates"] if item["id"] == world.id("QUIET"))
    assert candidate["score"] < -0.5 and candidate["via"] == world.id("HIT")
    assert world.id("HIT") not in {item["id"] for item in graph["candidates"]}


@pytest.mark.requires_database
def test_relations_and_topics_become_directed_links(world):
    world, db = world
    world.companies(db, "MAKER", "BUYER")
    for days_ago, effect in ((40, 0.2), (1, -0.7)):
        news_id = world.article(db, "MAKER", "BUYER", days_ago=days_ago)
        db.add(NewsRelation(news_id=news_id, entity_from=world.id("MAKER"), entity_to=world.id("BUYER"),
                            relation_type="supplies", effect=effect, confidence=0.9, evidence=f"{effect}"))
        db.add(NewsTopic(news_id=news_id, topic="semiconductors"))
    db.flush()
    graph = build_graph(db, 7)
    relation = world.links(graph, "relation")["MAKER", "BUYER"]
    assert (relation["count"], relation["effect"], relation["evidence"]) == (2, -0.7, "-0.7")
    assert not relation["new"]
    assert ("topic:semiconductors", "MAKER") in world.links(graph, "topic")
    assert world.news[-1] in {row["news_id"] for row in articles_of(db, None, 7, topic="semiconductors")}

    delete_news_analysis(db, world.news)
    assert not db.scalars(select(NewsRelation).where(NewsRelation.news_id.in_(world.news))).all()
    assert not db.scalars(select(NewsTopic).where(NewsTopic.news_id.in_(world.news))).all()


@pytest.mark.requires_database
def test_a_topic_link_starts_with_its_first_article(world):
    world, db = world
    world.companies(db, "MAKER")
    for days_ago in (1, 5, 3):  # stored in no particular order
        db.add(NewsTopic(news_id=world.article(db, "MAKER", days_ago=days_ago), topic="semiconductors"))
        db.flush()
    link = world.links(build_graph(db, 7), "topic")["topic:semiconductors", "MAKER"]
    assert link["last"] - link["first"] == pytest.approx(4 * 86_400_000, abs=60_000)


@pytest.mark.requires_database
def test_every_link_ends_at_a_node_and_the_graph_is_plain_json(world):
    import json

    world, db = world
    world.companies(db, "A", "B", sector="Energy")
    news_id = world.article(db, "A", "B")
    db.add(NewsTopic(news_id=news_id, topic="oil"))
    db.flush()
    graph = json.loads(json.dumps(build_graph(db, 1)))
    ids = [node["id"] for node in graph["nodes"]]
    assert len(ids) == len(set(ids))
    assert all(link["source"] in ids and link["target"] in ids for link in graph["links"])
    assert f"news:{news_id}" in ids


@pytest.mark.requires_database
def test_entity_mapping_stores_the_relations_of_the_analysis(monkeypatch):
    world = World()
    maker, buyer = world.id("M"), world.id("B")
    relation = {"from": "Maker Inc", "to": buyer, "type": "supplies", "effect": -0.5, "confidence": 0.9,
                "mechanism": "fewer chips", "evidence": "Maker halts deliveries"}
    with SessionLocal() as db:
        world.article(db, metadata={
            "entities": [{"text": "Maker Inc", "type": "company", "ticker": maker},
                         {"text": "Buyer Inc", "type": "company", "ticker": buyer}],
            "relations": [relation, {**relation, "to": "Nobody"}], "topics": ["ai"],
        })
        db.commit()
    agent = EntityMappingAgent()
    monkeypatch.setattr(agent, "_verify_suggested_tickers", lambda _: None)
    monkeypatch.setattr(agent, "_normalize_ticker", lambda name, ticker: ticker)
    monkeypatch.setattr(agent, "_find_articles_without_mappings",
                        lambda db, *_: list(db.scalars(select(RawNews).where(RawNews.news_id.in_(world.news)))))
    try:
        assert agent.process_batch()["processed"] == 1
        with SessionLocal() as db:
            stored = db.scalars(select(NewsRelation).where(NewsRelation.news_id.in_(world.news))).one()
            assert (stored.entity_from, stored.entity_to, stored.effect) == (maker, buyer, -0.5)
            assert db.scalars(select(NewsTopic.topic).where(NewsTopic.news_id.in_(world.news))).all() == ["ai"]
    finally:
        with SessionLocal() as db:
            delete_news_analysis(db, world.news)
            db.execute(delete(RawNews).where(RawNews.news_id.in_(world.news)))
            db.execute(delete(Entity).where(Entity.entity_id.in_([maker, buyer])))
            db.commit()


@pytest.mark.requires_database
def test_backfill_asks_once_and_only_about_known_companies(monkeypatch):
    from scripts import backfill_relations as backfill

    world = World()
    with SessionLocal() as db:
        world.companies(db, "MAKER", "BUYER")
        world.article(db, "MAKER", "BUYER")
        world.article(db, "MAKER")  # nothing to relate
        db.commit()
    asked = []

    def reply(prompt, **_):
        asked.append(prompt)
        return {"relations": [{"from": "maker", "to": world.id("BUYER"), "type": "supplies"},
                              {"from": "maker", "to": "Nobody", "type": "sues"}], "topics": ["oil", "x"]}

    monkeypatch.setattr(backfill, "llm_service", SimpleNamespace(generate_json=reply, concurrency=2))
    own = backfill.pending
    monkeypatch.setattr(backfill, "pending", lambda *args: own(*args).where(RawNews.news_id.in_(world.news)))
    try:
        monkeypatch.setattr("sys.argv", ["backfill"])
        assert backfill.main() == 0 and asked == []
        monkeypatch.setattr("sys.argv", ["backfill", "--preview", "2"])
        assert backfill.main() == 0 and len(asked) == 1
        assert "competes_with" in asked[0] and "{{" not in asked[0] and world.id("MAKER") in asked[0]
        monkeypatch.setattr("sys.argv", ["backfill", "--apply"])
        assert backfill.main() == 0 and backfill.main() == 0
        assert len(asked) == 2
        monkeypatch.setattr("sys.argv", ["backfill", "--topics", "--apply"])
        assert backfill.main() == 0 and backfill.main() == 0
        assert len(asked) == 3  # only the article with a single company was left
        with SessionLocal() as db:
            stored = db.scalars(select(NewsRelation).where(NewsRelation.news_id.in_(world.news))).one()
            assert (stored.entity_from, stored.entity_to) == (world.id("MAKER"), world.id("BUYER"))
    finally:
        with SessionLocal() as db:
            delete_news_analysis(db, world.news)
            db.execute(delete(RawNews).where(RawNews.news_id.in_(world.news)))
            db.execute(delete(Entity).where(Entity.entity_id.in_([world.id("MAKER"), world.id("BUYER")])))
            db.commit()


# ----- Tab -----

def test_panel_survives_hostile_urls_and_missing_values():
    from src.gui.tabs.graph import _evidence, _overview

    nodes = {name: {"id": name, "name": name, "kind": "company"} for name in "ab"}
    link = {**_relation("a", "b", "sues"), "effect": None, "mechanism": None, "evidence": None,
            "title": "T", "url": "javascript:alert(1)"}
    assert "javascript" not in str(_evidence(link, nodes))
    empty = {"nodes": [], "links": [], "candidates": [], "contradictions": [], "broken": [], "bridges": [], "fresh": []}
    assert "Nothing stands out" in str(_overview(empty))


def test_library_is_loaded_on_demand_only():
    from src.gui.app import app

    page = app.server.test_client()
    assert page.get("/assets/graph3d.vendor.js").status_code == 200
    html = page.get("/").get_data(as_text=True)
    assert "relationship_graph.js" in html
    assert "graph3d.vendor.js" not in html


@pytest.mark.requires_database
def test_a_relation_stays_new_when_a_second_article_confirms_it(world):
    world, db = world
    world.companies(db, "MAKER", "BUYER")
    for days_ago in (3, 1):
        news_id = world.article(db, "MAKER", "BUYER", days_ago=days_ago)
        db.add(NewsRelation(news_id=news_id, entity_from=world.id("MAKER"), entity_to=world.id("BUYER"),
                            relation_type="supplies", effect=0.5, confidence=0.9, evidence="e"))
    db.flush()
    relation = world.links(build_graph(db, 7), "relation")["MAKER", "BUYER"]
    assert relation["count"] == 2 and relation["new"]
