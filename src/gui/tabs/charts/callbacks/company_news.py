"""Chart tab callbacks: panel with the news and predictions of a charted company."""

from datetime import UTC, datetime, timedelta

from dash import ALL, Input, Output, ctx, html
from dash.exceptions import PreventUpdate

from src.gui.tabs.charts.predictions import load_predictions
from src.gui.utils.article_list import article_row, articles_about
from src.gui.utils.callbacks import safe_callback
from src.gui.utils.company_logos import company_label
from src.gui.utils.icons import direction_icon, icon_text
from src.gui.utils.time_format import local_time
from src.models.database import get_scoped_session

NEWS_DAYS = 30
_PREDICTIONS_SHOWN = 6

_RESULTS = {True: ("right", "text-success"), False: ("wrong", "text-danger"), None: ("open", "text-muted")}


def _prediction_row(row: dict) -> html.Div:
    result, tone = _RESULTS[row["correct"]]
    sure = "" if row["confidence"] is None else f", {row['confidence']:.0%} sure"
    return html.Div([
        html.Span([direction_icon(row["direction"]), f" {row['horizon']}{sure}"]),
        html.Strong([html.Small(f"{local_time(row['time']):%d %b %H:%M} ", className="text-muted"),
                     html.Span(result, className=tone)]),
    ], className="kv-row")


def company_panel(symbol: str) -> html.Div:
    predictions = load_predictions(symbol, datetime.now(UTC) - timedelta(days=NEWS_DAYS))[:_PREDICTIONS_SHOWN]
    with get_scoped_session() as db:
        articles = articles_about(db, [symbol], NEWS_DAYS, limit=20)
    return html.Div([
        html.H6(icon_text("target", "Latest predictions")),
        *(map(_prediction_row, predictions) if predictions else
          [html.P(f"None in the last {NEWS_DAYS} days.", className="text-muted small")]),
        html.H6(icon_text("newspaper", "News"), className="mt-3"),
        *(map(article_row, articles) if articles else
          [html.P(f"None in the last {NEWS_DAYS} days.", className="text-muted small")]),
    ])


def register_company_news_callbacks(app):
    @app.callback(
        [Output("chart-news-panel", "is_open"), Output("chart-news-panel", "title"),
         Output("chart-news-body", "children")],
        Input({"type": "chart-news", "symbol": ALL, "where": ALL}, "n_clicks"),
        prevent_initial_call=True,
    )
    @safe_callback(default_return=(True, "News", html.P("The news could not be loaded.", className="text-warning")))
    def open_news(_clicks):
        # Every redrawn chart adds a new button, which also triggers this callback
        if not ctx.triggered_id or not ctx.triggered[0]["value"]:
            raise PreventUpdate
        symbol = ctx.triggered_id["symbol"]
        return True, company_label(symbol, symbol), company_panel(symbol)
