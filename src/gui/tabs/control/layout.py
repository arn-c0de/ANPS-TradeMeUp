"""Control tab: layout."""

import dash_bootstrap_components as dbc
from dash import dcc, html

from src.gui.utils.icons import icon_text

# Agents that can run on their own: the phase of the backfill script, None for
# the RSS fetch. The others only work on the results of a whole pipeline run.
_SINGLE_AGENTS = {
    "ingestion": ("Agent 1: Ingestion", None),
    "quality": ("Agent 1.5: Data Quality", "quality"),
    "content": ("Agent 2: Content Understanding", "content"),
    "fact_verification": ("Agent 2.5: Fact Verification", "facts"),
    "entity": ("Agent 3: Entity Mapping", "entities"),
    "impact": ("Agent 4: Impact Scoring", "impact"),
    "surprise": ("Agent 4.5: Surprise Quantification", "surprises"),
    "predictions": ("Agent 6: Predictions", "predictions"),
}


_AGENT_OPTIONS = [{"label": label, "value": key} for key, (label, _phase) in _SINGLE_AGENTS.items()]


# Phases the backfill script can skip, in execution order.
BACKFILL_PHASES = {
    "quality": "Quality Assessment",
    "content": "Content Understanding",
    "entities": "Entity Mapping",
    "facts": "Fact Verification",
    "surprises": "Surprise Scoring",
    "impact": "Impact Scoring",
    "predictions": "Predictions",
}


def phase_options(backlog: dict[str, int]) -> list[dict]:
    """Phases to choose, each with the number of articles that wait for it."""
    def label(phase, name):
        if phase not in backlog:
            return name
        waiting = backlog[phase]
        return [f"{name} ", html.Span(f"{waiting:,} open" if waiting else "done",
                                      className="text-warning" if waiting else "text-muted")]

    return [{"label": label(phase, name), "value": phase} for phase, name in BACKFILL_PHASES.items()]


def _run_block(icon_name: str, title: str, text: str, *children, **col_props) -> dbc.Col:
    """One action inside a card: heading, one line of explanation, controls."""
    return dbc.Col([
        html.H6(icon_text(icon_name, title)),
        html.P(text, className="text-muted small mb-2"),
        *children,
    ], className="run-block", **col_props)


def create_layout():
    """Create agent control tab layout"""
    return dbc.Container([
        dbc.Row([
            # Left: everything that starts a run
            dbc.Col([
                dbc.Card([
                    dbc.CardHeader(html.H5(icon_text("play", "Run Pipeline"))),
                    dbc.CardBody([
                        dbc.Row([
                            _run_block(
                                "rocket", "Full Pipeline", "All agents in sequence, ~15 minutes",
                                dbc.Button("Run Full Pipeline", id="btn-run-full-pipeline",
                                           color="primary", size="sm", className="w-100"),
                                md=4,
                            ),
                            _run_block(
                                "zap", "Quick Test", "Process 3 articles, ~2 minutes",
                                dbc.Button("Run Quick Test", id="btn-run-quick-test",
                                           color="primary", outline=True, size="sm", className="w-100"),
                                md=4,
                            ),
                            _run_block(
                                "bot", "Single Agent", "Run one agent on articles it has not processed",
                                dcc.Dropdown(id="agent-selector", options=_AGENT_OPTIONS,
                                             placeholder="Select agent...", className="mb-2"),
                                dbc.Button("Run Selected Agent", id="btn-run-single-agent",
                                           color="primary", outline=True, size="sm",
                                           className="w-100", disabled=True),
                                md=4,
                            ),
                        ], className="run-blocks"),
                        html.Hr(),
                        dbc.Row([
                            dbc.Col([
                                dbc.Label("Articles to process"),
                                dcc.Slider(
                                    id="slider-article-limit",
                                    min=1, max=50, step=1, value=10,
                                    marks={1: "1", 10: "10", 25: "25", 50: "50"},
                                ),
                            ], md=8),
                            dbc.Col(
                                dbc.Checklist(
                                    id="check-verbose",
                                    options=[{"label": "Verbose logging", "value": "verbose"}],
                                    value=["verbose"],
                                    switch=True,
                                ),
                                md=4,
                            ),
                        ], align="center"),
                    ]),
                ], className="mb-3"),

                dbc.Card([
                    dbc.CardHeader([
                        html.H5(icon_text("history", "Backfill")),
                        html.Span("Process existing articles for missing analyses",
                                  className="text-muted small"),
                    ]),
                    dbc.CardBody(dbc.Row([
                        _run_block(
                            "layers", "Full Backfill", "Complete all missing analyses",
                            dbc.Button("Run Full Backfill", id="btn-run-full-backfill",
                                       color="warning", outline=True, size="sm", className="w-100"),
                            md=4,
                        ),
                        _run_block(
                            "target", "Selective Backfill", "Choose specific analyses",
                            dbc.Checklist(
                                id="check-backfill-phases",
                                options=phase_options({}),
                                value=["facts", "surprises", "predictions"],
                                className="small",
                            ),
                            dbc.Button("Run Selected Phases", id="btn-run-selective-backfill",
                                       color="primary", outline=True, size="sm", className="w-100 mt-2"),
                            md=4,
                        ),
                        _run_block(
                            "sliders-horizontal", "Backfill Settings", "Articles per batch",
                            dcc.Slider(
                                id="slider-backfill-batch",
                                min=10, max=100, step=10, value=50,
                                marks={10: "10", 50: "50", 100: "100"},
                            ),
                            md=4,
                        ),
                    ], className="run-blocks")),
                ], className="mb-3"),
            ], lg=7),

            # Right: what is running and what it prints
            dbc.Col([
                dbc.Card([
                    dbc.CardHeader([
                        html.H5(icon_text("activity", "Execution Status")),
                        dbc.Badge("Idle", id="badge-pipeline-status", color="secondary"),
                    ]),
                    dbc.CardBody(html.Div(id="pipeline-status-display", children=[
                        html.P("No pipeline running. Select an option to start.",
                               className="text-muted mb-0")
                    ])),
                ], className="mb-3"),
                dbc.Card([
                    dbc.CardHeader(html.H5(icon_text("terminal", "Execution Log"))),
                    dbc.CardBody(html.Div(
                        html.Pre("Waiting for pipeline execution...", id="pipeline-log"),
                        className="log-view log-follow",
                    )),
                ], className="mb-3"),
            ], lg=5, className="fill-col"),
        ]),

        # Recent Executions
        dbc.Row([
            dbc.Col([
                dbc.Card([
                    dbc.CardHeader(html.H6(icon_text("history", "Recent Executions"))),
                    dbc.CardBody([
                        html.Div(id="recent-executions", className="load-area")
                    ])
                ])
            ], width=12)
        ]),

    ], fluid=True)


def create_action_toast() -> html.Div:
    """Feedback for the buttons of the top bar, visible in every tab."""
    return html.Div([
        html.Div(id="action-toast-area"),
        dcc.Interval(id="rss-fetch-watch", interval=1000, disabled=True),
    ])
