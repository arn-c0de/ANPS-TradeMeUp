"""One chart panel: data, header strip and graph."""
import logging
import time
from datetime import UTC, datetime, timedelta

import dash_bootstrap_components as dbc
import pandas as pd
from dash import dcc, html

from src.gui.tabs.charts.chart_data_manager import get_chart_data_manager
from src.gui.tabs.charts.chart_options import (
    INTRADAY_TIMEFRAMES,
    TIMEFRAME_LABELS,
    WEEKLY_TIMEFRAMES,
    chart_timeframe,
    chart_type,
    shown_toggles,
)
from src.gui.tabs.charts.earnings import earnings_marks
from src.gui.tabs.charts.overlay_utils import OVERLAY_GROUPS, flatten_overlay_items
from src.gui.tabs.charts.predictions import load_predictions, prediction_markers
from src.gui.tabs.charts.price_figure import (
    MAX_COMPARED,
    build_compare_figure,
    build_price_figure,
    last_bar_span,
    weekly_bars,
)
from src.gui.tabs.charts.quotes import load_quotes
from src.gui.utils.company_logos import company_logo
from src.gui.utils.icons import direction_icon, icon, icon_text
from src.gui.utils.price_format import format_change, format_price
from src.gui.utils.time_format import local_time
from src.services.market_data import market_data, period_covering
from src.services.market_hours import EXCHANGES, last_close

logger = logging.getLogger(__name__)

# Calendar days that contain the 200 trading days of the longest average
WARM_UP_DAYS = 300
# The same for 200 weeks
WARM_UP_DAYS_WEEKLY = 1400
# Age up to which the header names the latest prediction
FORECAST_DAYS = 30


# Last downloaded bars per chart, shown while a download fails: key -> (time, bars)
_last_bars: dict[tuple[str, str], tuple[datetime, pd.DataFrame]] = {}
MAX_LAST_BARS = 50


def fetch_period(symbol: str, timeframe: str) -> pd.DataFrame | None:
    """Bars of exactly the selected timeframe, or the last known ones if none arrive.

    ``attrs["outdated_since"]`` is set on bars that are only the last known ones.
    """
    key = symbol, timeframe
    bars = _download_period(symbol, timeframe)
    if bars is not None:
        _last_bars.pop(key, None)  # re-inserted below, so the first entry is the oldest
        _last_bars[key] = datetime.now(), bars
        while len(_last_bars) > MAX_LAST_BARS:
            _last_bars.pop(next(iter(_last_bars)), None)
        return bars.copy()
    if key not in _last_bars:
        return None
    downloaded, bars = _last_bars[key]
    bars = bars.copy()
    bars.attrs["outdated_since"] = f"{downloaded:%H:%M}"
    return bars


def _download_period(symbol: str, timeframe: str) -> pd.DataFrame | None:
    if timeframe == "1d_1m":
        df = market_data.get_intraday_data(symbol, days=1)
    elif timeframe == "5d_5m":
        df = market_data.get_historical_data(symbol, period="5d", interval="5m")
    else:
        df = market_data.get_historical_data(symbol, period=timeframe)
    if df is None:
        return None
    df = df.dropna(subset=["Open", "High", "Low", "Close"])
    return None if df.empty else df


def is_extended(loaded: dict | None, symbol: str, timeframe: str) -> bool:
    """Whether older bars were loaded for this chart by scrolling back."""
    return bool(loaded) and (loaded.get("symbol"), loaded.get("timeframe")) == (symbol, timeframe)


def load_bars(symbol: str, timeframe: str, extended: bool) -> tuple[pd.DataFrame, int, str | None] | None:
    """All bars to draw, how many belong to the selected timeframe, and since when they are outdated."""
    period = fetch_period(symbol, timeframe)
    if period is None:
        return None
    outdated = period.attrs.pop("outdated_since", None)
    if not extended:
        return period, len(period), outdated
    manager = get_chart_data_manager()
    older = manager.get_cached_data(symbol, timeframe)
    if older is not None:
        older = manager.close_gap(symbol, timeframe, older, period)
        if older is None:  # the older bars stay stored for the next attempt
            return period, len(period), outdated
    # Newer values win, so the last bar keeps moving after scrolling back
    bars = manager.merge(older, period)
    manager.update_cached_data(symbol, timeframe, bars)
    return bars, len(period), outdated


def _with_warm_up(symbol: str, timeframe: str, df: pd.DataFrame) -> pd.DataFrame:
    """Earlier daily bars in front of ``df``, so averages start at the first drawn bar."""
    if timeframe in INTRADAY_TIMEFRAMES:
        return df
    warm_up = WARM_UP_DAYS_WEEKLY if timeframe in WEEKLY_TIMEFRAMES else WARM_UP_DAYS
    now = pd.Timestamp.now(tz=df.index.tz)
    earlier = market_data.get_historical_data(symbol, period=period_covering((now - df.index[0]).days + warm_up))
    if earlier is None or earlier.empty or (earlier.index.tz is None) != (df.index.tz is None):
        return df
    return pd.concat([earlier[earlier.index < df.index[0]], df])


def change_base(symbol: str, timeframe: str, period: pd.DataFrame) -> tuple[float, str]:
    """Price that the change in the header refers to, and its description."""
    if timeframe == "1d_1m":
        # The first minute would hide the gap since the day before
        previous = (market_data.get_live_price(symbol) or {}).get("previous_close")
        if previous:
            return float(previous), "Change since the previous close"
    return float(period["Close"].iloc[0]), f"Change over {TIMEFRAME_LABELS[timeframe]}"


def is_running(index: pd.DatetimeIndex, timeframe: str, now: datetime) -> bool:
    """Whether the last bar still grows."""
    if timeframe in INTRADAY_TIMEFRAMES:
        span = last_bar_span(index, timeframe)
        return span is None or now.timestamp() < span[1]
    day = index[-1].date()
    if day < (now if index.tz is None else now.astimezone(index.tz)).date():
        return False
    exchange = next((exchange for exchange in EXCHANGES if exchange.timezone == str(index.tz)), None)
    closed = last_close(exchange, now) if exchange else None
    return closed is None or closed.date() < day


def volume_fact(period: pd.DataFrame, running: bool = True) -> html.Span | None:
    """Volume of the last finished bar against the average of the timeframe; indices have none."""
    if "Volume" not in period or len(period) < 3:
        return None
    finished = period["Volume"].iloc[:-1] if running else period["Volume"]
    average = float(finished.mean())
    if not average > 0:
        return None
    return html.Span(["Volume ", html.B(f"{float(finished.iloc[-1]) / average:.1f}x")], className="chart-fact chart-fact-extra",
                     title="Last finished bar, compared with the average of the timeframe")


def forecast_fact(symbol: str) -> html.Span | None:
    """The latest prediction of the agents for the symbol."""
    rows = load_predictions(symbol, datetime.now(UTC) - timedelta(days=FORECAST_DAYS))
    if not rows:
        return None
    row = rows[0]
    sure = "" if row["confidence"] is None else f", {row['confidence']:.0%} sure"
    return html.Span(["Forecast ", direction_icon(row["direction"]), html.B(f" {row['horizon']}{sure}")],
                     className="chart-fact chart-fact-extra",
                     title=f"Latest prediction: {row['direction']}, made {local_time(row['time']):%d %b %H:%M}")


def _level_chips(tab_id: str, overlays: dict, last: float | None, prefix: str) -> list:
    """One button per visible line with its distance from the price; a click brings it into view."""
    lines = [
        (price, group, item) for group, item, price in flatten_overlay_items(overlays)
        if item.get("visible", True) and item.get("id")
    ]
    return [
        html.Button(
            [html.Span(className="level-dot", style={"backgroundColor": item.get("color") or OVERLAY_GROUPS[group]}),
             html.Span(f"{item.get('name') or group.rstrip('s').title()} {format_price(price, prefix)}"),
             html.Small(f"{price / last - 1:+.1%}" if last else "", title="Distance from the current price",
                        **{"data-price": price})],
            id={"type": "overlay-list-item", "index": tab_id, "overlay_id": str(item["id"])},
            className="level-chip", title="Bring this line into view", n_clicks=0,
        )
        for price, group, item in sorted(lines, key=lambda line: line[0], reverse=True)
    ]


def _header(tab: dict, period: pd.DataFrame | None, base: tuple[float, str] | None, overlays: dict,
            shown: set[str], outdated: str | None = None, prefix: str = "") -> html.Div:
    """Symbol, price and the change over the selected timeframe, above the plot."""
    tab_id, label = tab["id"], TIMEFRAME_LABELS[chart_timeframe(tab)]
    facts = [company_logo(tab["symbol"]), html.Span(tab["symbol"], className="chart-symbol"), html.Span(label, className="chart-period")]
    last = None
    if period is not None and base is not None:
        last, (first, description) = float(period["Close"].iloc[-1]), base
        change = last - first
        high, low = float(period["High"].max()), float(period["Low"].min())
        color = "text-success" if change >= 0 else "text-danger"
        percent = f" ({change / first:+.2%})" if first else ""
        facts += [
            html.Span(format_price(last, prefix), className="chart-price"),
            # price_charts.js keeps price and change current between two updates
            html.Span(f"{format_change(change, last)}{percent}", className=f"chart-change {color}", title=description),
            html.Span(["High ", html.B(format_price(high, prefix), **{"data-high": high})], className="chart-fact"),
            html.Span(["Low ", html.B(format_price(low, prefix), **{"data-low": low})], className="chart-fact"),
            volume_fact(period, is_running(period.index, chart_timeframe(tab), datetime.now(UTC))),
            forecast_fact(tab["symbol"]),
        ]
    actions = []
    if "stats" in shown:
        actions += [
            html.Div(_level_chips(tab_id, overlays, last, prefix), className="level-chips"),
            dbc.Button(icon_text("layers", "Levels"), id={"type": "overlay-manage-btn", "index": tab_id},
                       color="secondary", outline=True, size="sm", title="Add and edit brackets and breaks"),
        ]
    actions += [
        html.Span(f"Prices from {outdated}", className="chart-outdated",
                  title="No current prices could be loaded; these are the last known ones")
        if outdated else
        html.Span(f"{datetime.now():%H:%M:%S}", className="chart-updated", title="Last update"),
        dbc.Button(icon("newspaper"), id={"type": "chart-news", "symbol": tab["symbol"], "where": tab_id}, color="secondary",
                   outline=True, size="sm", title="News and predictions of this company", n_clicks=0),
        dbc.Button(icon("waypoints"), id={"type": "graph-open", "symbol": tab["symbol"], "where": tab_id}, color="secondary",
                   outline=True, size="sm", title="Show its connections in the graph", n_clicks=0),
        dbc.Button(icon("settings"), id={"type": "panel-settings-btn", "index": tab_id}, color="secondary",
                   outline=True, size="sm", title="Settings of this chart"),
    ]
    return html.Div([html.Div(facts, className="chart-facts"), html.Div(actions, className="chart-actions")],
                    className="chart-head")


def _compared_frames(symbols: list[str], own: str, timeframe: str) -> dict[str, pd.DataFrame]:
    compared = list(dict.fromkeys(symbols))[:MAX_COMPARED]
    if own not in compared:
        compared[-1:] = [own]
    frames = {symbol: fetch_period(symbol, timeframe) for symbol in compared}
    return {symbol: df for symbol, df in frames.items() if df is not None}


def _figure(tab: dict, bars: pd.DataFrame, period_bars: int, overlays: dict, view: dict | None,
            symbols: list[str], shown: set[str]):
    symbol, timeframe, kind = tab["symbol"], chart_timeframe(tab), chart_type(tab)
    revision = f"{tab['id']}:{timeframe}:{kind}"
    if kind == "compare":
        return build_compare_figure(_compared_frames(symbols, symbol, timeframe), timeframe=timeframe,
                                    view=view, revision=revision)
    history = _with_warm_up(symbol, timeframe, bars) if shown & {"ma", "ema", "bb", "rsi", "macd"} else bars
    if timeframe in WEEKLY_TIMEFRAMES:
        period_bars = len(weekly_bars(bars.iloc[-period_bars:]))
        bars, history = weekly_bars(bars), weekly_bars(history)
    inside_bars = timeframe in INTRADAY_TIMEFRAMES + WEEKLY_TIMEFRAMES
    reports = earnings_marks(market_data.get_earnings(symbol), bars.index, inside_bars) if "earnings" in shown else []
    markers = []
    if "predictions" in shown:
        since = bars.index[0]
        since = since.tz_localize("UTC") if since.tzinfo is None else since
        markers = prediction_markers(load_predictions(symbol, since.to_pydatetime()), bars.index,
                                     inside_bars)
    return build_price_figure(
        bars, timeframe=timeframe, kind=kind, shown=shown, period_bars=period_bars,
        history=history,
        overlays=overlays, predictions=markers, earnings=reports, view=view, revision=revision,
    )


def panel_class(selectable: bool, active: bool) -> str:
    return "chart-panel" + (" selectable" if selectable else "") + (" selected" if selectable and active else "")


def chart_panel(tab: dict, *, overlays: dict | None, view: dict | None, loaded: dict | None,
                symbols: list[str], selectable: bool, active: bool) -> html.Div:
    """Complete panel. Problems with one symbol stay inside its own panel."""
    symbol, timeframe = tab["symbol"], chart_timeframe(tab)
    shown, overlays = shown_toggles(tab), overlays or {}
    started = time.monotonic()
    period = base = outdated = None
    prefix = ""
    try:
        result = load_bars(symbol, timeframe, is_extended(loaded, symbol, timeframe))
        if result is None:
            known = symbol in load_quotes([symbol])
            body = dbc.Alert(f"No {TIMEFRAME_LABELS[timeframe]} data for {symbol}. Try another timeframe." if known
                             else f"No prices found for {symbol}. Check the symbol, or try again later.",
                             color="warning", className="m-2")
        else:
            bars, period_bars, outdated = result
            period = bars.iloc[-period_bars:]
            prefix = load_quotes([symbol]).get(symbol, {}).get("prefix", "")
            base = change_base(symbol, timeframe, period)
            figure = _figure(tab, bars, period_bars, overlays, view, symbols, shown)
            figure.update_layout(meta={**figure.layout.meta, "symbol": symbol, "base": base[0], "prefix": prefix})
            body = dcc.Graph(
                id={"type": "chart-graph", "index": tab["id"]}, figure=figure,
                className="chart-graph", responsive=True,
                config={
                    "displaylogo": False, "scrollZoom": True, "doubleClick": False,
                    "edits": {"shapePosition": True},
                    "modeBarButtons": [["zoom2d", "pan2d", "toImage"]],
                    "toImageButtonOptions": {"format": "png", "scale": 2, "filename": f"{symbol}_{timeframe}"},
                },
            )
    except Exception as exc:
        logger.error("Could not draw the chart of %s: %s", symbol, exc, exc_info=True)
        body = dbc.Alert(f"The chart of {symbol} could not be drawn. Details are in the log.",
                         color="danger", className="m-2")
    elapsed = time.monotonic() - started
    if elapsed > 1:
        logger.warning("[Performance] Chart of %s (%s) took %.2fs", symbol, timeframe, elapsed)

    return html.Div([_header(tab, period, base, overlays, shown, outdated, prefix), body], id={"type": "quad-panel", "index": tab["id"]},
                    className=panel_class(selectable, active))
