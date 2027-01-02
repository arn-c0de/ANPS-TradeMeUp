"""How tense the situation is: alarming news compared with usual days, and what the markets do.

Uses the analyses the pipeline has already made, so it costs no tokens. Knows
nothing about the portfolio; what a crisis means for it is in portfolio_crisis.py.
"""
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import pandas as pd
from sqlalchemy import func, select

from src.models.data_quality import DataQualityScore
from src.models.database import get_scoped_session, utc_now
from src.models.processed_news import ProcessedNews, sentiment_overall_sql
from src.models.raw_news import RawNews
from src.services.market_data import market_data
from src.utils.cache import cached_query

CALM, TENSE, ALERT, EMERGENCY = range(4)
LEVEL_NAMES = ("Calm", "Tense", "Alert", "Emergency")

# ----- News -----
RECENT = timedelta(hours=24)  # compared with the day before, and with the weeks before
BASELINE_DAYS = 28
MIN_RECENT_ARTICLES = 20  # fewer say nothing about the situation
MIN_BASELINE_ARTICLES = 100
# Reports on conflicts arrive every day. What sets an outbreak apart is how bad they are:
# on 2027-01-01 clearly negative ones rose from about 8% to 13% of all articles.
NEGATIVE = -0.3
_NEWS_TTL = 120  # seconds; the dashboard asks every five
SHOWN_ARTICLES = 50  # listed as evidence, newest first
SHOWN_LEFT_OUT = 20

# (articles, sources, least share, times the usual share, share that is always enough).
# The last one keeps a long crisis from becoming the new normal.
_TENSE_NEWS = (3, 2, 0.05, 1.5, 0.12)
_ALARMING_NEWS = (8, 3, 0.10, 2.0, 0.20)
RISING = 1.5  # times the share of the day before

# ----- Markets -----
STOCKS, VOLATILITY = "^GSPC", "^VIX"
SESSIONS = 5
SHOCK_VIX, SHOCK_FALL = 30.0, -4.0  # both; checked by scripts/evaluate_crisis_rule.py
NERVOUS_VIX = 25.0
MAX_QUOTE_AGE_DAYS = 7

# A scandal at one company is a "crisis" for the content analysis, but no danger for all markets
_THREAT = re.compile(
    r"\bwars?\b|warfare|missile|air ?strikes?\b|drone (?:attack|strike)|invasion|\binvad"
    r"|(?:military|new|fresh) strikes|strikes? (?:on|against) (?!hold\b|(?:mon|tues|wednes|thurs|fri|satur|sun)day)[A-Z]|evacuat\w* (?:diplomat|embass)"
    r"|withdraws? (?:diplomat|embass)|global conflict|(?:attacks?|military|geopolitical) tensions?"
    r"|military (?:action|strike|operation|conflict|attack|escalation)|troops|blockade|hostilit|bombard|bombing"
    r"|nuclear (?:threat|weapon|strike|test)|escalat|martial law|\bcoup\b|\bterror(?:ists?|ism)?\b"
    r"|(?:cease-?fire|truce) violat|armed conflict|geopolitical|naval mines|(?:deploy|lay)\w* mines|bank(?:ing)? (?:run|crisis|collapse)|financial crisis|market (?:crash|meltdown)"
    r"|sovereign default|pandemic|lockdown"
    # Without a word like war: who attacks, sea routes, and shocks to banks, markets and health
    r"|\b(?:israel|iran|russia|ukraine|u\.?s\.?|nato|hamas|hezbollah|houthis?|pakistan|north korea)"
    r" (?:bombs|shells|attacks?\b|strikes(?! (?:\w+ ){0,3}(?:deals?|agreements?|accords?|pacts?|balance|tone)\b))"
    r"|explosions? heard|live-?fire|\bshelling\b|\bwarships?\b|fighting (?:resum|erupt|intensif|spread)"
    r"|(?:clos|block|shut)\w* (?:off )?(?:the )?(?:strait|suez|red sea)"
    r"|\b(?:tankers?|ships?|vessels?) (?:\w+ )?(?:attacked|seized)"
    r"|\bdrones? (?:strikes?|hits?|attacks?|kills?)\b|(?:ground|military|major) offensive|exchange\w* (?:of )?fire"
    r"|sh(?:oo|o)ts? down .{0,20}(?:drone|jet|plane|missile|aircraft)|(?:suez|hormuz)(?: canal)? (?:is )?(?:block|clos|shut)"
    r"|\bbanks? (?:collaps|failures?\b)|\b(?:markets?|stocks|wall street) (?:crash|plung|plummet)"
    r"|virus outbreak|(?:global|international) (?:health )?emergency|defaults? on (?:\w+ ){0,2}(?:sovereign|foreign) debt"
    r"|sovereign debt crisis"
    # On a weekday as well, unlike a strike of workers
    r"|\b(?:russian|ukrainian|israeli|iranian|american|pakistani|saudi|turkish) strikes? (?:on|against|in|near|hit|kill)", re.IGNORECASE)
# Taken out before looking for dangers
_HARMLESS = re.compile(
    r"\b(?:price|bidding|streaming|talent|console|format|turf|culture|browser|star) wars?\b|\bwar chests?\b"
    r"|\bwar (?:on|against) (?:waste|drugs|cash|talent|inflation|plastic|obesity|cancer)\b|\bwar of words\b"
    r"|\bworld war (?:ii?|1|2|one|two)\b|\b(?:pre|post)-?(?:war|pandemic)\b|\b(?:boardroom|palace) coup\b"
    r"|\bcoup (?:with|for)\b|\b(?:since|before|after) the pandemic\b"
    r"|\bescalat\w* (?:\w+ )?(?:costs?|prices?|rents?|fees|bills)\b|\b(?:costs?|prices|rents|feud) escalat\w*"
    r"|\b(?:unions?|workers|staff|pilots|drivers|nurses|doctors|teachers)\b.{0,30}?"
    r"\b(?:announce|plan|call|begin|stage|extend|launch|threaten|start)\w* (?:\w+ )?strikes?\b"
    r"|\b(?:unions?|workers|staff|pilots|drivers|nurses|doctors|teachers)"
    r" (?:(?:go|goes|going|went|are|will|to|on) ){0,3}strikes?\b"
    r"|\bstrikes? (?:over|for) (?:\w+ )?(?:pay|wages|conditions)\b", re.IGNORECASE)
_THREAT_WORDS = re.compile(rf"(?:{_THREAT.pattern})\w*", re.IGNORECASE)  # to the end of the word
_CALMING = re.compile(
    r"de-?escalat|cease-?fire|truce|peace (?:deal|agreement|talks|treaty)|(?:war|conflict) (?:ends|is over)"
    r"|(?:agree\w*|deal|pact|accord) to end (?:\w+ ){0,2}(?:war|conflict|fighting)|(?:tensions|fears) (?:\w+ )?(?:ease|eas(?:ed|ing)|fade)",
    re.IGNORECASE)
_CALM_FAILS = re.compile(
    r"(?:cease-?fire|truce|peace|talks)\b.{0,40}\b(?:collaps|fail|broke|violat|reject|stall"
    # The ceasefire ends, but not: the ceasefire ends the war
    r"|end(?:s|ed)\b(?! (?:(?!(?:as|and|with|after|while|but|amid|amidst|when|before|during|over|in|on|at|ago|hopes?)\b)[\w'-]+ ){0,3}(?:wars?|conflict|fighting|hostilities)\b))"
    r"|(?:despite|ignor\w*)\b.{0,30}(?:cease-?fire|truce|peace|talks)|(?:reject|violat|break)\w*.{0,30}(?:cease-?fire|truce|peace)", re.IGNORECASE)


@dataclass(frozen=True)
class News:
    """Alarming articles of the last 24 hours. Shares are of all analyzed articles."""
    articles: int
    alarming: int
    sources: int
    share: float
    usual_share: float | None  # None: too little history
    rising: bool
    previous_share: float | None = None  # of the day before; None: too few articles
    evidence: tuple[dict, ...] = ()  # title, url, source, published_at (ISO), sentiment, words, ending
    left_out: tuple[dict, ...] = ()  # the same for negative articles that do not count
    left_out_count: int = 0

    @property
    def level(self) -> int | None:
        """0 to 2, or None with too few articles."""
        if self.articles < MIN_RECENT_ARTICLES:
            return None
        if self._reaches(_ALARMING_NEWS):
            return 2
        if not self._reaches(_TENSE_NEWS):
            return 0
        # Many reports, and clearly worse than the day before: something has just happened
        return 2 if self.rising and self.alarming >= _ALARMING_NEWS[0] and self.sources >= _ALARMING_NEWS[1] else 1

    def _reaches(self, step: tuple) -> bool:
        count, sources, share = self._needed(step)
        return self.alarming >= count and self.sources >= sources and self.share >= share

    def _needed(self, step: tuple) -> tuple[int, int, float]:
        count, sources, least, times, enough = step
        return count, sources, min(max(least, times * (self.usual_share or 0.0)), enough)

    @property
    def thresholds(self) -> tuple[tuple[int, int, float], tuple[int, int, float]]:
        """Articles, sources and share it takes for the levels 1 and 2."""
        return self._needed(_TENSE_NEWS), self._needed(_ALARMING_NEWS)


@dataclass(frozen=True)
class Markets:
    """Expected swings (VIX) and the change of US stocks over five sessions in percent."""
    vix: float
    change: float
    vix_day: date | None = None
    closes: tuple[tuple[date, float], ...] = ()  # first and last close behind ``change``

    @property
    def level(self) -> int:
        if self.vix >= SHOCK_VIX and self.change <= SHOCK_FALL:
            return 2
        return int(self.vix >= NERVOUS_VIX or self.change <= SHOCK_FALL)


@dataclass(frozen=True)
class Situation:
    news: News
    markets: Markets | None  # None without current prices

    @property
    def level(self) -> int:
        """Emergency takes both: news alone are often wrong about what markets will do."""
        news, markets = self.news.level, self.markets.level if self.markets else 0
        if markets == 2:
            return ALERT if news == 0 else EMERGENCY  # without any news, the prices decide
        if news == 2 or (news and markets):
            return ALERT
        return TENSE if news or markets else CALM

    @property
    def name(self) -> str:
        return LEVEL_NAMES[self.level]


def judge(*texts: str | None) -> tuple[list[str], bool]:
    """The words that name a danger for all markets, and whether the article reports its end."""
    text = _HARMLESS.sub(" ", " ".join(part for part in texts if part))
    words = list(dict.fromkeys(match.group().strip().lower() for match in _THREAT_WORDS.finditer(text)))
    return words, bool(_CALMING.search(text) and not _CALM_FAILS.search(text))


def is_alarming(*texts: str | None) -> bool:
    """Whether an article is about a danger for all markets, and not about its end."""
    words, ending = judge(*texts)
    return bool(words) and not ending


def count_news(rows: Iterable, totals: dict[str, int], now: datetime) -> dict:
    """Figures of :class:`News` from clearly negative crisis and macro articles, newest first.

    ``totals`` counts all analyzed articles by "recent", "yesterday" and "before",
    which includes yesterday.
    """
    alarming, left_out = [], []
    for row in rows:
        words, ending = judge(row.title, row.event_subtype, row.summary_short)
        if words and not ending:
            alarming.append((row, words, ending))
        elif row.published_at > now - RECENT:
            left_out.append((row, words, ending))
    recent = [item for item in alarming if item[0].published_at > now - RECENT]
    yesterday = sum(now - 2 * RECENT < row.published_at <= now - RECENT for row, *_ in alarming)

    def share(count: int, of: str) -> float:
        return count / totals[of] if totals[of] else 0.0

    def describe(row, words: list[str], ending: bool) -> dict:
        return {"title": row.title, "url": row.url, "source": row.source, "sentiment": row.sentiment,
                "published_at": row.published_at.isoformat(), "words": words, "ending": ending}

    # After a day without news, there is nothing to compare with
    previous = share(yesterday, "yesterday") if totals["yesterday"] >= MIN_RECENT_ARTICLES else None
    return {
        "articles": totals["recent"], "alarming": len(recent), "sources": len({row.source for row, *_ in recent}),
        "share": share(len(recent), "recent"),
        "usual_share": share(len(alarming) - len(recent), "before")
        if totals["before"] >= MIN_BASELINE_ARTICLES else None,
        "rising": previous is not None and share(len(recent), "recent") > RISING * previous,
        "previous_share": previous,
        "evidence": [describe(*item) for item in recent[:SHOWN_ARTICLES]],
        "left_out": [describe(*item) for item in left_out[:SHOWN_LEFT_OUT]], "left_out_count": len(left_out),
    }


@cached_query(key_prefix="crisis:judged", ttl=_NEWS_TTL)
def _load_news() -> dict:
    now = utc_now()
    published = RawNews.published_at
    reprint = select(DataQualityScore.news_id).where(
        DataQualityScore.news_id == RawNews.news_id, DataQualityScore.duplicate_of.is_not(None)).exists()
    usable = (published > now - RECENT - timedelta(days=BASELINE_DAYS), published <= now, ~reprint)
    with get_scoped_session() as db:
        totals = db.execute(
            select(func.count().filter(published > now - RECENT).label("recent"),
                   func.count().filter(published > now - 2 * RECENT, published <= now - RECENT).label("yesterday"),
                   func.count().filter(published <= now - RECENT).label("before"))
            .select_from(ProcessedNews).join(RawNews, RawNews.news_id == ProcessedNews.news_id).where(*usable)
        ).mappings().one()
        rows = db.execute(
            select(RawNews.title, RawNews.url, RawNews.source, published,
                   ProcessedNews.event_subtype, ProcessedNews.summary_short,
                   sentiment_overall_sql().label("sentiment"))
            .join(ProcessedNews, ProcessedNews.news_id == RawNews.news_id)
            .where(*usable, ProcessedNews.event_type.in_(("crisis", "macro")), sentiment_overall_sql() <= NEGATIVE)
            .order_by(published.desc())
        ).all()
    return count_news(rows, dict(totals), now)


def index_closes(symbol: str, period: str) -> pd.Series | None:
    """Closing prices by calendar day, the last one is today's price while the exchange is open."""
    bars = market_data.get_historical_data(symbol, period=period, interval="1d")
    if bars is None or "Close" not in bars:
        return None
    closes = bars["Close"].dropna()
    closes.index = pd.DatetimeIndex(closes.index).tz_localize(None).normalize()
    return None if closes.empty else closes


def measure_markets(stocks: pd.Series | None, vix: pd.Series | None, today: date) -> Markets | None:
    """The state of the markets from daily closes, or None if they are missing or old."""
    if stocks is None or vix is None or len(stocks) <= SESSIONS or vix.empty:
        return None
    if min(stocks.index[-1], vix.index[-1]) < pd.Timestamp(today) - pd.Timedelta(days=MAX_QUOTE_AGE_DAYS):
        return None
    first, last = -1 - SESSIONS, -1
    return Markets(
        float(vix.iloc[last]), float(stocks.iloc[last] / stocks.iloc[first] - 1) * 100, vix.index[last].date(),
        tuple((stocks.index[i].date(), float(stocks.iloc[i])) for i in (first, last)))


def load_situation() -> Situation:
    """The situation now."""
    news = _load_news()
    return Situation(
        News(**{**news, "evidence": tuple(news["evidence"]), "left_out": tuple(news["left_out"])}),
        measure_markets(index_closes(STOCKS, "3mo"), index_closes(VOLATILITY, "3mo"), utc_now().date()))
