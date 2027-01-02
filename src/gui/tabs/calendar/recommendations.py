"""Calendar tab: what the predictions and the rules of the strategies suggest for an event.

The same signals as in the Portfolio tab. Until enough predictions have ended and they beat
their yardstick, they only name a direction and never say buy or sell.
"""
from collections.abc import Collection
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from src.gui.tabs.strategies import latest_signals
from src.gui.utils.key_figures import counted
from src.gui.utils.time_format import local_time
from src.models.database import engine
from src.services.event_calendar import CalendarEvent, regions_of
from src.services.event_hit_rate import REPORT, Score
from src.services.portfolio_advice import (
    BUY_SCORE,
    MIN_IDEA_PREDICTIONS,
    MIN_SCORED,
    REDUCE_SCORE,
    HitRate,
    judged_from,
    load_hit_rate,
    load_signals,
    signals_fail,
    signals_unproven,
)
from src.strategies.catalog import EVIDENCE, load_strategies
from src.strategies.outlook import next_session
from src.strategies.schedule import session_hours
from src.strategies.universe import company_names
from src.utils.cache import cached_query
from src.utils.company_names import short_name

BUY, SELL, WAIT = "buy", "sell", "wait"
DAYS_AHEAD = 28  # the predictions reach 20 sessions
_SIGNALS_TTL = 60
_NAMED = 4


@dataclass(frozen=True)
class Verdict:
    """What the recent predictions of a company add up to."""
    symbol: str
    name: str
    action: str
    score: float
    expected: float  # percent
    predictions: int


@dataclass(frozen=True)
class Outlook:
    verdicts: dict[str, Verdict] = field(default_factory=dict)
    hits: HitRate = HitRate(0, None)
    judged: date | None = None  # when enough predictions have ended
    around: dict[str, Score] = field(default_factory=dict)  # how predictions did around events

    @property
    def failing(self) -> bool:
        return signals_fail(*self.hits)

    @property
    def proven(self) -> bool:
        """Whether enough predictions have ended, and they did better than their yardstick."""
        return not signals_unproven(*self.hits)

    def word(self, action: str) -> str:
        """Name of an action; only the direction until the predictions have proven themselves."""
        words = {BUY: "buy", SELL: "sell"} if self.proven else {BUY: "may rise", SELL: "may fall"}
        return words.get(action, "wait")

    def score_of(self, event: CalendarEvent) -> Score | None:
        """How predictions did around events of this kind."""
        return self.around.get(REPORT if event.kind == "earnings" else event.title)

    def reaches(self, day: date, today: date) -> bool:
        return today <= day <= today + timedelta(days=DAYS_AHEAD)

    def judge(self, event: CalendarEvent, today: date) -> CalendarEvent:
        """The event with the verdicts about its companies, unless it is over or too far away."""
        if not event.companies or not self.reaches(event.day, today):
            return event
        found = [self.verdicts[symbol] for symbol, _ in event.companies if symbol in self.verdicts]
        return replace(event, verdicts=tuple(found)) if found else event

    def strongest(self, action: str, symbols: Collection[str] | None = None, regions: Collection[str] = ()) -> list[Verdict]:
        """Verdicts for one action that fit the filters, strongest first."""
        return sorted((verdict for verdict in self.verdicts.values()
                       if verdict.action == action and (symbols is None or verdict.symbol in symbols)
                       and (not regions or regions_of([(verdict.symbol, verdict.name)]) & set(regions))),
                      key=lambda verdict: (-abs(verdict.score), verdict.symbol))


@cached_query(key_prefix="calendar:signals", ttl=_SIGNALS_TTL)
def _read_signals(db_engine) -> dict:
    with Session(db_engine) as db:
        hits = load_hit_rate(db)
        judged = judged_from(db, hits.count) if hits.count < MIN_SCORED else None
        return {"signals": [[s.entity_id, s.name, s.score, s.expected_return_pct, s.predictions]
                            for s in load_signals(db).values()],
                "hits": list(hits), "judged": judged and judged.isoformat()}


def _action(score: float, predictions: int, held: bool) -> str:
    if score <= REDUCE_SCORE:
        return SELL
    # As in the Portfolio tab, one article is not enough for something new
    return BUY if score >= BUY_SCORE and (held or predictions >= MIN_IDEA_PREDICTIONS) else WAIT


def load_outlook(held: Collection[str] = ()) -> Outlook:
    found = _read_signals(engine)
    return Outlook({symbol: Verdict(symbol, short_name(name), _action(score, count, symbol in held), score, expected, count)
                    for symbol, name, score, expected, count in found["signals"]}, HitRate(*found["hits"]),
                   date.fromisoformat(found["judged"]) if found.get("judged") else None)


def coming_open(now: datetime) -> datetime:
    """The next open in New York."""
    day = now.astimezone(ZoneInfo("America/New_York")).date()
    hours = session_hours(day)
    return hours[0] if hours and now < hours[0] else session_hours(next_session(day).date())[0]


def _names(symbols: list[str], names: dict[str, str]) -> str:
    more = len(symbols) - _NAMED
    return ", ".join(short_name(names.get(symbol, symbol)) for symbol in symbols[:_NAMED]) + (
        f" and {more} more" if more > 0 else "")


def prediction_signals(outlook: Outlook, now: datetime, symbols: Collection[str] | None,
                       regions: Collection[str]) -> list[CalendarEvent]:
    """One event each for what the predictions suggest to buy and to sell at the next open."""
    events, at = [], coming_open(now)
    for action in (BUY, SELL):
        if not (verdicts := outlook.strongest(action, symbols, regions)):
            continue
        number = f"{len(verdicts):,} {'company' if len(verdicts) == 1 else 'companies'}"
        companies = tuple((verdict.symbol, verdict.name) for verdict in verdicts)
        title = f"Predictions: {outlook.word(action)} {number}" if outlook.proven else f"{number} {outlook.word(action)}"
        events.append(CalendarEvent("signal", local_time(at).date(), title, "From the 5 and 20 day predictions, strongest first",
                                    at, companies, regions_of(companies)))
    return events


def strategy_signals(outlook: Outlook, found: dict | None, names: dict[str, str]) -> list[CalendarEvent]:
    """What the rules trade at the open after the last check, and how far the predictions agree."""
    if not found:
        return []
    at = session_hours(date.fromisoformat(found["trade_on"]))[0]
    events = []
    for strategy_id, row in found["rows"].items():
        strategy = load_strategies().get(strategy_id)
        if strategy is None or not (row["buy"] or row["short"]):
            continue
        parts = [f"{word} {_names(row[key], names)}" for key, word in (("buy", "Buy"), ("short", "Sell short")) if row[key]]
        wanted = {**dict.fromkeys(row["buy"], BUY), **dict.fromkeys(row["short"], SELL)}
        judged = {symbol: outlook.verdicts[symbol].action for symbol in wanted if symbol in outlook.verdicts}
        agree = sum(wanted[symbol] == action for symbol, action in judged.items())
        detail = f"{'; '.join(parts)}. Evidence: {EVIDENCE[strategy.evidence].lower()}"
        if judged:
            detail += f". The predictions agree for {agree} of {len(judged)}"
        companies = tuple((symbol, names.get(symbol, symbol)) for symbol in wanted)
        events.append(CalendarEvent(
            "signal", local_time(at).date(), f"{strategy.name}: {counted(len(wanted), 'signal')}", detail, at, companies,
            regions_of(companies), strategy_id=strategy_id))
    return events


def signal_events(outlook: Outlook, now: datetime, symbols: Collection[str] | None,
                  regions: Collection[str]) -> list[CalendarEvent]:
    return prediction_signals(outlook, now, symbols, regions) + strategy_signals(outlook, latest_signals(), company_names())
