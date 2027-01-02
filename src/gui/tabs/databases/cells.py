"""Databases tab: cells of the record tables."""

from typing import Any

import dash_bootstrap_components as dbc
from dash import html

from src.gui.utils.company_logos import company_label
from src.gui.utils.decision_style import decision_color
from src.gui.utils.price_format import percent_change


def _stat_card(title: str, value: Any) -> html.Div:
    text = f"{value:,}" if isinstance(value, int) else str(value)
    return html.Div([html.Span(title), html.Strong(text)], className="kv-row")


def _news_cells(r: dict) -> list[html.Td]:
    return [
        html.Td(r["title"], title=r["title"], className="small cell-fill"),
        html.Td(r["source"], className="small text-nowrap"),
        html.Td(r["published_at"], className="small text-muted text-nowrap"),
        html.Td(r["state"].capitalize(),
                className="small " + ("text-success" if r["state"] == "analyzed" else "text-muted")),
        html.Td(str(r["predictions"]),
                className="text-warning" if r["predictions"] else "text-muted"),
    ]


def _news_delete_body(news_id: str) -> html.Div:
    return html.Div([
        html.P(f"Article ID: {news_id[:18]}…", className="text-muted small"),
        html.P("This will permanently delete the article and all directly related records "
               "(processed data, entity mappings, impact scores, etc.). It is not fetched again.",
               className="small"),
    ])


def _entity_cell(r: dict) -> html.Td:
    return html.Td([company_label(r["entity_id"], r["entity_name"]),
                    html.Small(r["entity_id"], className="text-muted ms-2")], className="small fw-semibold")


def _prediction_cells(r: dict) -> list[html.Td]:
    return [
        html.Td(r["prediction_id"][:18] + "…", className="small text-muted font-monospace"),
        _entity_cell(r),
        html.Td(r["horizon"], className="small"),
        html.Td(r["confidence"], className="small"),
        html.Td(str(r["news_count"]), className="small text-muted"),
        html.Td(r["created_at"], className="small text-muted"),
    ]


def _simulation_cells(r: dict) -> list[html.Td]:
    return [
        html.Td(r["simulation_id"][:12] + "…", className="small text-muted font-monospace"),
        _entity_cell(r),
        html.Td(r["horizon"], className="small"),
        html.Td(dbc.Badge(r["decision"].upper(), color=decision_color(r["decision"]), className="decision")),
        *(html.Td(text, className=f"small {color}")
          for text, color in map(percent_change, (r["expected_return_pct"], r["actual_return_pct"]))),
        html.Td(r["risk_score"], className="small"),
        html.Td(r["created_at"], className="small text-muted"),
    ]
