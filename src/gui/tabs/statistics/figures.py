"""Figures of the statistics tab, built from plain values without a database."""
from datetime import date, datetime, timedelta

import plotly.graph_objects as go

from src.gui.utils.event_names import event_name
from src.gui.utils.plot_theme import ACCENT, DOWN, UP, apply_dark_theme

NEUTRAL = "#657a86"
TEXT = "#cfdae0"
MAX_EVENT_TYPES = 9
FIELD = "#2b7496"  # bars that only give the scale; the accent is left to what stands out


def _bars(values, **options) -> go.Bar:
    """Bars with their value next to them."""
    return go.Bar(text=[f"{value:,}" for value in values], textposition="outside", cliponaxis=False,
                  textfont={"color": TEXT}, **options)


def event_figure(events: list[tuple]) -> go.Figure:
    """Articles per event type, most frequent first; rare types share one bar."""
    ranked = sorted(((event_name(name), count) for name, count in events), key=lambda event: (-event[1], event[0]))
    shown, rest = ranked[:MAX_EVENT_TYPES], ranked[MAX_EVENT_TYPES:]
    if rest:
        shown.append((f"{len(rest)} more type{'s' if len(rest) > 1 else ''}", sum(count for _, count in rest)))
    total = sum(count for _, count in shown) or 1
    counts = [count for _, count in shown]
    fig = go.Figure(_bars(
        counts, x=counts, y=[name for name, _ in shown], orientation="h",
        marker={"color": [ACCENT, *[FIELD] * (len(counts) - 1)]}, customdata=[count / total for count in counts],
        hovertemplate="%{y}: %{x:,} articles (%{customdata:.1%})<extra></extra>",
    ))
    apply_dark_theme(fig, showlegend=False, dragmode=False, bargap=0.3, margin={"l": 8, "r": 48, "t": 4, "b": 4})
    fig.update_xaxes(visible=False)
    return fig.update_yaxes(autorange="reversed", automargin=True, ticksuffix="  ", dtick=1)


def quality_figure(bins: list[tuple], bin_count: int) -> go.Figure:
    """Histogram of the quality scores between 0 and 1."""
    lower = [float(index) / bin_count for index, _ in bins]
    fig = go.Figure(go.Bar(
        x=[start + 0.5 / bin_count for start in lower], y=[count for _, count in bins],
        width=0.94 / bin_count, marker={"color": FIELD},
        customdata=[f"{start:.2f} to {start + 1 / bin_count:.2f}" for start in lower],
        hovertemplate="Score %{customdata}: %{y:,} articles<extra></extra>",
    ))
    apply_dark_theme(fig, xaxis_title="Quality score", yaxis_title="Articles", showlegend=False, dragmode=False)
    return fig.update_xaxes(range=[0, 1], showgrid=False)


def sentiment_figure(positive: int, neutral: int, negative: int) -> go.Figure:
    """Share of positive, neutral and negative articles, always in this order."""
    counts = [positive, neutral, negative]
    total = sum(counts) or 1
    fig = go.Figure(go.Bar(
        x=counts, y=["Positive", "Neutral", "Negative"], orientation="h", marker={"color": [UP, NEUTRAL, DOWN]},
        text=[f"<b>{count / total:.0%}</b>  {count:,}" for count in counts], textposition="outside", cliponaxis=False,
        textfont={"color": TEXT, "size": 13}, hovertemplate="%{y}: %{x:,} articles<extra></extra>",
    ))
    apply_dark_theme(fig, showlegend=False, dragmode=False, bargap=0.35, margin={"l": 8, "r": 84, "t": 8, "b": 8})
    fig.update_xaxes(visible=False)
    return fig.update_yaxes(autorange="reversed", automargin=True, ticksuffix="  ", showgrid=False)


def impact_figure(low: int, medium: int, high: int) -> go.Figure:
    """Articles per impact level."""
    counts = [low, medium, high]
    total = sum(counts) or 1
    fig = go.Figure(_bars(
        counts, x=["Low<br>below 0.4", "Medium<br>0.4 to 0.7", "High<br>0.7 and more"], y=counts,
        marker={"color": ["#145a76", "#1a87b1", ACCENT]}, customdata=[count / total for count in counts],
        hovertemplate="%{x}: %{y:,} articles (%{customdata:.1%})<extra></extra>",
    ))
    apply_dark_theme(fig, showlegend=False, dragmode=False, bargap=0.4, margin={"l": 12, "r": 12, "t": 24, "b": 44})
    return fig.update_yaxes(visible=False).update_xaxes(showgrid=False)


def entity_sentiment_figure(entities: list[dict], limit: int = 15) -> go.Figure:
    """Average sentiment of the entities with the most articles.

    Ranking by the average would only show names with one very positive article.
    """
    most_mentioned = sorted(entities, key=lambda entity: (-entity["count"], entity["entity"]))[:limit]
    shown = sorted(most_mentioned, key=lambda entity: (-entity["avg_sentiment"], entity["entity"]))
    # Rounded as printed, so that -0.002 is a neutral zero. Plotly shows the raw number for
    # formats like "+.2f", so signs are written here.
    values = [round(entity["avg_sentiment"], 2) or 0.0 for entity in shown]
    reach = max([abs(value) for value in values] + [0.1]) * 1.25
    fig = go.Figure(go.Bar(
        x=values, y=[entity["entity"] for entity in shown], orientation="h",
        marker={"color": [UP if value > 0 else DOWN if value < 0 else NEUTRAL for value in values]},
        text=[f"{value:+.2f}" if value else "0.00" for value in values], textposition="outside", cliponaxis=False, textfont={"color": TEXT},
        customdata=[entity["count"] for entity in shown],
        hovertemplate="%{y}: %{text} on average in %{customdata:,} articles<extra></extra>",
    ))
    apply_dark_theme(fig, showlegend=False, dragmode=False, bargap=0.35, height=max(260, len(shown) * 28 + 60),
                     xaxis_title="Average sentiment, entities with the most articles",
                     margin={"l": 8, "r": 20, "t": 8, "b": 44})
    fig.update_xaxes(range=[-reach, reach], zeroline=True, zerolinecolor=NEUTRAL, tickformat=".1f")
    return fig.update_yaxes(autorange="reversed", automargin=True, ticksuffix="  ", showgrid=False, dtick=1)


def fill_gaps(counts: list[tuple], step: timedelta) -> list[tuple]:
    """Add the days or hours without articles, which the query does not return."""
    known = dict(counts)
    moment, last = min(known), max(known)
    filled = []
    while moment <= last:
        filled.append((moment, known.get(moment, 0)))
        moment += step
    return filled


def news_volume_figure(counts: list[tuple], hourly: bool, today: date | None = None) -> go.Figure:
    """Articles per day, or per hour for short periods, with the weekly average.

    The average ends before ``today``: half a day would pull it down every morning.
    """
    filled = fill_gaps(counts, timedelta(hours=1) if hourly else timedelta(days=1))
    moments, values = [moment for moment, _ in filled], [count for _, count in filled]
    fig = go.Figure(go.Bar(
        x=moments, y=values, name="Articles", marker={"color": FIELD},
        hovertemplate="%{y:,} articles<extra></extra>",
    ))
    if not hourly and len(values) >= 14:
        average = [sum(values[end - 6:end + 1]) / 7 if end >= 6 and moments[end] != today else None
                   for end in range(len(values))]
        fig.add_trace(go.Scatter(x=moments, y=average, name="7-day average", mode="lines",
                                 line={"color": "#e5b04a", "width": 2},
                                 hovertemplate="%{y:,.0f} on average over 7 days<extra></extra>"))
    apply_dark_theme(fig, yaxis_title="Articles per hour" if hourly else "Articles per day", hovermode="x unified", dragmode=False,
                     bargap=0.2, showlegend=len(fig.data) > 1, margin={"l": 48, "r": 12, "t": 24, "b": 28},
                     legend={"orientation": "h", "x": 0, "xanchor": "left", "y": 1.02, "yanchor": "bottom"})
    return fig.update_xaxes(showgrid=False, hoverformat="%d %b %Y, %H:%M" if hourly else "%a, %d %b %Y")


def is_short_period(start: date | datetime | None, end: date | datetime | None) -> bool:
    """Whether a period is so short that daily bars would say nothing."""
    return bool(start and end) and end - start <= timedelta(hours=48)
