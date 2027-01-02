"""Settings tab: layout."""

from datetime import datetime, timedelta

import dash_bootstrap_components as dbc
from dash import dcc, html

from src.config.settings import settings as _settings
from src.gui.utils.icons import icon_text

LLM_MODELS = {
    "ollama": [
        {"label": "Qwen 3 (8B) - Fast", "value": "qwen3:8b"},
        {"label": "Llama 3.1 (8B)", "value": "llama3.1:8b"},
        {"label": "Mistral (7B)", "value": "mistral:7b"},
        {"label": "Gemma 2 (9B)", "value": "gemma2:9b"},
        {"label": "Phi-3 (3.8B) - Lightweight", "value": "phi3"},
    ],
    "openai": [
        {"label": "GPT-4o-mini (Recommended)", "value": "gpt-4o-mini"},
        {"label": "GPT-3.5-turbo", "value": "gpt-3.5-turbo"},
        {"label": "GPT-4o", "value": "gpt-4o"},
        {"label": "GPT-4-turbo", "value": "gpt-4-turbo"},
    ],
    "anthropic": [
        {"label": "Claude Haiku 5.5 (Fast, low cost)", "value": "claude-haiku-5-5"},
        {"label": "Claude Sonnet 5.6 (Balanced)", "value": "claude-sonnet-5-6"},
        {"label": "Claude Opus 5.6 (Powerful)", "value": "claude-opus-5-6"},
    ],
}


def _section_header(title: str, icon_name: str):
    """Compact section header for settings cards."""
    return html.H5(icon_text(icon_name, title))


def _phase_switch(switch_id: str, title: str, text: str) -> html.Div:
    """One pipeline phase: name and explanation left, switch right."""
    return html.Div([
        html.Div([html.Label(title, htmlFor=switch_id),
                  html.Div(text, className="text-muted small")]),
        dbc.Switch(id=switch_id, value=True, className="mb-0"),
    ], className="setting-row")


def create_layout():
    """Create settings tab layout."""
    return dbc.Container([
        dbc.Row([
            dbc.Col([
                # ---- 1. Pipeline Configuration ----
                dbc.Card([
                    dbc.CardHeader([
                        _section_header("Pipeline", "sliders-horizontal"),
                        html.P("Interval and pipeline phases.", className="text-muted small mb-0")
                    ]),
                    dbc.CardBody([
                        html.Div([
                            html.Div([
                                html.Label("Check interval"),
                                html.Div("Batch sizes adjust themselves to the run time.",
                                         className="text-muted small"),
                            ]),
                            html.Div(
                                dcc.Slider(
                                    id="settings-interval",
                                    min=1,
                                    max=60,
                                    step=1,
                                    value=_settings.pipeline_interval_minutes,
                                    marks={1: "1m", 15: "15m", 30: "30m", 60: "1h"},
                                ),
                                className="setting-wide",
                            ),
                        ], className="setting-row"),
                        _phase_switch("settings-enable-scenarios", "Scenario Generation",
                                      "Stress-test scenarios for predictions."),
                        _phase_switch("settings-enable-fact-checking", "Fact Verification",
                                      "Verify factual claims (uses many tokens)."),
                        _phase_switch("settings-enable-calibration", "Confidence Calibration",
                                      "Calibrate prediction confidence scores."),
                        _phase_switch("settings-enable-meta-strategy", "Meta-Strategy Ensemble",
                                      "Ensemble predictions from multiple models."),
                        html.Div(
                            dbc.Button(icon_text("check", "Save Pipeline Settings"), id="btn-save-settings",
                                       color="primary", size="sm"),
                            className="form-actions",
                        ),
                        html.Div(id="settings-save-status", className="mt-2")
                    ])
                ], className="mb-3"),

                # ---- 2. LLM Configuration ----
                dbc.Card([
                    dbc.CardHeader([
                        _section_header("LLM", "bot"),
                        html.P("AI model for content analysis.", className="text-muted small mb-0")
                    ]),
                    dbc.CardBody([
                        dbc.Row([
                            dbc.Col([
                                dbc.Label("Provider", className="small text-muted fw-semibold"),
                                dcc.Dropdown(
                                    id="settings-llm-provider",
                                    options=[
                                        {"label": "Ollama (local)", "value": "ollama"},
                                        {"label": "OpenAI", "value": "openai"},
                                        {"label": "Anthropic (Claude)", "value": "anthropic"}
                                    ],
                                    value="ollama",
                                    clearable=False,
                                    className="mb-3"
                                )
                            ], md=6),
                            dbc.Col([
                                dbc.Label("Model", className="small text-muted fw-semibold"),
                                dcc.Dropdown(
                                    id="settings-llm-model",
                                    placeholder="Select model…",
                                    clearable=False,
                                    className="mb-3"
                                )
                            ], md=6)
                        ]),
                        html.Div(id="llm-provider-settings"),
                        dbc.Alert(id="llm-cost-info", color="info", className="mt-3"),
                        html.Div(
                            dbc.Button(icon_text("check", "Save LLM Settings"), id="btn-save-llm-settings",
                                       color="primary", size="sm"),
                            className="form-actions",
                        ),
                        html.Div(id="llm-settings-save-status", className="mt-2")
                    ])
                ], className="mb-3")
            ], lg=7),

            # ---- 3. Database Management ----
            dbc.Col([
                dbc.Card([
                    dbc.CardHeader([
                        _section_header("Danger Zone", "triangle-alert"),
                        html.P("Deleted data cannot be restored.", className="text-muted small mb-0")
                    ]),
                    dbc.CardBody([
                        html.H6("Clear News", className="fw-semibold mb-2"),
                        dbc.Row([
                            dbc.Col([
                                dbc.Label("Time Range", className="small text-muted"),
                                dcc.Dropdown(
                                    id="settings-news-timerange",
                                    options=[
                                        {"label": "All News", "value": "all"},
                                        {"label": "Last 24h", "value": "1d"},
                                        {"label": "Last 7 Days", "value": "7d"},
                                        {"label": "Last 30 Days", "value": "30d"},
                                        {"label": "Last 90 Days", "value": "90d"},
                                        {"label": "Custom", "value": "custom"}
                                    ],
                                    value="7d",
                                    clearable=False
                                )
                            ], md=6),
                            dbc.Col([
                                html.Div([
                                    dbc.Label("Custom Date Range", className="small text-muted"),
                                    dcc.DatePickerRange(
                                        id="settings-news-custom-dates",
                                        start_date=(datetime.now() - timedelta(days=7)).date(),
                                        end_date=datetime.now().date(),
                                        display_format="YYYY-MM-DD",
                                        disabled=True
                                    )
                                ], id="custom-date-container")
                            ], md=6)
                        ], className="mb-3"),
                        dbc.Button(icon_text("trash-2", "Clear News"), id="btn-clear-news", color="danger",
                                   outline=True, size="sm"),
                        html.Div(id="news-clear-status"),

                        html.Hr(),
                        html.H6("Clear Predictions", className="fw-semibold mb-2"),
                        dbc.Row([
                            dbc.Col([
                                dbc.Label("Time Range", className="small text-muted"),
                                dcc.Dropdown(
                                    id="settings-pred-timerange",
                                    options=[
                                        {"label": "All Predictions", "value": "all"},
                                        {"label": "Last 24h", "value": "1d"},
                                        {"label": "Last 7 Days", "value": "7d"},
                                        {"label": "Last 30 Days", "value": "30d"}
                                    ],
                                    value="7d",
                                    clearable=False
                                )
                            ], md=6)
                        ], className="mb-3"),
                        dbc.Button(icon_text("trash-2", "Clear Predictions"), id="btn-clear-predictions",
                                   color="danger", outline=True, size="sm"),
                        html.Div(id="pred-clear-status"),

                        html.Hr(),
                        html.H6("Clear Entire Database", className="fw-semibold mb-1"),
                        html.P("All data (News, Predictions, Entities, …) will be deleted.",
                               className="text-muted small mb-2"),
                        dbc.Button(icon_text("trash-2", "Clear Entire Database"), id="btn-clear-all",
                                   color="danger", size="sm"),
                        html.Div(id="all-clear-status", className="mt-2")
                    ])
                ], className="danger-zone mb-3")
            ], lg=5)
        ]),

        # Confirmation modal
        dbc.Modal([
            dbc.ModalHeader(dbc.ModalTitle("Confirm Action")),
            dbc.ModalBody(html.Div(id="confirm-modal-body")),
            dbc.ModalFooter([
                dbc.Button("Cancel", id="btn-confirm-cancel", color="secondary", className="me-2"),
                dbc.Button("Confirm Delete", id="btn-confirm-delete", color="danger", className="rounded-2")
            ])
        ], id="confirm-modal", is_open=False, backdrop="static", className="rounded-3"),
    ], fluid=True)
