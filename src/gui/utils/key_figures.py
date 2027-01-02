"""Rows of key figures above the tables of the tabs."""
from dash import ctx, html
from dash.exceptions import PreventUpdate

from src.gui.utils.price_format import percent_change

# Results needed before an average or a share gets a color: a handful of calls,
# often made on one day, says nothing about the model
FEW_RESULTS = 30

# Instead of no children at all, which would show as still loading
NO_FIGURES = [html.Div(hidden=True)]

ROW_CLASS = "metric-grid metric-grid-5 load-area mb-3"


def key_figure_row(component_id: str) -> html.Div:
    """Empty row of up to five cards, filled by a callback."""
    return html.Div(id=component_id, className=ROW_CLASS)


def figure_filter(tab: str, field: str, value, text: str) -> html.Button:
    """Part of a key figure that limits the list below to what it counts."""
    return html.Button(text, id={"type": "figure-filter", "tab": tab, "field": field, "value": value},
                       className="figure-filter", title="Filter the list below; click again for all", n_clicks=0)


def clicked_filter() -> tuple:
    """(field, value) of the clicked figure. New buttons also trigger the callback, without a click."""
    if not ctx.triggered_id or not ctx.triggered[0]["value"]:
        raise PreventUpdate
    return ctx.triggered_id["field"], ctx.triggered_id["value"]


def counted(number: int, noun: str) -> str:
    return f"{number:,} {noun}{'' if number == 1 else 's'}"


def chance_of(judged: int, calls: int, rising: float | None = None) -> float:
    """Share of right predictions without any skill, if ``calls`` of them name a rise or fall and the others "flat".

    ``rising`` is the share of the calls after which the price rose. Above one half,
    calling a rise every time beats a coin toss, and is what the calls have to beat.
    """
    return (calls * max(0.5, rising or 0.0) + (judged - calls) / 3) / judged if judged else 0.5


def share_figure(hits: int, total: int, chance: float = 0.5) -> tuple[str, str, str]:
    """Value, color class and small print of a share of right calls; green if better than ``chance``."""
    if not total:
        return "\u2014", "text-muted", "None to judge yet"
    share = hits / total
    if total < FEW_RESULTS:
        return f"{share:.0%}", "text-muted", f"{hits} of {total}, too few to judge"
    return f"{share:.0%}", "text-success" if share > chance else "text-danger", f"{hits:,} of {total:,}"


def return_figure(average: float | None, total: int) -> tuple[str, str]:
    """Value and color class of an average return in percent."""
    text, tone = percent_change(average)
    return text, tone if total >= FEW_RESULTS else "text-muted"
