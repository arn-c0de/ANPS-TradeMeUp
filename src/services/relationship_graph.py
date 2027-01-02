"""Nodes and links of the relationship graph: who is connected with whom, and how.

:func:`build_graph` returns plain JSON data, drawn by src/gui/assets/relationship_graph.js.
Times are milliseconds since 1970, as in JavaScript. Portfolio data never enters the graph.

A shared article or a correlation only says that two companies are connected. Only
the relations an article states (``NewsRelation``) have a direction.
"""
from collections import Counter, defaultdict
from collections.abc import Collection
from datetime import UTC, datetime, timedelta
from heapq import heappop, heappush
from itertools import combinations
from math import log, sqrt

import numpy as np
from sqlalchemy import Integer, case, cast, func, or_, select
from sqlalchemy.orm import Session

from src.agents.meta_strategy_agent import ENSEMBLE_MODEL_VERSION
from src.models.analysis import (
    FactVerification,
    ImpactScore,
    SignalDecayModel,
    SurpriseScore,
)
from src.models.data_quality import DataQualityScore
from src.models.database import utc_now
from src.models.entities import (
    Entity,
    EntityRelationship,
    NewsEntityMapping,
    NewsRelation,
    NewsTopic,
)
from src.models.predictions import Prediction, PredictionOutcome
from src.models.processed_news import ProcessedNews, sentiment_overall_sql
from src.models.raw_news import RawNews
from src.services.entity_queries import stands_for_something
from src.services.market_regime import latest_regime
from src.utils.json_helpers import ensure_dict
from src.utils.news_relations import TOPICS
from src.utils.prediction_math import (
    direction_from_probabilities,
    get_expected_return_pct,
    news_freshness,
)

MAX_ENTITIES = 300
MAX_UNMENTIONED = 100  # of them, companies that are only connected with the news
MAX_NEWS = 250

# An article naming more is a market roundup, which connects nobody
MAX_NAMED_TOGETHER = 12

# A connection is new if it appeared within this time, and not in the month before
NEW_CONNECTION_DAYS = 7
HISTORY_DAYS = 30

# Stated relations such as a supplier outlast the article
RELATION_DAYS = 365

# Predictions, realized moves and "no news yet" refer to this horizon
HORIZON = "1d"
QUIET_DAYS = 2
MIN_SCORED_PREDICTIONS = 10

MIN_CORRELATION = 0.5
CANDIDATE_CORRELATION = 0.6
# The correlation of 20 days varies by about 0.2 by chance alone
BROKEN_CORRELATION_DROP = 0.5

CONTRADICTION_SENTIMENT = 0.3
CONTRADICTION_MOVE_PCT = 2.0

MAX_COMMUNITIES = 8  # as many as there are colors; the rest stays gray
LIST_LENGTH = 8

# Part of a shock that passes each step
SHOCK_DAMPING = 0.6

# Yahoo's sector names, lower case, by the codes of the entity mapping
SECTOR_CODES = {
    "technology": "TECH", "financial services": "FIN", "financial": "FIN", "finance": "FIN",
    "healthcare": "HEALTH", "energy": "ENERGY", "consumer": "CONSUMER",
    "consumer cyclical": "CONSUMER", "consumer defensive": "CONSUMER",
    "industrials": "INDUST", "industrial": "INDUST", "basic materials": "MAT", "materials": "MAT",
    "utilities": "UTIL", "real estate": "REIT", "communication services": "TELECOM",
    "telecom": "TELECOM",
}


def _ms(moment: datetime) -> int:
    return int((moment if moment.tzinfo else moment.replace(tzinfo=UTC)).timestamp() * 1000)


def _round(value: float | None, digits: int = 3) -> float | None:
    return None if value is None else round(float(value), digits)


def _mean_sentiment(rows, weights=None) -> float | None:
    """Average sentiment of mentions. A failed analysis has none, which is no neutral mood."""
    known = [(row.sentiment, weight) for row, weight in zip(rows, weights or [1.0] * len(rows), strict=True)
             if row.sentiment is not None]
    return sum(value * weight for value, weight in known) / sum(weight for _, weight in known) if known else None


def sector_code(metadata) -> str | None:
    """Entity id of the sector of a company, if its metadata names one."""
    sector = ensure_dict(metadata).get("sector")
    return SECTOR_CODES.get(sector.strip().lower()) if isinstance(sector, str) else None


# ----- Loading -----

def _load_mentions(db: Session, since: datetime, events: list[str]) -> list:
    """One row per article and entity, without reprints."""
    statement = (
        select(
            NewsEntityMapping.news_id, NewsEntityMapping.entity_id, NewsEntityMapping.exposure_type,
            func.coalesce(NewsEntityMapping.sentiment, sentiment_overall_sql()).label("sentiment"),
            RawNews.published_at, ProcessedNews.event_type,
            SignalDecayModel.half_life_days,
        )
        .join(RawNews, RawNews.news_id == NewsEntityMapping.news_id)
        .outerjoin(ProcessedNews, ProcessedNews.news_id == RawNews.news_id)
        .outerjoin(DataQualityScore, DataQualityScore.news_id == RawNews.news_id)
        .outerjoin(SignalDecayModel, SignalDecayModel.news_id == RawNews.news_id)
        .where(RawNews.published_at >= since, DataQualityScore.duplicate_of.is_(None), stands_for_something())
        .order_by(RawNews.published_at, NewsEntityMapping.news_id, NewsEntityMapping.entity_id)
    )
    if events:
        statement = statement.where(ProcessedNews.event_type.in_(events))
    return list(db.execute(statement))


def _freshness(row, now: datetime) -> float:
    """Part of the effect of an article that is left, 0 to 1."""
    hours = max(0.0, (now - row.published_at).total_seconds() / 3600)
    if row.half_life_days and row.half_life_days > 0:
        return 0.5 ** (hours / 24 / row.half_life_days)
    return news_freshness(hours)


def _latest_predictions(db: Session, ids, since: datetime) -> dict[str, dict]:
    rows = db.execute(
        select(Prediction.entity_id, Prediction.direction_probabilities, Prediction.expected_return,
               Prediction.confidence, Prediction.calibrated_confidence, Prediction.timestamp,
               Prediction.prediction_id, PredictionOutcome.actual_return)
        .outerjoin(PredictionOutcome, PredictionOutcome.prediction_id == Prediction.prediction_id)
        .where(Prediction.entity_id.in_(ids), Prediction.horizon == HORIZON, Prediction.timestamp >= since)
        .distinct(Prediction.entity_id)
        .order_by(Prediction.entity_id, Prediction.timestamp.desc(), PredictionOutcome.evaluation_timestamp.desc())
    )
    return {row.entity_id: {
        "direction": direction_from_probabilities(row.direction_probabilities),
        "confidence": _round(row.confidence if row.calibrated_confidence is None else row.calibrated_confidence),
        "expected": _round(get_expected_return_pct(row), 2),
        "horizon": HORIZON, "time": _ms(row.timestamp),
        "move": _round(row.actual_return, 2),
    } for row in rows}


def _hit_rates(db: Session, ids, since: datetime) -> dict[str, dict]:
    rows = db.execute(
        select(Prediction.entity_id, func.count().label("scored"),
               func.sum(cast(PredictionOutcome.horizon_correct, Integer)).label("hits"))
        .join(PredictionOutcome, PredictionOutcome.prediction_id == Prediction.prediction_id)
        .where(Prediction.entity_id.in_(ids), PredictionOutcome.horizon_resolved_at >= since,
               PredictionOutcome.horizon_correct.is_not(None),
               # Ensembles repeat the predictions they are made of
               Prediction.model_version.is_distinct_from(ENSEMBLE_MODEL_VERSION))
        .group_by(Prediction.entity_id).having(func.count() >= MIN_SCORED_PREDICTIONS)
    )
    return {row.entity_id: {"hits": int(row.hits), "scored": row.scored} for row in rows}


def _regime(db: Session) -> dict | None:
    regime = latest_regime(db)
    if regime is None:
        return None
    return {**{key: value for key, value in ensure_dict(regime.regime).items() if isinstance(value, str)},
            "time": _ms(regime.timestamp)}


# ----- Links -----

def _pairs(rows, pairable: set[str], sectors: Collection[str] = ()) -> dict[tuple[str, str], list]:
    """(time, weight) per shared article, by pair of entities."""
    articles = defaultdict(list)
    for row in rows:
        articles[row.news_id].append(row)
    pairs = defaultdict(list)
    for mentions in articles.values():
        companies = {row.entity_id for row in mentions}.difference(sectors)
        named = sorted(companies & pairable)
        # Also those that are not shown: a roundup stays one
        if len(named) < 2 or len(companies) > MAX_NAMED_TOGETHER:
            continue
        # The more companies share an article, the less it says about two of them
        for pair in combinations(named, 2):
            pairs[pair].append((mentions[0].published_at, 1 / (len(companies) - 1)))
    return pairs


def _co_mention_links(pairs, start: datetime, now: datetime, oldest: datetime | None) -> list[dict]:
    new_since = now - timedelta(days=NEW_CONNECTION_DAYS)
    # Without older articles everything would look new
    has_history = oldest is not None and oldest < new_since - timedelta(days=1)
    links = []
    for (source, target), shared in pairs.items():
        shown = [(moment, weight) for moment, weight in shared if moment >= start]
        if not shown:
            continue
        weight = sum(weight for _, weight in shown)
        links.append({
            "source": source, "target": target, "kind": "news", "count": len(shown),
            "strength": _round(1 - 0.5 ** weight), "first": _ms(shown[0][0]), "last": _ms(shown[-1][0]),
            "new": has_history and shared[0][0] >= new_since,
        })
    return links


def _correlation_links(db: Session) -> list[dict]:
    """One link per pair; the agent stores both directions."""
    links = {}
    for row in db.execute(
        select(EntityRelationship.entity_from, EntityRelationship.entity_to, EntityRelationship.strength,
               EntityRelationship.metadata_.label("details"))
        .where(EntityRelationship.relationship_type == "correlation",
               EntityRelationship.strength >= MIN_CORRELATION)
        .order_by(EntityRelationship.created_at)
    ):
        details = ensure_dict(row.details)
        sign = -1 if details.get("direction") == "negative" else 1
        recent = details.get("recent_correlation")
        source, target = sorted((row.entity_from, row.entity_to))
        links[source, target] = {
            "source": source, "target": target, "kind": "correlation",
            "strength": _round(row.strength), "sign": sign, "recent": _round(recent),
            "broken": recent is not None and row.strength - sign * recent >= BROKEN_CORRELATION_DROP,
        }
    return list(links.values())


def _relation_links(db: Session, now: datetime, events: list[str]) -> list[dict]:
    """Stated relations, one link per direction and type with its latest evidence."""
    statement = (
        # Columns, as building an object for each of thousands of rows takes longer than the query
        select(NewsRelation.entity_from, NewsRelation.entity_to, NewsRelation.relation_type,
               NewsRelation.confidence, NewsRelation.effect, NewsRelation.mechanism, NewsRelation.evidence,
               RawNews.published_at, RawNews.title, RawNews.url)
        .join(RawNews, RawNews.news_id == NewsRelation.news_id)
        .where(RawNews.published_at >= now - timedelta(days=RELATION_DAYS))
        .order_by(RawNews.published_at, NewsRelation.relation_id)
    )
    if events:
        statement = statement.join(ProcessedNews, ProcessedNews.news_id == RawNews.news_id).where(
            ProcessedNews.event_type.in_(events))
    links: dict[tuple, dict] = {}
    for relation in db.execute(statement):
        published = relation.published_at
        key = (relation.entity_from, relation.entity_to, relation.relation_type)
        earlier = links.get(key)
        confidence = relation.confidence if relation.confidence is not None else 0.5
        links[key] = {
            "source": key[0], "target": key[1], "kind": "relation", "type": key[2],
            "count": (earlier["count"] if earlier else 0) + 1,
            "strength": _round(max(confidence, earlier["strength"] if earlier else 0.0)),
            "first": earlier["first"] if earlier else _ms(published), "last": _ms(published),
            # By its first article: a second one that confirms it does not make it old
            "new": earlier["new"] if earlier else published >= now - timedelta(days=NEW_CONNECTION_DAYS),
            "effect": _round(relation.effect), "mechanism": relation.mechanism,
            "evidence": relation.evidence, "title": relation.title, "url": relation.url,
        }
    return list(links.values())


# ----- Analysis of the finished graph -----

def _neighbours(links) -> dict[str, dict[str, float]]:
    """Undirected weight between every two connected nodes."""
    weights: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for link in links:
        for a, b in ((link["source"], link["target"]), (link["target"], link["source"])):
            weights[a][b] += link["strength"]
    return weights


def find_communities(links) -> dict[str, int]:
    """Groups of closely connected nodes, 0 being the largest.

    Moves each node to the group that raises the modularity most, until none
    moves (first phase of the Louvain method). Groups of two are left out.
    """
    weights = _neighbours(links)
    degree = {node: sum(near.values()) for node, near in weights.items()}
    total = sum(degree.values())
    if not total:
        return {}
    group = {node: node for node in weights}
    size = dict(degree)
    for _ in range(30):
        moved = False
        for node in sorted(weights, key=lambda n: (-degree[n], n)):
            old = group[node]
            size[old] -= degree[node]
            linked: dict[str, float] = defaultdict(float)
            for other, weight in weights[node].items():
                linked[group[other]] += weight
            gains = {name: weight - size[name] * degree[node] / total for name, weight in linked.items()}
            best = max(sorted(gains), key=gains.get)
            if gains[best] <= gains.get(old, -size[old] * degree[node] / total) + 1e-9:
                best = old
            group[node] = best
            size[best] += degree[node]
            moved |= best != old
        if not moved:
            break
    members = Counter(group.values())
    ranked = [name for name, count in sorted(members.items(), key=lambda item: (-item[1], item[0]))
              if count > 2][:MAX_COMMUNITIES]
    return {node: ranked.index(name) for node, name in group.items() if name in ranked}


def bridge_scores(links) -> dict[str, float]:
    """How many shortest paths between others lead through each node (Brandes), 0 to 1.

    Goes from all nodes at once: row i of every matrix belongs to the paths that start at node i.
    """
    near = _neighbours(links)
    if not near:
        return {}
    place = {node: number for number, node in enumerate(near)}
    joined = np.zeros((len(near), len(near)))
    for node, others in near.items():
        joined[place[node], [place[other] for other in others]] = 1.0

    # Number of shortest paths to the nodes at each distance
    steps = [np.eye(len(near))]
    reached = steps[0] > 0
    while True:
        paths = np.where(reached, 0.0, steps[-1] @ joined)
        if not paths.any():
            break
        steps.append(paths)
        reached |= paths > 0

    # Back from the farthest ones: each node passes its share on to those before it
    share = np.zeros_like(joined)
    for before, paths in zip(steps[-2::-1], steps[:0:-1], strict=True):
        passed = np.divide(1 + share, paths, out=np.zeros_like(share), where=paths > 0)
        share += before * (passed @ joined)
    np.fill_diagonal(share, 0.0)
    score = share.sum(axis=0)
    top = score.max()
    return dict(zip(near, (score / top).tolist(), strict=True)) if top else {}


def _influences(links) -> dict[str, list[tuple[str, float, dict]]]:
    """Where an effect on a node goes on to: (node, signed strength, link)."""
    reach = defaultdict(list)
    for link in links:
        if link["kind"] == "correlation":
            weight = link["strength"] * link["sign"]
            reach[link["source"]].append((link["target"], weight, link))
            reach[link["target"]].append((link["source"], weight, link))
        elif link["kind"] == "relation":
            # A rival gains from what hurts the other one; a lawsuit works the same way
            sign = -1 if link["type"] in ("competes_with", "sues") else 1
            weight = link["strength"] * sign
            reach[link["source"]].append((link["target"], weight, link))
            # A supplier suffers from a customer that buys less, as the customer does from a shortage
            if link["type"] in ("competes_with", "partners_with", "supplies"):
                reach[link["target"]].append((link["source"], weight, link))
    return reach


def spread_shock(links, start: str, steps: int = 2, negative: bool = True) -> dict[str, dict]:
    """Rough estimate of who a shock at one company reaches, by the strongest path.

    Follows stated relations and correlations, never mere shared articles.
    Returns ``{entity_id: {"effect", "step", "via"}}`` with effects from -1 to 1.
    """
    reach = _influences(links)
    found = {start: {"effect": -1.0 if negative else 1.0, "step": 0, "via": None}}
    edge = [start]
    for step in range(1, steps + 1):
        reached: dict[str, dict] = {}
        for node in edge:
            for other, weight, _ in reach.get(node, ()):
                effect = found[node]["effect"] * weight * SHOCK_DAMPING
                known = reached.get(other) or found.get(other)
                if known is None or abs(effect) > abs(known["effect"]):
                    reached[other] = {"effect": effect, "step": step, "via": node}
        found |= reached
        edge = sorted(reached)
    return {node: {**hit, "effect": _round(hit["effect"])} for node, hit in found.items()}


def find_path(links, start: str, end: str) -> list[dict]:
    """The closest chain of links between two companies, in order; empty if there is none.

    Prefers few and strong links, whatever their direction. A common sector is no connection.
    """
    near = defaultdict(list)
    for link in links:
        if link["kind"] in ("news", "relation", "correlation"):
            # What the news states explains more than a statistical connection
            cost = 0.3 - log(max(link["strength"], 0.01)) + (0 if link["kind"] == "relation" else 0.5)
            near[link["source"]].append((link["target"], cost, link))
            near[link["target"]].append((link["source"], cost, link))
    best, before = {start: 0.0}, {}
    queue = [(0.0, start)]
    while queue:
        cost, node = heappop(queue)
        if node == end:
            break
        if cost > best[node]:
            continue
        for other, step, link in near[node]:
            if cost + step < best.get(other, float("inf")):
                best[other] = cost + step
                before[other] = (node, link)
                heappush(queue, (cost + step, other))
    path = []
    while end in before and end != start:
        end, link = before[end]
        path.append(link)
    return path[::-1]


def _find_candidates(links, affected: dict[str, float], quiet: set[str]) -> list[dict]:
    """Companies without news of their own whose closest connections have some."""
    # Several links with one company, such as a relation stated from both sides, are one reason
    reasons: dict[str, dict[str, float]] = defaultdict(dict)
    for source, targets in _influences(links).items():
        if source not in affected:
            continue
        for target, weight, link in targets:
            strong = link["kind"] == "relation" or link["strength"] >= CANDIDATE_CORRELATION
            if target in quiet and strong:
                effect = affected[source] * weight
                if abs(effect) >= abs(reasons[target].get(source, 0.0)):
                    reasons[target][source] = effect
    candidates = []
    for node, effects in reasons.items():
        score = sum(effects.values()) / sqrt(len(effects))
        because = max(effects, key=lambda source: abs(effects[source]))
        candidates.append({"id": node, "score": _round(score), "via": because, "count": len(effects)})
    return sorted((c for c in candidates if abs(c["score"]) >= 0.1),
                  key=lambda c: (-abs(c["score"]), c["id"]))[:LIST_LENGTH]


# ----- The graph -----

def build_graph(db: Session, days: int = 7, events: list[str] | None = None) -> dict:
    """Nodes, links and findings for the news of the last ``days`` days.

    ``events`` limits the articles, and everything derived from them, to these event types.
    """
    now = utc_now()
    start = now - timedelta(days=days)
    events = sorted(events or [])
    rows = _load_mentions(db, min(start, now - timedelta(days=NEW_CONNECTION_DAYS + HISTORY_DAYS)), events)
    shown = [row for row in rows if row.published_at >= start]

    mentions = defaultdict(list)
    for row in shown:
        mentions[row.entity_id].append(row)
    correlations, relations = _correlation_links(db), _relation_links(db, now, events)

    # The most mentioned ones, and those connected with them that have no news
    ranked = sorted(mentions, key=lambda node: (-len(mentions[node]), node))[:MAX_ENTITIES]
    linked = Counter(
        other for link in (*relations, *correlations)
        for node, other in ((link["source"], link["target"]), (link["target"], link["source"]))
        if node in mentions and other not in mentions
    )
    chosen = {*ranked, *(node for node, _ in sorted(linked.items(), key=lambda item: (-item[1], item[0]))
                         [:min(MAX_UNMENTIONED, max(0, MAX_ENTITIES - len(ranked)))])}
    entities = {entity.entity_id: entity for entity in db.scalars(
        select(Entity).where(or_(Entity.entity_id.in_(chosen), Entity.entity_type == "sector")))}
    priced = {node for node, entity in entities.items() if entity.entity_type != "sector"}

    links = [link for link in (
        *_co_mention_links(_pairs(rows, priced, entities.keys() - priced), start, now, rows[0].published_at if rows else None),
        *correlations, *relations,
    ) if link["source"] in priced and link["target"] in priced]
    communities, bridges = find_communities(links), bridge_scores(links)

    nodes = _entity_nodes(db, entities, mentions, now)
    for node_id, node in nodes.items():
        node["group"] = communities.get(node_id)
        node["bridge"] = _round(bridges.get(node_id, 0.0))
        if node["sector"] in entities:
            links.append({"source": node_id, "target": node["sector"], "kind": "sector", "strength": 0.3})
    connected = {end for link in links for end in (link["source"], link["target"])}
    nodes = {key: node for key, node in nodes.items()
             if node["kind"] != "sector" or node["mentions"] or key in connected}

    topic_nodes, topic_links = _topics(db, shown, nodes, start, events)
    news_nodes, news_links = _news(db, shown, nodes, now)

    quiet_since = now - timedelta(days=QUIET_DAYS)
    recent = defaultdict(list)
    for row in rows:  # not only those shown, which can be the news of a single day
        if row.published_at >= quiet_since:
            recent[row.entity_id].append(row)
    affected = {node: sum((row.sentiment or 0.0) * _freshness(row, now) for row in fresh)
                / max(sum(row.sentiment is not None for row in fresh), 1)
                for node, fresh in recent.items()}
    quiet = {node for node in priced if node not in affected and entities[node].entity_type == "company"}
    companies = [node for node in nodes.values() if node["kind"] == "company"]
    return {
        "nodes": [*nodes.values(), *topic_nodes, *news_nodes],
        "links": [*links, *topic_links, *news_links],
        "start": _ms(start), "end": _ms(now), "days": days,
        "regime": _regime(db),
        "candidates": _find_candidates(links, affected, quiet),
        "contradictions": [node["id"] for node in sorted(
            (node for node in companies if node["contradiction"]),
            key=lambda node: -abs(node["prediction"]["move"]))][:LIST_LENGTH],
        "broken": sorted((link for link in links if link.get("broken")),
                         key=lambda link: link["recent"] * link["sign"] - link["strength"])[:LIST_LENGTH],
        "bridges": [node["id"] for node in sorted(companies, key=lambda node: (-node["bridge"], node["id"]))
                    if node["bridge"] >= 0.1][:LIST_LENGTH],
        "fresh": sorted((link for link in links if link.get("new")),
                        key=lambda link: (link["kind"] != "relation", -link["strength"]))[:LIST_LENGTH],
    }


def _entity_nodes(db: Session, entities: dict[str, Entity], mentions, now: datetime) -> dict[str, dict]:
    predictions = _latest_predictions(db, entities, now - timedelta(days=7))
    hit_rates = _hit_rates(db, entities, now - timedelta(days=90))
    surprises: dict[str, float] = defaultdict(float)
    for entity_id, surprise in db.execute(
        select(NewsEntityMapping.entity_id, func.max(func.abs(SurpriseScore.surprise_normalized)))
        .join(SurpriseScore, SurpriseScore.news_id == NewsEntityMapping.news_id)
        .join(RawNews, RawNews.news_id == NewsEntityMapping.news_id)
        .where(NewsEntityMapping.exposure_type == "direct", RawNews.published_at >= now - timedelta(days=7))
        .group_by(NewsEntityMapping.entity_id)
    ):
        surprises[entity_id] = surprise or 0.0

    nodes = {}
    for node_id, entity in entities.items():
        found = mentions.get(node_id, ())
        weights = [max(_freshness(row, now), 0.01) for row in found]
        sentiment = _mean_sentiment(found, weights) if found else 0.0
        prediction = predictions.get(node_id)
        move = (prediction or {}).get("move")
        since = [row.sentiment for row in found if prediction and row.sentiment is not None and _ms(row.published_at) <= prediction["time"]]
        before = sum(since[-5:]) / len(since[-5:]) if since else 0.0
        nodes[node_id] = {
            "id": node_id, "kind": entity.entity_type, "name": entity.entity_name,
            "sector": sector_code(entity.metadata_) if entity.entity_type == "company" else None,
            "mentions": len(found), "sentiment": _round(sentiment),
            "fresh": _round(max(weights, default=0.0)),
            "first": _ms(found[0].published_at) if found else None,
            "last": _ms(found[-1].published_at) if found else None,
            "prediction": prediction, "hit_rate": hit_rates.get(node_id),
            "surprise": _round(surprises[node_id], 2) if surprises[node_id] >= 1 else None,
            # The news before the prediction said one thing, the price did the other
            "contradiction": bool(move is not None and abs(before) >= CONTRADICTION_SENTIMENT
                                  and abs(move) >= CONTRADICTION_MOVE_PCT and before * move < 0),
        }
    return nodes


def _topics(db: Session, shown, nodes: dict[str, dict], start: datetime, events: list[str]) -> tuple[list, list]:
    """Topics of the companies, with all articles that articles_of() lists for a topic."""
    named = defaultdict(list)
    for row in shown:
        if row.entity_id in nodes and nodes[row.entity_id]["kind"] == "company":
            named[row.news_id].append(row)
    shared = defaultdict(list)
    articles = defaultdict(set)
    statement = (
        select(NewsTopic.news_id, NewsTopic.topic).join(RawNews, RawNews.news_id == NewsTopic.news_id)
        .outerjoin(DataQualityScore, DataQualityScore.news_id == RawNews.news_id)
        .where(DataQualityScore.duplicate_of.is_(None), RawNews.published_at >= start, NewsTopic.topic.in_(list(TOPICS)))
    )
    if events:
        statement = statement.join(ProcessedNews, ProcessedNews.news_id == RawNews.news_id).where(
            ProcessedNews.event_type.in_(events))
    for news_id, topic in db.execute(statement):
        articles[topic].add(news_id)
        for row in named.get(news_id, ()):
            shared[topic, row.entity_id].append(row)
    links = [{
        "source": f"topic:{topic}", "target": entity_id, "kind": "topic", "count": len(rows),
        "strength": _round(1 - 0.5 ** len(rows)), "first": _ms(min(row.published_at for row in rows)),
        "last": _ms(max(row.published_at for row in rows)),
        "effect": _round(_mean_sentiment(rows)),
    } for (topic, entity_id), rows in shared.items()]
    first = {link["source"]: 0 for link in links}
    for topic in first:
        first[topic] = min(link["first"] for link in links if link["source"] == topic)
    return [{
        "id": f"topic:{topic}", "kind": "topic", "name": TOPICS[topic][0], "topic": TOPICS[topic][1],
        "mentions": len(ids), "first": first[f"topic:{topic}"], "fresh": 1.0,
    } for topic, ids in articles.items() if f"topic:{topic}" in first], links


def _news(db: Session, shown, nodes: dict[str, dict], now: datetime) -> tuple[list, list]:
    """The articles that matter most now, and what each means for its entities."""
    named = defaultdict(list)
    for row in shown:
        if row.entity_id in nodes:
            named[row.news_id].append(row)
    impact = defaultdict(dict)
    for news_id, entity_id, score in db.execute(
        select(ImpactScore.news_id, ImpactScore.entity_id, func.max(ImpactScore.impact_score))
        .join(RawNews, RawNews.news_id == ImpactScore.news_id)
        .where(RawNews.published_at >= shown[0].published_at if shown else False)
        .group_by(ImpactScore.news_id, ImpactScore.entity_id)
    ):
        impact[news_id][entity_id] = score
    ranked = sorted(named, key=lambda news_id: (
        -max(impact[news_id].values(), default=0.1) * _freshness(named[news_id][0], now), str(news_id)))[:MAX_NEWS]
    details = {row.news_id: row for row in db.execute(
        select(RawNews.news_id, RawNews.title, RawNews.source,
               func.max(case((FactVerification.contradictions_found > 0, 1), else_=0)).label("doubtful"))
        .outerjoin(FactVerification, FactVerification.news_id == RawNews.news_id)
        .where(RawNews.news_id.in_(ranked)).group_by(RawNews.news_id))}
    news_nodes, links = [], []
    for news_id in ranked:
        rows, detail = named[news_id], details[news_id]
        moment, key = _ms(rows[0].published_at), f"news:{news_id}"
        news_nodes.append({
            "id": key, "kind": "news", "name": detail.title, "source": detail.source,
            "event": rows[0].event_type, "first": moment, "fresh": _round(_freshness(rows[0], now)),
            "sentiment": _round(_mean_sentiment(rows)),
            "doubtful": bool(detail.doubtful), "mentions": len(rows),
        })
        links += [{
            "source": key, "target": row.entity_id, "kind": "article", "first": moment,
            "strength": _round(impact[news_id].get(row.entity_id, 0.2)), "effect": _round(row.sentiment),
        } for row in rows]
    return news_nodes, links


def articles_of(db: Session, entity_id: str | None, days: int, *, other: str | None = None,
                topic: str | None = None, events: list[str] | None = None, limit: int = 12) -> list[dict]:
    """Latest articles naming an entity, another one, and a topic; whichever are given."""
    overall = sentiment_overall_sql()
    statement = (
        select(RawNews.news_id, RawNews.title, RawNews.url, RawNews.source, RawNews.published_at,
               ProcessedNews.event_type, ProcessedNews.summary_short,
               (func.coalesce(NewsEntityMapping.sentiment, overall) if entity_id else overall).label("sentiment"))
        .select_from(RawNews)
        .outerjoin(ProcessedNews, ProcessedNews.news_id == RawNews.news_id)
        .outerjoin(DataQualityScore, DataQualityScore.news_id == RawNews.news_id)
        .where(DataQualityScore.duplicate_of.is_(None),
               RawNews.published_at >= utc_now() - timedelta(days=days))
        .order_by(RawNews.published_at.desc()).limit(limit)
    )
    if entity_id:
        statement = statement.join(NewsEntityMapping, NewsEntityMapping.news_id == RawNews.news_id).where(
            NewsEntityMapping.entity_id == entity_id)
    if other:
        statement = statement.where(RawNews.news_id.in_(
            select(NewsEntityMapping.news_id).where(NewsEntityMapping.entity_id == other)))
    if topic:
        statement = statement.where(RawNews.news_id.in_(
            select(NewsTopic.news_id).where(NewsTopic.topic == topic)))
    if events:
        statement = statement.where(ProcessedNews.event_type.in_(events))
    return [dict(row._mapping) for row in db.execute(statement)]
