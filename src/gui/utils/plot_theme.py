"""Shared look of the dashboard's Plotly figures."""
import plotly.graph_objects as go

DARK_THEME = {
    "template": "plotly_dark",
    "paper_bgcolor": "rgba(0,0,0,0)",
    "plot_bgcolor": "rgba(0,0,0,0)",
}


def apply_dark_theme(fig: go.Figure, **layout) -> go.Figure:
    """Give a figure the transparent dark look plus any extra layout options."""
    return fig.update_layout(**DARK_THEME, **layout)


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
