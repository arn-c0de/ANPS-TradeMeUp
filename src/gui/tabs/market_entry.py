"""Steps for buying while prices are low: shown in the crisis warning and the Portfolio tab.

Knows nothing about the portfolio.
"""
import dash_bootstrap_components as dbc
import pandas as pd
import plotly.graph_objects as go
from dash import dcc, html

from src.gui.utils.plot_theme import ACCENT, OVERVIEW_CONFIG, UP, apply_dark_theme
from src.services.market_crisis import STOCKS
from src.services.market_entry import (
    COMPARED_YEARS,
    FALLEN_AVERAGE,
    FALLEN_BETTER_YEARS,
    MARKETS,
    NEAR_HIGH_AVERAGE,
    STEPS,
    Entry,
    Market,
)

_CHART_LEAD = pd.Timedelta(days=90)  # shown before the high
_STEP_COLOR, _HIGH_COLOR = "#e5b04a", "#8ea1ac"


def _state_text(entry: Entry, market: Market) -> str:
    text = f"{market.name}: {entry.fall:.1f}% below the high of {entry.high:,.0f} from {entry.high_day}. "
    if entry.started is None:
        return text + f"Prices are not low. The first step is at {entry.steps[0].level:,.0f} ({STEPS[0]}% below)."
    if not entry.cheap:
        return text + "It has recovered above the first step, so there is nothing to buy at a low price now."
    count = sum(step.reached is not None for step in entry.steps)
    text += f"{count} of {len(STEPS)} steps are reached, which stands for {entry.share:.0%} of the money. "
    if step := entry.next_step:
        further = (1 - step.level / entry.price) * 100
        return text + f"The next step is at {step.level:,.0f}, a further fall of {further:.1f}%."
    return text + "There is no further step."


def _step_rows(entry: Entry, market: Market) -> list[html.Tr]:
    return [html.Tr([
        html.Td(f"{step.percent}% below the high"), html.Td(f"{step.level:,.0f}"),
        html.Td(f"1/{len(STEPS)}"),
        html.Td(html.Strong(f"Reached on {step.reached}") if step.reached else "Not reached"),
        html.Td(f"{count} of {market.reached[0]}"),
    ]) for step, count in zip(entry.steps, market.reached, strict=True)]


def _past_text(market: Market) -> str:
    text = (f"A year after the first step, the steps had brought {market.steps_average:+.1f}% on average and buying "
            f"everything at once {market.all_average:+.1f}%. In the worst tenth of the cases the results were below "
            f"{market.steps_bad:+.1f}% and {market.all_bad:+.1f}%. ")
    return text + ("So the steps lost less in a long fall, and cost gains when prices recovered soon."
                   if market.steps_average < market.all_average else
                   "So the steps lost less in a long fall, and here they cost no gains.")


def entry_view(entry: Entry | None, symbol: str = STOCKS) -> list:
    """Where prices stand, the steps, and what they brought in the past."""
    market = MARKETS[symbol]
    if entry is None:
        return [html.P(f"There are no current prices of the {market.name}.", className="text-muted small mb-0")]
    return [
        html.P(_state_text(entry, market), className="mb-2"),
        html.Details([
            html.Summary("The steps, and what they brought in the past"),
            html.Div(dbc.Table([
                html.Thead(html.Tr([html.Th(text) for text in (
                    "Step", market.name, "Part of the money", "Now", f"Falls since {market.since} that got there")])),
                html.Tbody(_step_rows(entry, market)),
            ], size="sm", className="limits-table mb-2 mt-2"), className="table-responsive"),
            html.Ul([
                html.Li(_past_text(market)),
                html.Li("These figures assume a purchase on the day a step is reached. They leave out dividends, "
                        "interest, fees and exchange rates, and the past says little about the next crisis."),
                html.Li("The steps are meant for a broad fund. Single stocks that had fallen far did not do better "
                        "than others in our tests."),
            ], className="mb-0"),
        ], className="small"),
    ]


def entry_figure(entry: Entry, closes: pd.Series, symbol: str) -> go.Figure:
    """Closes since shortly before the high, with the high and the steps as lines."""
    last = closes.index[-1]
    shown = closes[min(pd.Timestamp(entry.high_day) - _CHART_LEAD, last - pd.Timedelta(days=365)):]
    fig = go.Figure(go.Scatter(x=shown.index, y=shown, name=MARKETS[symbol].name, line={"color": ACCENT, "width": 2},
                               hovertemplate="%{y:,.0f}"))
    fig.add_hline(y=entry.high, line={"color": _HIGH_COLOR, "width": 1, "dash": "dot"},
                  annotation={"text": "High", "font": {"color": _HIGH_COLOR}}, annotation_position="right")
    for step in entry.steps:
        color = UP if step.reached else _STEP_COLOR
        text = f"-{step.percent}%: {step.level:,.0f}" + (" (reached)" if step.reached else "")
        fig.add_hline(y=step.level, line={"color": color, "width": 1, "dash": "dash"},
                      annotation={"text": text, "font": {"color": color}}, annotation_position="right")
    low = min(float(shown.min()), entry.steps[-1].level)
    return apply_dark_theme(
        fig, hovermode="x unified", showlegend=False, margin={"l": 60, "r": 150, "t": 16, "b": 40},
        yaxis={"tickformat": ",.0f", "range": [low * 0.97, entry.high * 1.05]})


def entry_chart(entry: Entry, closes: pd.Series, symbol: str) -> dcc.Graph:
    return dcc.Graph(figure=entry_figure(entry, closes, symbol), config=OVERVIEW_CONFIG, style={"height": "320px"})


def _market_state(entry: Entry) -> str:
    if entry.started is None:
        return "Near its high"
    if not entry.cheap:
        return "Recovered"
    return f"{sum(step.reached is not None for step in entry.steps)} of {len(STEPS)} steps reached"


def markets_table(entries: dict[str, Entry | None]) -> html.Div:
    """Every market, the most fallen first, with the warning that this is no ranking."""
    known = sorted(((symbol, entry) for symbol, entry in entries.items() if entry), key=lambda item: -item[1].fall)
    if not known:
        return html.Div()
    return html.Div([
        html.H6("Other markets", className="mt-3"),
        html.P(f"The most fallen market is not the best one to buy. In each month since 1988, the two markets furthest "
               f"below their high gained {FALLEN_AVERAGE:.1f}% on average in the following year, and the two closest to it "
               f"{NEAR_HIGH_AVERAGE:.1f}%. The fallen ones did better in {FALLEN_BETTER_YEARS} of {COMPARED_YEARS} years.",
               className="small text-muted mb-2"),
        html.Div(dbc.Table([
            html.Thead(html.Tr([html.Th(text) for text in (
                "Market", "Below its high", "High from", "State", "Steps, average year", "Steps, worst tenth below")])),
            html.Tbody([html.Tr([
                html.Td(MARKETS[symbol].name), html.Td(f"{entry.fall:.1f}%"), html.Td(str(entry.high_day)),
                html.Td(_market_state(entry)), html.Td(f"{MARKETS[symbol].steps_average:+.1f}%"),
                html.Td(f"{MARKETS[symbol].steps_bad:+.1f}%"),
            ]) for symbol, entry in known]),
        ], size="sm", className="limits-table mb-0"), className="table-responsive small"),
    ])
