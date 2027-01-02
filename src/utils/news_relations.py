"""Relations and topics that the content analysis finds in an article.

The lists here are also named in config/prompts/content_understanding.txt.
"""
from src.utils.json_helpers import bounded_number, ensure_list, plain_text

# In ProcessedNews.llm_metadata, until the entity mapping knows the tickers
RELATIONS_KEY = "relations"
TOPICS_KEY = "topics"

# Label of each relation, read as "<from> <label> <to>"
RELATION_TYPES = {
    "supplies": "supplies",
    "competes_with": "competes with",
    "acquires": "acquires",
    "sues": "sues",
    "partners_with": "partners with",
    "invests_in": "invests in",
    "affects": "affects",
}

# Topics by key: (label, kind). A fixed list, as free words would never connect two articles.
TOPICS = {
    "ai": ("Artificial intelligence", "theme"),
    "semiconductors": ("Semiconductors", "theme"),
    "data_centers": ("Data centers", "theme"),
    "cybersecurity": ("Cybersecurity", "theme"),
    "electric_vehicles": ("Electric vehicles", "theme"),
    "renewables": ("Renewable energy", "theme"),
    "nuclear": ("Nuclear power", "theme"),
    "tariffs": ("Tariffs and trade", "theme"),
    "sanctions": ("Sanctions and export controls", "theme"),
    "interest_rates": ("Interest rates", "theme"),
    "inflation": ("Inflation", "theme"),
    "labor": ("Jobs and strikes", "theme"),
    "antitrust": ("Antitrust", "theme"),
    "regulation": ("Regulation", "theme"),
    "media": ("Media and streaming", "theme"),
    "housing": ("Housing", "theme"),
    "defense": ("Defense", "theme"),
    "supply_shortage": ("Supply shortage", "theme"),
    "consumer_demand": ("Consumer demand", "theme"),
    "drug_approval": ("Drug approvals", "theme"),
    "crypto": ("Cryptocurrencies", "theme"),
    "oil": ("Oil", "commodity"),
    "natural_gas": ("Natural gas", "commodity"),
    "gold": ("Gold", "commodity"),
    "copper": ("Copper", "commodity"),
    "lithium": ("Lithium", "commodity"),
    "rare_earths": ("Rare earths", "commodity"),
    "usa": ("United States", "country"),
    "china": ("China", "country"),
    "europe": ("Europe", "country"),
    "japan": ("Japan", "country"),
    "taiwan": ("Taiwan", "country"),
    "india": ("India", "country"),
    "russia": ("Russia", "country"),
    "middle_east": ("Middle East", "country"),
}

MAX_RELATIONS = 5
MAX_TOPICS = 4


def clean_relations(value) -> list[dict]:
    """The usable relations of a model reply; companies are still names or tickers."""
    relations = []
    for item in ensure_list(value):
        if not isinstance(item, dict):
            continue
        source, target = (plain_text(item.get(key)) or "" for key in ("from", "to"))
        kind = (plain_text(item.get("type")) or "").strip().lower()
        if not source.strip() or not target.strip() or kind not in RELATION_TYPES:
            continue
        relations.append({
            "from": source.strip(), "to": target.strip(), "type": kind,
            "effect": bounded_number(item.get("effect"), -1.0, 1.0, None),
            "confidence": bounded_number(item.get("confidence"), 0.0, 1.0, 0.5),
            "mechanism": plain_text(item.get("mechanism")),
            "evidence": plain_text(item.get("evidence")),
        })
    return relations[:MAX_RELATIONS]


def clean_topics(value) -> list[str]:
    """The known topics of a model reply, each once."""
    topics = ((plain_text(item) or "").strip().lower() for item in ensure_list(value))
    return list(dict.fromkeys(topic for topic in topics if topic in TOPICS))[:MAX_TOPICS]


def resolve_relations(relations, ids: dict[str, str]) -> list[dict]:
    """Relations between two different companies of the article, with their entity ids.

    ``ids`` maps lower-case names and tickers to entity ids. A company that was
    not accepted as an entity is unknown, and its relations are dropped.
    """
    found: dict[tuple, dict] = {}
    for relation in clean_relations(relations):
        source, target = (ids.get(relation[key].casefold()) for key in ("from", "to"))
        if source and target and source != target:
            found.setdefault((source, target, relation["type"]),
                             {**relation, "from": source, "to": target})
    return list(found.values())
