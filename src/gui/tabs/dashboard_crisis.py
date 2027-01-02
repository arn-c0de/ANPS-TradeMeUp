"""Warning at the top of the dashboard while the news or the markets are alarming.

Also describes the situation for the Portfolio tab. Knows nothing about the portfolio.
"""
from datetime import datetime

import dash_bootstrap_components as dbc
from dash import Output, html

from src.gui.tabs.market_entry import entry_view
from src.gui.utils.callbacks import safe_callback
from src.gui.utils.icons import icon_text
from src.gui.utils.ticks import calm_tick, live_callback
from src.gui.utils.time_format import local_time
from src.models.database import utc_now
from src.services.market_crisis import (
    ALERT,
    BASELINE_DAYS,
    EMERGENCY,
    MIN_RECENT_ARTICLES,
    NEGATIVE,
    NERVOUS_VIX,
    RISING,
    SESSIONS,
    SHOCK_FALL,
    SHOCK_VIX,
    Situation,
    load_situation,
)
from src.services.market_data import serve_stale
from src.services.market_entry import Entry, load_entry
from src.utils.urls import public_web_link

LEVEL_COLORS = ("success", "info", "warning", "danger")

_MEANINGS = (
    "Neither the news nor the markets are unusual.",
    "The news or the markets are more nervous than usual.",
    "The news are alarming or the markets are falling, but not both to the full extent.",
    "Alarming news and a market shock at the same time.",
)


_NEWS_STATES = {None: "too few to judge", 0: "as usual", 1: "worse than usual", 2: "alarming"}
_MARKET_STATES = {None: "no current prices", 0: "calm", 1: "nervous", 2: "in shock"}
_SHOCK = f"VIX at least {SHOCK_VIX:g} and S&P 500 {SHOCK_FALL:g}% or worse in {SESSIONS} sessions"


def _news_text(situation: Situation) -> str:
    news = situation.news
    if news.level is None:
        return f"News: only {news.articles} analyzed articles in 24 hours, too few to judge. Is the pipeline running?"
    usual = "" if news.usual_share is None else f", usually {news.usual_share:.0%}"
    trend = " They are getting worse: clearly more than the day before." if news.rising else ""
    return (f"News: {news.alarming} of {news.articles} articles in 24 hours report badly on wars or crises "
            f"({news.share:.0%}{usual}).{trend}")


def _markets_text(situation: Situation) -> str:
    markets = situation.markets
    if markets is None:
        return "Markets: no current prices, so only the news count."
    return (f"Markets: S&P 500 {markets.change:+.1f}% in {SESSIONS} sessions, "
            f"expected swings (VIX) at {markets.vix:.0f}.")


def _level_reason(situation: Situation) -> str:
    """How the two parts add up, and what is missing for an emergency."""
    news, markets = situation.news.level, situation.markets.level if situation.markets else None
    text = (f"News: {_NEWS_STATES[news]}. Markets: {_MARKET_STATES[markets]}. "
            f"Together that is the level {situation.name}.")
    if situation.level == EMERGENCY:
        return text + (" Without enough news, the market shock alone decides." if news is None else "")
    missing = [part for part, needed in (
        ("news that are worse than usual", news == 0), (f"a market shock ({_SHOCK})", markets != 2)) if needed]
    return f"{text} For an emergency it would also take {' and '.join(missing)}."


def _level_details(situation: Situation) -> list:
    """Each measured figure next to the limits it is compared with."""
    news, markets = situation.news, situation.markets

    def limit(text: str, reached: bool) -> html.Td:
        return html.Td(html.Strong(f"{text} (reached)") if reached else text)

    def row(label: str, now: str, *limits: html.Td) -> html.Tr:
        return html.Tr([html.Td(label), html.Td(now), *limits])

    first, second = news.thresholds
    rows = [
        row("Alarming articles in 24 hours", str(news.alarming),
            *(limit(f"from {step[0]}", news.alarming >= step[0]) for step in (first, second))),
        row("Different sources", str(news.sources),
            *(limit(f"from {step[1]}", news.sources >= step[1]) for step in (first, second))),
        row("Share of all articles", f"{news.share:.1%}",
            *(limit(f"from {step[2]:.1%}", news.share >= step[2]) for step in (first, second))),
        row("Share on the day before",
            "too few articles" if news.previous_share is None else f"{news.previous_share:.1%}", html.Td(),
            limit(f"now over {RISING:g} times as much", news.rising)),
    ]
    if markets:
        rows += [
            row("Expected swings (VIX)", f"{markets.vix:.1f}",
                limit(f"from {NERVOUS_VIX:g}", markets.vix >= NERVOUS_VIX),
                limit(f"from {SHOCK_VIX:g}", markets.vix >= SHOCK_VIX)),
            row(f"S&P 500 in {SESSIONS} sessions", f"{markets.change:+.1f}%",
                *[limit(f"{SHOCK_FALL:g}% or worse", markets.change <= SHOCK_FALL)] * 2),
        ]
    usual = (f"The usual share is {news.usual_share:.1%}, measured over the {BASELINE_DAYS} days before; the limits "
             "for the share follow from it." if news.usual_share is not None else
             f"There are too few articles from the {BASELINE_DAYS} days before to know the usual share, so fixed "
             "limits apply.")
    notes = [
        f"News need all of the first three limits, and at least {MIN_RECENT_ARTICLES} analyzed articles. If they "
        "reach the lower limits and became clearly worse than the day before, the higher share is not needed.",
        usual,
        "Markets are nervous if one limit is reached, and in shock if both are.",
    ]
    if markets and markets.closes:
        (start, before), (end, now) = markets.closes
        notes.append(f"S&P 500: {before:,.0f} on {start}, {now:,.0f} on {end}. VIX from {markets.vix_day}. "
                     "Source: Yahoo Finance.")
    return [
        html.P(_level_reason(situation), className="mt-2 mb-2"),
        html.Div(dbc.Table([
            html.Thead(html.Tr([html.Th(text) for text in (
                "Figure", "Now", "Worse than usual / nervous", "Alarming / shock")])),
            html.Tbody(rows),
        ], size="sm", className="limits-table mb-2"), className="table-responsive"),
        html.Ul([html.Li(note) for note in notes], className="mb-2"),
    ]


def _article_items(articles, reason) -> html.Ul:
    """Articles with source, time, sentiment and ``reason(article)``."""
    items = []
    for item in articles:
        url = public_web_link(item["url"])
        title = html.A(item["title"], href=url, target="_blank", rel="noopener noreferrer") if url else item["title"]
        published = local_time(datetime.fromisoformat(item["published_at"]))
        items.append(html.Li([title, html.Div(
            f"{item['source']}, {published:%Y-%m-%d %H:%M}. Sentiment {item['sentiment']:+.2f}. {reason(item)}",
            className="text-muted")]))
    return html.Ul(items, className="mb-0")


def _article_list(title: str, note: str, articles, count: int, reason) -> html.Details | None:
    if not articles:
        return None
    shown = f"the latest {len(articles)} of {count}" if len(articles) < count else str(count)
    return html.Details([html.Summary(f"{title} ({shown})"), html.P(note, className="mt-2 mb-2"),
                         _article_items(articles, reason)], className="small")


def _evidence(situation: Situation) -> list:
    """The articles that were counted and those that were not, each with the reason."""
    news = situation.news
    return [
        _article_list(
            "Articles behind it",
            f"Counted are articles analyzed as crisis or economic news with a sentiment of {NEGATIVE:g} or below "
            "that name a danger for all markets. Reprints are left out.",
            news.evidence, news.alarming, lambda item: f"Counted because of: {', '.join(item['words'])}"),
        _article_list(
            "Negative, but not counted",
            "These are just as negative, but say nothing about a danger for all markets. If one of them should "
            "count, the word list in src/services/market_crisis.py lacks a word.",
            news.left_out, news.left_out_count, lambda item: (
                f"Not counted: reports that the danger is ending ({', '.join(item['words'])})"
                if item["words"] else "Not counted: names no danger for all markets")),
    ]


def situation_view(situation: Situation) -> list:
    """Level, reasons, and everything needed to check them: figures, limits and articles."""
    return [
        html.Div([dbc.Badge(situation.name, color=LEVEL_COLORS[situation.level], className="me-2"),
                  _MEANINGS[situation.level]]),
        html.Ul([html.Li(_news_text(situation)), html.Li(_markets_text(situation))], className="small mb-1 mt-2"),
        html.Details([html.Summary("Why this level"), *_level_details(situation)], className="small"),
        *_evidence(situation),
    ]


def _key_figures(situation: Situation, entry: Entry | None) -> list[str]:
    """The figures behind the level in a few words each."""
    news, markets = situation.news, situation.markets
    usual = "" if news.usual_share is None else f" (usually {news.usual_share:.0%})"
    figures = ["Too few news to judge" if news.level is None else f"Alarming news {news.share:.0%}{usual}"]
    figures += [f"S&P 500 {markets.change:+.1f}%", f"VIX {markets.vix:.0f}"] if markets else ["No current prices"]
    if entry and entry.cheap:
        reached = sum(step.reached is not None for step in entry.steps)
        figures.append(f"{reached} of {len(entry.steps)} buying steps reached")
    return figures


def banner(situation: Situation, entry: Entry | None = None) -> dbc.Alert | None:
    """One line with the level and its figures; a click on it opens the explanation."""
    if situation.level < ALERT:
        return None
    return dbc.Alert(html.Details([
        html.Summary([
            html.Strong(icon_text("triangle-alert", f"Crisis warning: {situation.name}")),
            *[html.Span(text) for text in _key_figures(situation, entry)],
            html.A("Your portfolio", href="#portfolio", className="alert-link",
                   title="What it means for your portfolio"),
        ]),
        html.Div([
            *situation_view(situation),
            *([html.H6("Buying at low prices", className="mt-3 mb-1"), *entry_view(entry)] if entry else []),
        ], className="mt-2"),
    ]), color=LEVEL_COLORS[situation.level], className="crisis-banner mb-3")


def register_callbacks(app) -> None:
    @live_callback(app, Output("dashboard-crisis", "children"), calm_tick())
    @safe_callback(default_return=None)
    @serve_stale()
    def update_crisis_banner(_tick):
        situation = load_situation()
        return banner(situation, load_entry(utc_now().date()) if situation.level >= ALERT else None)
