"""Plotly figures of the live charts.

All panes share one category axis, so nights and weekends leave no gaps and the
crosshair spans price, volume and RSI. The y axes are fixed: price_charts.js fits
them to the visible bars. ``layout.meta`` carries what that script needs.
"""
import math
import time

import pandas as pd
import plotly.graph_objects as go

from src.gui.tabs.charts.chart_options import INTRADAY_TIMEFRAMES, WEEKLY_TIMEFRAMES
from src.gui.tabs.charts.indicators import (
    bollinger_bands,
    exponential_average,
    macd,
    moving_average,
    rsi,
    session_vwap,
)
from src.gui.tabs.charts.utils import _build_overlay_shapes
from src.gui.utils.plot_theme import DOWN, UP, apply_dark_theme
from src.gui.utils.price_format import format_price

BACKGROUND = "#0a0b0c"
MUTED = "#929aa1"
CLOSE_COLOR = "#d3d7da"
# Fixed color per line, chosen to stay apart for color-blind readers as well
MA_COLORS = {20: "#d28e05", 50: "#338ced", 200: "#e24d8b"}
EMA_COLORS = {9: "#3fb8c9", 21: "#e76624"}
VWAP_COLOR = "#9887ef"
MACD_COLOR, SIGNAL_COLOR = "#338ced", "#d28e05"
COMPARE_COLORS = ("#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23")
MAX_COMPARED = len(COMPARE_COLORS)

PANES = ("volume", "rsi", "macd")
PANE_HEIGHT = 0.17
SMALL_PANE_HEIGHT = 0.13  # with all three panes
PANE_GAP = 0.03
Y_PADDING = 0.06


def bar_labels(index: pd.DatetimeIndex, timeframe: str) -> list[str]:
    """Unique, readable axis label of every bar, in the time zone of the exchange."""
    return list(index.strftime("%d %b %H:%M" if timeframe in INTRADAY_TIMEFRAMES else "%d %b %y"))


def weekly_bars(df: pd.DataFrame) -> pd.DataFrame:
    """Daily bars combined into weeks, each labelled with its Monday."""
    rules = {"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"}
    weeks = df.resample("W-MON", label="left", closed="left")
    return weeks.agg({name: rule for name, rule in rules.items() if name in df.columns}).dropna(subset=["Close"])


def last_bar_span(index: pd.DatetimeIndex, timeframe: str) -> list[float] | None:
    """Start and end of the last bar in epoch seconds: a quote from in between belongs to it."""
    if index.tz is None:
        return None
    if timeframe in INTRADAY_TIMEFRAMES:
        length = pd.Timedelta(minutes=1 if timeframe == INTRADAY_TIMEFRAMES[0] else 5)
    else:
        length = pd.DateOffset(days=7 if timeframe in WEEKLY_TIMEFRAMES else 1)
    return [index[-1].timestamp(), (index[-1] + length).timestamp()]


def utc_offset(index: pd.DatetimeIndex, timeframe: str) -> float | None:
    """Seconds between the clock of the labels and UTC; None for bars of whole days."""
    if timeframe not in INTRADAY_TIMEFRAMES or index.tz is None:
        return None
    return index[-1].utcoffset().total_seconds()


def home_range(total: int, period_bars: int) -> list[float]:
    """Visible bars of the selected timeframe, with some room next to the last bar."""
    return [total - period_bars - 0.5, total - 0.5 + max(0.5, period_bars * 0.02)]


def resolve_view(view: dict | None, timeframe: str, labels: list[str], home: list[float]) -> list[float]:
    """Saved position as axis range, or the home range if it does not fit this data.

    The position is stored by bar label, not by index: loading older bars or a new
    trading day moves the indices.
    """
    if not isinstance(view, dict) or view.get("timeframe") != timeframe:
        return home
    try:
        span = float(view["span"])
        if not math.isfinite(span) or span <= 0:
            return home
        if view.get("follow"):
            right = len(labels) - 1 + float(view["right_gap"])
            return [right - span, right]
        left = labels.index(view["bar"]) + float(view["offset"])
    except (KeyError, TypeError, ValueError):
        return home
    return [left, left + span]


def fit_range(series: list[pd.Series], view: list[float], include: list[float] = (),
              log: bool = False) -> list[float] | None:
    """Value range of the visible part of some series; as exponents of 10 for a logarithmic axis."""
    first, last = max(0, math.ceil(view[0])), math.floor(view[1]) + 1
    parts = [values.iloc[first:last].dropna() for values in series]
    if log:
        parts = [part[part > 0] for part in parts]
    values = [bound for part in parts if len(part) for bound in (part.min(), part.max())]
    if not values:
        return None
    values += include
    if log:
        values = [math.log10(value) for value in values if value > 0]
        if not values:
            return None
    low, high = float(min(values)), float(max(values))
    padding = (high - low) * Y_PADDING or abs(high) * 0.01 or 1.0
    return [low - padding, high + padding]


def _uid(name: str) -> str:
    """Stable trace id. Plotly uses it in CSS selectors, so symbols need escaping."""
    return "t-" + "".join(char if char.isalnum() else f"_{ord(char)}_" for char in name)


def _line(labels, values, name, color, **options) -> go.Scatter:
    line = {"color": color, "width": options.pop("width", 1.5), "dash": options.pop("dash", "solid")}
    return go.Scatter(x=labels, y=values, name=name, uid=_uid(name), mode="lines", line=line, hoverinfo="none", **options)


def _add_price(fig: go.Figure, df: pd.DataFrame, labels: list[str], kind: str) -> None:
    if kind == "line":
        fig.add_trace(_line(labels, df["Close"], "Close", CLOSE_COLOR, width=2))
        return
    # Rising candles are hollow: the direction does not depend on color alone
    fig.add_trace(go.Candlestick(
        x=labels, open=df["Open"], high=df["High"], low=df["Low"], close=df["Close"],
        name="Price", uid="Price", hoverinfo="none",
        increasing={"line": {"color": UP, "width": 1.3}, "fillcolor": BACKGROUND},
        decreasing={"line": {"color": DOWN, "width": 1.3}, "fillcolor": DOWN},
    ))


def _add_indicators(fig, df, history, labels, shown, intraday) -> list[pd.Series]:
    """Draw the lines on the price pane; returns them for fitting the axis."""
    close = history["Close"]
    drawn = []

    def add(values, name, color, **options):
        values = values.reindex(df.index)
        if values.notna().any():
            fig.add_trace(_line(labels, values, name, color, **options))
            drawn.append(values)

    if "bb" in shown:
        lower, upper = bollinger_bands(close)
        add(lower, "BB low", MUTED, width=1)
        add(upper, "BB high", MUTED, width=1, fill="tonexty", fillcolor="rgba(146, 154, 161, 0.08)")
    if "ma" in shown:
        for window, color in MA_COLORS.items():
            if not (intraday and window == 200):
                add(moving_average(close, window), f"MA {window}", color)
    if "ema" in shown:
        for window, color in EMA_COLORS.items():
            add(exponential_average(close, window), f"EMA {window}", color, dash="dash")
    if "vwap" in shown:
        add(session_vwap(df), "VWAP", VWAP_COLOR)
    return drawn


def _add_predictions(fig, df, labels, markers) -> list[pd.Series]:
    """Draw the markers; returns their heights for fitting the axis."""
    heights = []
    styles = {"up": ("triangle-up", UP), "down": ("triangle-down", DOWN), "flat": ("circle", MUTED)}
    offset = float((df["High"] - df["Low"]).median() or 0) * 0.6
    for direction, (symbol, color) in styles.items():
        own = [marker for marker in markers if marker["direction"] == direction]
        if not own:
            continue
        spots = [marker["position"] for marker in own]
        y = df["Low"].iloc[spots] - offset if direction == "up" else df["High"].iloc[spots] + offset
        heights.append(pd.Series(y.to_numpy(), index=df.index[spots]).reindex(df.index))
        fig.add_trace(go.Scatter(
            x=[labels[spot] for spot in spots], y=y, mode="markers", meta="marker",
            name=f"Predicted {direction}", uid=f"predicted-{direction}",
            marker={"symbol": symbol, "size": 12, "color": color, "line": {"color": BACKGROUND, "width": 2}},
            customdata=[marker["id"] for marker in own], text=[marker["text"] for marker in own], hovertemplate="%{text}<extra></extra>",
        ))
    return heights


def _add_earnings(fig, labels, marks) -> None:
    """Annotations at the bottom of the price pane, so they never leave the visible range."""
    for mark in marks:
        fig.add_annotation(
            x=labels[mark["position"]], yref="y domain", y=0, yanchor="bottom", text="<b>E</b>",
            hovertext=mark["text"], showarrow=False, borderpad=2, bgcolor=BACKGROUND,
            bordercolor=UP if mark["beat"] else DOWN, font={"size": 10, "color": UP if mark["beat"] else DOWN},
        )


def _add_pane(fig, pane: str, number: int, df, history, labels, visible) -> dict:
    """Draw the volume, RSI or MACD below the price; returns the settings of its axis."""
    axis = f"y{number}"
    if pane == "volume":
        colors = [UP if close >= open_ else DOWN for close, open_ in zip(df["Close"], df["Open"], strict=True)]
        fig.add_trace(go.Bar(x=labels, y=df["Volume"], name="Volume", uid="Volume", yaxis=axis,
                             marker={"color": colors, "opacity": 0.45, "line": {"width": 0}}, hoverinfo="none"))
        fitted = fit_range([df["Volume"]], visible)
        return {"range": [0, fitted[1] if fitted and fitted[1] > 0 else 1], "tickformat": ".2s", "nticks": 3}
    if pane == "rsi":
        fig.add_trace(_line(labels, rsi(history["Close"]).reindex(df.index), "RSI 14", VWAP_COLOR, yaxis=axis))
        return {"range": [0, 100], "tickvals": [30, 70]}
    distance, signal = (values.reindex(df.index) for values in macd(history["Close"]))
    gap = distance - signal
    fig.add_trace(go.Bar(x=labels, y=gap, name="Gap", uid="macd-gap", yaxis=axis, hoverinfo="none",
                         marker={"color": [UP if value >= 0 else DOWN for value in gap], "opacity": 0.45,
                                 "line": {"width": 0}}))
    fig.add_trace(_line(labels, distance, "MACD", MACD_COLOR, yaxis=axis))
    fig.add_trace(_line(labels, signal, "Signal", SIGNAL_COLOR, yaxis=axis))
    return {"range": fit_range([gap, distance, signal], visible) or [-1, 1], "nticks": 3}


def _style(fig: go.Figure, view: list[float], revision: str, meta: dict) -> go.Figure:
    apply_dark_theme(
        fig, autosize=True, margin={"l": 8, "r": 66, "t": 32, "b": 24}, showlegend=False,
        # Opaque: Plotly outlines the crosshair in the contrast color of the background
        paper_bgcolor=BACKGROUND, plot_bgcolor=BACKGROUND,
        modebar={"bgcolor": "rgba(0,0,0,0)", "color": "#6d757c", "activecolor": "#d3d7da"},
        hovermode="x", hoversubplots="axis", hoverdistance=50, spikedistance=-1, dragmode="pan", bargap=0.25,
        hoverlabel={"bgcolor": "#262a2e", "bordercolor": "#3d444a", "font": {"size": 12, "color": "#d3d7da"}},
        uirevision=revision, meta=meta,
    )
    spike = {"showspikes": True, "spikemode": "across", "spikethickness": 1, "spikedash": "dot", "spikecolor": "#6d757c"}
    # The range always comes from the server, so the axes never keep an older one
    fresh = str(time.time())
    # Likewise, a dragged line shows its stored price, also when saving failed
    fig.update_layout(editrevision=fresh)
    # The margins are fixed; measuring every label would double the time to draw
    fig.update_yaxes(side="right", fixedrange=True, automargin=False, zeroline=False, uirevision=fresh,
                     spikesnap="cursor", **spike)
    fig.update_xaxes(type="category", range=view, nticks=8, tickangle=0, showgrid=False, zeroline=False,
                     automargin=False, ticklabeloverflow="hide past div",
                     anchor="free", position=0, rangeslider={"visible": False}, uirevision=fresh,
                     spikesnap="hovered data", **spike)
    return fig


def build_price_figure(
    df: pd.DataFrame, *, timeframe: str, kind: str, shown: set[str], period_bars: int,
    history: pd.DataFrame | None = None, overlays: dict | None = None,
    predictions: list[dict] = (), earnings: list[dict] = (), view: dict | None = None, revision: str = "chart",
) -> go.Figure:
    """Price chart with the chosen indicators.

    ``history`` may start earlier than ``df``, so averages have a value from the first
    visible bar. ``period_bars`` is the number of bars of the selected timeframe.
    """
    intraday = timeframe in INTRADAY_TIMEFRAMES
    history = df if history is None else history
    weekly = timeframe in WEEKLY_TIMEFRAMES
    log = "log" in shown
    labels = bar_labels(df.index, timeframe)
    home = home_range(len(df), period_bars)
    visible = resolve_view(view, timeframe, labels, home)

    fig = go.Figure()
    _add_price(fig, df, labels, kind)
    drawn = _add_indicators(fig, df, history, labels, shown, intraday)
    price_series = [df["Close"]] if kind == "line" else [df["Low"], df["High"]]
    if "predictions" in shown:
        price_series += _add_predictions(fig, df, labels, predictions)

    last, opened = float(df["Close"].iloc[-1]), float(df["Open"].iloc[-1])
    last_color = UP if last >= opened else DOWN
    fig.add_trace(go.Scatter(
        x=[labels[0], labels[-1]], y=[last, last], mode="lines", meta="guide", uid="last", hoverinfo="skip",
        line={"color": last_color, "width": 1, "dash": "dot"},
    ))
    fig.add_annotation(
        xref="paper", x=1, xanchor="left", yref="y", y=math.log10(last) if log and last > 0 else last, text=format_price(last, ""),
        showarrow=False, bgcolor=last_color, borderpad=2, font={"size": 11, "color": BACKGROUND},
    )

    if "earnings" in shown:
        _add_earnings(fig, labels, earnings)

    panes = [pane for pane in PANES if pane in shown and (pane != "volume" or "Volume" in df.columns)]
    height = SMALL_PANE_HEIGHT if len(panes) == len(PANES) else PANE_HEIGHT
    bottom, axes = 0.0, {}
    for number, pane in reversed(list(enumerate(panes, start=2))):
        axes[pane] = f"yaxis{number}"
        settings = _add_pane(fig, pane, number, df, history, labels, visible)
        fig.update_layout({axes[pane]: {"domain": [bottom, bottom + height], **settings}})
        bottom += height + PANE_GAP

    # A level picked from the list stays in sight until the chart is moved
    level = view.get("level") if view and view.get("timeframe") == timeframe else None
    include = [float(level)] if isinstance(level, (int, float)) and math.isfinite(level) else []
    fig.update_layout(
        yaxis={"domain": [bottom, 1], "nticks": 8, "type": "log" if log else "linear",
               "range": fit_range([*price_series, *drawn], visible, include, log)},
        shapes=_build_overlay_shapes(overlays) if "stats" in shown else [],
    )
    return _style(fig, visible, revision, {
        "timeframe": timeframe, "home": home, "history": True, "weekly": weekly,
        "lastBar": last_bar_span(df.index, timeframe), "utcOffset": utc_offset(df.index, timeframe),
        "volumeAxis": axes.get("volume"), "macdAxis": axes.get("macd"),
    })


def build_compare_figure(frames: dict[str, pd.DataFrame], *, timeframe: str, view: dict | None = None,
                         revision: str = "compare") -> go.Figure:
    """Percent change of several symbols since the start of the timeframe."""
    closes = {}
    for symbol, df in frames.items():
        close = df["Close"]
        if timeframe in INTRADAY_TIMEFRAMES:
            zone = next(iter(frames.values())).index.tz
            close = close if zone is None or close.index.tz is None else close.tz_convert(zone)
        else:
            close = close.set_axis(pd.DatetimeIndex(close.index.date))
        closes[symbol] = close[~close.index.duplicated(keep="last")]
    # Exchanges have different holidays; a closed one keeps its last price
    table = pd.concat(closes, axis=1).sort_index().ffill()
    weekly = timeframe in WEEKLY_TIMEFRAMES
    change = table.apply(lambda column: (column / column.dropna().iloc[0] - 1) * 100)
    if weekly:
        change = change.resample("W-MON", label="left", closed="left").last().dropna(how="all")

    labels = bar_labels(change.index, timeframe)
    home = home_range(len(change), len(change))
    visible = resolve_view(view, timeframe, labels, home)
    fig = go.Figure()
    for symbol, color in zip(change.columns, COMPARE_COLORS, strict=False):
        fig.add_trace(_line(labels, change[symbol], symbol, color, width=2))
    fig.update_layout(yaxis={
        "range": fit_range([change[column] for column in change.columns], visible), "ticksuffix": "%",
    })
    _style(fig, visible, revision, {"timeframe": timeframe, "home": home, "history": False, "unit": "%", "weekly": weekly,
                                      "utcOffset": utc_offset(change.index, timeframe)})
    return fig.update_yaxes(zeroline=True, zerolinecolor="#6d757c")
