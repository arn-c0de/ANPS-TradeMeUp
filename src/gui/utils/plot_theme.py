"""Shared look of the dashboard's Plotly figures."""
import plotly.graph_objects as go

# Same values as the tokens in assets/theme_dark.css
ACCENT = "#5b9bff"
UP = "#35c48a"
DOWN = "#f26d78"

DARK_THEME = {
    "template": "plotly_dark",
    "paper_bgcolor": "rgba(0,0,0,0)",
    "plot_bgcolor": "rgba(0,0,0,0)",
    "font": {"color": "#8f9bb0", "size": 11},
    "modebar": {"bgcolor": "rgba(0,0,0,0)", "color": "#66728a", "activecolor": "#dbe2ec"},
    "margin": {"l": 48, "r": 20, "t": 16, "b": 40},
    "colorway": [ACCENT, "#35c48a", "#e5b04a", "#f26d78", "#4fb9da", "#a78bfa"],
}

# For small overview charts: zoom tools would cover the data and have little use there
OVERVIEW_CONFIG = {"displaylogo": False, "modeBarButtons": [["toImage"]]}


def apply_dark_theme(fig: go.Figure, **layout) -> go.Figure:
    """Give a figure the transparent dark look plus any extra layout options."""
    fig.update_layout(**{**DARK_THEME, **layout})
    return fig.update_xaxes(gridcolor="#232c3b", zerolinecolor="#344055").update_yaxes(
        gridcolor="#232c3b", zerolinecolor="#344055")


def loading_figure() -> go.Figure:
    """Placeholder until the first callback; without one Plotly draws white axes."""
    return message_figure("Loading...", color=DARK_THEME["font"]["color"], size=12)


def message_figure(text: str, *, color: str = "gray", size: int = 14,
                   hide_axes: bool = True, **layout) -> go.Figure:
    """Build an empty dark-themed figure showing a centered message."""
    fig = go.Figure()
    fig.add_annotation(
        text=text,
        xref="paper", yref="paper",
        x=0.5, y=0.5, showarrow=False,
        font=dict(size=size, color=color)
    )
    if hide_axes:
        layout = {"xaxis": dict(visible=False), "yaxis": dict(visible=False), **layout}
    return apply_dark_theme(fig, **layout)
