"""Shared look of the dashboard's Plotly figures."""
import functools

import plotly.graph_objects as go

# Same values as the tokens in assets/theme_dark.css
ACCENT = "#1fb4ec"
UP = "#45c97c"
DOWN = "#ff6a5e"

DARK_THEME = {
    "template": "plotly_dark",
    "paper_bgcolor": "rgba(0,0,0,0)",
    "plot_bgcolor": "rgba(0,0,0,0)",
    "font": {"color": "#929aa1", "size": 11, "family": "Archivo, system-ui, sans-serif"},
    "modebar": {"bgcolor": "rgba(0,0,0,0)", "color": "#6d757c", "activecolor": "#d3d7da"},
    "margin": {"l": 48, "r": 20, "t": 16, "b": 40},
    "colorway": [ACCENT, "#45c97c", "#e5b04a", "#ff6a5e", "#7f9cf5", "#a78bfa"],
}

# For small overview charts: zoom tools would cover the data and have little use there
OVERVIEW_CONFIG = {"displaylogo": False, "modeBarButtons": [["toImage"]]}


def apply_dark_theme(fig: go.Figure, **layout) -> go.Figure:
    """Give a figure the transparent dark look plus any extra layout options."""
    fig.update_layout(**{**DARK_THEME, **layout})
    return fig.update_xaxes(gridcolor="#25292d", zerolinecolor="#3d444a").update_yaxes(
        gridcolor="#25292d", zerolinecolor="#3d444a")


@functools.cache
def loading_figure() -> dict:
    """Placeholder until the first callback; without one Plotly draws white axes.

    Every page load contains it once per chart, so it is built once and does without
    the template, which is many times larger and styles nothing that is visible here.
    """
    figure = message_figure("Loading...", color=DARK_THEME["font"]["color"], size=12).to_plotly_json()
    del figure["layout"]["template"]
    return figure


def message_figure(text: str, *, color: str = "gray", size: int = 14,
                   hide_axes: bool = True, **layout) -> go.Figure:
    """Build an empty dark-themed figure showing a centered message."""
    fig = go.Figure()
    fig.add_annotation(
        text=text,
        xref="paper", yref="paper",
        x=0.5, y=0.5, showarrow=False,
        font={"size": size, "color": color}
    )
    if hide_axes:
        layout = {"xaxis": {"visible": False}, "yaxis": {"visible": False}, **layout}
    return apply_dark_theme(fig, **layout)
