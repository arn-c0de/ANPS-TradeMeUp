"""
Testing Tab - Individual Agent Testing and Health Checks
Modular design for easy expansion as new agents are added
"""

import traceback
from datetime import UTC, datetime

import dash
import dash_bootstrap_components as dbc
from dash import Input, Output, State, dcc, html
from sqlalchemy.orm import Session

from src.agents import build_agent
from src.gui.utils.icons import icon, icon_text
from src.models.database import engine
from src.utils.redact import redact_text

# Agent test configurations - EASY TO EXPAND
AGENT_TESTS = {
    "agent_1": {
        "id": "1",
        "name": "Data Ingestion Agent",
        "description": "Fetch articles from RSS feeds",
        "module": "src.agents.ingestion_agent",
        "class": "IngestionAgent",
        "tier": "TIER 1: Data Ingestion"
    },
    "agent_1_5": {
        "id": "1.5",
        "name": "Data Quality Agent",
        "description": "Assess article quality and detect duplicates",
        "module": "src.agents.data_quality_agent",
        "class": "DataQualityAgent",
        "requires": "calculate_quality_score",
        "tier": "TIER 1: Data Ingestion"
    },
    "agent_2": {
        "id": "2",
        "name": "Content Understanding Agent",
        "description": "LLM-based content analysis",
        "module": "src.agents.content_understanding_agent",
        "class": "ContentUnderstandingAgent",
        "tier": "TIER 2: Understanding"
    },
    "agent_3": {
        "id": "3",
        "name": "Entity Mapping Agent",
        "description": "Extract and map entities to tickers",
        "module": "src.agents.entity_mapping_agent",
        "class": "EntityMappingAgent",
        "requires": "process_batch",
        "tier": "TIER 2: Understanding"
    },
    "agent_4": {
        "id": "4",
        "name": "Impact Scoring Agent",
        "description": "Calculate news impact scores",
        "module": "src.agents.impact_scoring_agent",
        "class": "ImpactScoringAgent",
        "requires": "process_batch",
        "tier": "TIER 3: Analysis"
    },
    "agent_4_5": {
        "id": "4.5",
        "name": "Surprise Quantification Agent",
        "description": "Detect earnings surprises",
        "module": "src.agents.surprise_quantification_agent",
        "class": "SurpriseQuantificationAgent",
        "requires": "calculate_surprise",
        "tier": "TIER 3: Analysis"
    },
    "agent_5": {
        "id": "5",
        "name": "Market Regime Detection Agent",
        "description": "Detect current market regime",
        "module": "src.agents.regime_detection_agent",
        "class": "RegimeDetectionAgent",
        "requires": "detect_regime",
        "tier": "TIER 3: Analysis"
    },
    "agent_6": {
        "id": "6",
        "name": "Prediction Agent",
        "description": "Generate market predictions",
        "module": "src.agents.prediction_agent",
        "class": "PredictionAgent",
        "requires": "process_batch",
        "tier": "TIER 4: Prediction"
    },
    "agent_7": {
        "id": "7",
        "name": "Fact Verification Agent",
        "description": "Verify news claims and detect misinformation",
        "module": "src.agents.fact_verification_agent",
        "class": "FactVerificationAgent",
        "requires": "process_batch",
        "tier": "TIER 3: Analysis"
    },
    "agent_8": {
        "id": "8",
        "name": "Correlation Analysis Agent",
        "description": "Analyze correlations between news and market movements",
        "module": "src.agents.correlation_analysis_agent",
        "class": "CorrelationAnalysisAgent",
        "requires": "process_batch",
        "tier": "TIER 3: Analysis"
    },
    "agent_9": {
        "id": "9",
        "name": "Signal Decay Agent",
        "description": "Track news impact decay over time",
        "module": "src.agents.signal_decay_agent",
        "class": "SignalDecayAgent",
        "requires": "process_batch",
        "tier": "TIER 3: Analysis"
    },
    "agent_10": {
        "id": "10",
        "name": "Scenario Generation Agent",
        "description": "Generate market scenarios based on news",
        "module": "src.agents.scenario_generation_agent",
        "class": "ScenarioGenerationAgent",
        "tier": "TIER 4: Prediction"
    },
    "agent_11": {
        "id": "11",
        "name": "Confidence Calibration Agent",
        "description": "Calibrate prediction confidence levels",
        "module": "src.agents.confidence_calibration_agent",
        "class": "ConfidenceCalibrationAgent",
        "tier": "TIER 4: Prediction"
    },
    "agent_12": {
        "id": "12",
        "name": "Meta Strategy Agent",
        "description": "Optimize strategy selection and weighting",
        "module": "src.agents.meta_strategy_agent",
        "class": "MetaStrategyAgent",
        "tier": "TIER 5: Optimization"
    },
    "agent_13": {
        "id": "13",
        "name": "Model Performance Monitor",
        "description": "Monitor and analyze model performance",
        "module": "src.agents.model_performance_monitor",
        "class": "ModelPerformanceMonitor",
        "tier": "TIER 5: Optimization"
    },
    "agent_14": {
        "id": "14",
        "name": "A/B Testing Agent",
        "description": "Run A/B tests on strategies and models",
        "module": "src.agents.ab_testing_agent",
        "class": "ABTestingAgent",
        "tier": "TIER 5: Optimization"
    },
    "simulation_engine": {
        "id": "15",
        "name": "Trading Simulation Engine",
        "description": "Validate predicted market impact, risk scoring, and trade decisions",
        "module": "src.simulations.trading_simulator",
        "class": "TradingSimulationEngine",
        "tier": "TIER 6: Simulation"
    }
}


_TIER_ICONS = {"1": "rss", "2": "brain", "3": "chart-column", "4": "target", "5": "gauge", "6": "flask-conical"}


def _tier_card(tier: str, agents: list) -> dbc.Card:
    """All agents of one tier as rows of a single card."""
    number, name = tier.removeprefix("TIER ").split(": ", 1)
    return dbc.Card([
        dbc.CardHeader([
            html.H5(icon_text(_TIER_ICONS.get(number, "bot"), name)),
            html.Span(f"Tier {number}", className="text-muted small"),
        ]),
        html.Div([_agent_row(key, info) for key, info in agents]),
    ], className="mb-3")


def create_layout():
    """Create testing tab layout"""
    tiers = {}
    for agent_key, agent_info in AGENT_TESTS.items():
        tiers.setdefault(agent_info["tier"], []).append((agent_key, agent_info))

    # Two columns of similar length, tiers in reading order
    columns, placed = ([], []), 0
    for tier, agents in sorted(tiers.items()):
        columns[placed * 2 >= len(AGENT_TESTS)].append(_tier_card(tier, agents))
        placed += len(agents)

    return dbc.Container([
        html.Div([
            html.Span("Check each agent for a working setup", className="text-muted small"),
            html.Div([
                dbc.Button(icon_text("play", "Test All Agents"), id="btn-test-all", color="primary", size="sm"),
                dbc.Button(icon_text("refresh-cw", "Reset Results"), id="btn-reset-tests",
                           color="secondary", outline=True, size="sm"),
            ], className="card-tools"),
        ], className="page-bar"),

        html.Div(id="test-summary"),

        dbc.Row([dbc.Col(cards, lg=6) for cards in columns]),

        # Detailed error log modal
        dbc.Modal([
            dbc.ModalHeader(dbc.ModalTitle("Error Details")),
            dbc.ModalBody([
                html.Div(id="error-detail-content")
            ]),
            dbc.ModalFooter(
                dbc.Button("Close", id="close-error-modal", className="ms-auto")
            ),
        ], id="error-modal", size="xl", scrollable=True),

        # Store for test results
        dcc.Store(id="store-test-results", data={}),
        dcc.Interval(id="interval-test-monitor", interval=1000, disabled=True)

    ], fluid=True)


def _agent_row(agent_key, agent_info):
    """One agent: number, name, what it does, last result and actions"""
    return html.Div([
        html.Span(agent_info["id"], className="agent-number"),
        html.Div([
            html.Div(agent_info["name"], title=f"{agent_info['module']}.{agent_info['class']}"),
            html.Div(agent_info["description"], className="text-muted small"),
        ], className="agent-info"),
        dbc.Badge("", id=f"badge-{agent_key}"),
        html.Div([
            dbc.Button(icon_text("play", "Test"), id=f"btn-test-{agent_key}",
                       color="primary", size="sm", outline=True),
            dbc.Button(icon("scroll-text"), id=f"btn-details-{agent_key}", color="secondary",
                       size="sm", outline=True, disabled=True, title="View error details"),
        ], className="table-actions"),
        html.Div(id=f"result-{agent_key}", className="agent-result"),
    ], className="agent-row")


def test_agent(agent_key):
    """
    Test individual agent
    Returns: (success: bool, message: str, details: dict)
    """
    agent_info = AGENT_TESTS.get(agent_key)
    if not agent_info:
        return False, "Agent configuration not found", {}

    start_time = datetime.now()

    try:
        # Dynamic import
        module_path = agent_info["module"]
        class_name = agent_info["class"]

        # Import module
        module = __import__(module_path, fromlist=[class_name])
        agent_class = getattr(module, class_name)

        with Session(engine) as db:
            # Most agents now open their own scoped sessions and take no
            # arguments; the rest still expect a session. build_agent asks the
            # constructor rather than consulting a hand-maintained list.
            agent = build_agent(agent_class, db)

            # Check if agent has required methods
            required_methods = ['process_batch', '__init__']
            missing_methods = [m for m in required_methods if not hasattr(agent, m)]
            if missing_methods:
                return (
                    False,
                    f"Missing methods: {', '.join(missing_methods)}",
                    {"missing": missing_methods},
                )

            # Agent-specific tests
            test_result = run_agent_specific_test(agent, agent_key)

        duration = (datetime.now() - start_time).total_seconds()

        if test_result["success"]:
            return True, f"Test passed in {duration:.2f}s", test_result
        else:
            return False, f"{test_result.get('message', 'Test failed')}", test_result

    except ImportError as e:
        message = redact_text(str(e))
        return False, f"Import Error: {message}", {"error": message, "traceback": redact_text(traceback.format_exc())}
    except Exception as e:
        message = redact_text(str(e))
        return False, f"Error: {message}", {"error": message, "traceback": redact_text(traceback.format_exc())}


def run_agent_specific_test(agent, agent_key):
    """Run agent-specific tests"""
    try:
        custom_check = _CUSTOM_CHECKS.get(agent_key)
        if custom_check:
            return custom_check(agent)

        # Everything else is a method-presence check, declared in AGENT_TESTS.
        required = AGENT_TESTS.get(agent_key, {}).get("requires")
        if required:
            if hasattr(agent, required):
                return {"success": True, "message": f"{required}() available"}
            return {"success": False, "message": f"Missing {required} method"}

        return {"success": True, "message": "Basic initialization successful"}

    except Exception as e:
        return {"success": False, "message": redact_text(str(e)), "traceback": redact_text(traceback.format_exc())}


def _check_ingestion_agent(agent):
    """Agent 1: RSS feeds must be configured."""
    rss_feeds = getattr(agent, 'RSS_FEEDS', None) or getattr(agent, 'rss_feeds', None)
    if rss_feeds and len(rss_feeds) > 0:
        return {"success": True, "message": f"Found {len(rss_feeds)} RSS feeds configured"}
    return {"success": False, "message": "No RSS feeds configured"}


def _check_content_understanding_agent(agent):
    """Agent 2: the LLM service must be wired up."""
    if hasattr(agent, 'llm'):
        return {"success": True, "message": f"LLM service initialized: {agent.llm.provider}"}
    return {"success": False, "message": "LLM service not initialized"}


def _check_simulation_engine(agent):
    """Walk the simulation engine end to end without DB or network calls."""
    try:
        from src.simulations.risk_calculations import RiskCalculator, RiskInputs

        calculator = RiskCalculator()
        inputs = RiskInputs(
            model_uncertainty=0.2,
            divergence_pct=2.5,
            volatility_regime="medium",
            liquidity_stress=0.3,
            regime_confidence=0.7,
            transaction_cost_ratio=0.2,
            market_impact_bps=6.0,
            correlation_breakdown=0.1,
        )
        risk_result = calculator.calculate(inputs)
        risk_score = risk_result.get("risk_score")
        if risk_score is None or not (0.0 <= risk_score <= 1.0):
            return {
                "success": False,
                "message": "Risk score out of bounds",
                "risk_result": risk_result,
            }

        # Validate predicted return normalization behavior
        class _PredictionStub:
            expected_return = {"mean": 0.02}

        expected_return_pct = agent._get_expected_return_pct(_PredictionStub())
        if abs(expected_return_pct - 2.0) > 0.001:
            return {
                "success": False,
                "message": "Expected return normalization failed",
                "expected_return_pct": expected_return_pct,
            }

        # Validate cost estimation and decision logic
        total_bps, breakdown = agent._estimate_costs_bps(
            price=150.0,
            volatility_regime="medium",
            predicted_direction="up",
            horizon="5d"
        )
        if total_bps <= 0 or not breakdown:
            return {
                "success": False,
                "message": "Cost estimation failed",
                "cost_breakdown": breakdown,
            }

        decision, constraint_info = agent._calculate_decision(
            predicted_direction="up",
            expected_return_pct=2.0,
            confidence=0.8,
            risk_score=0.4,
            cost_ratio=0.2,
        )
        if decision != "buy":
            return {
                "success": False,
                "message": f"Unexpected decision outcome: {decision}",
                "decision": decision,
                "constraint_info": constraint_info,
            }

        # Validate market snapshot handling with stubbed provider
        class _StaticMarketDataProvider:
            def get_live_price(self, ticker):
                return {
                    "symbol": ticker,
                    "price": 123.45,
                    "change_percent": 0.12,
                    "timestamp": datetime.now(UTC),
                }

        agent.market_data_provider = _StaticMarketDataProvider()
        snapshot = agent._get_market_snapshot("TEST")
        if not snapshot or snapshot.get("price") is None:
            return {
                "success": False,
                "message": "Market snapshot missing price",
                "snapshot": snapshot,
            }

        return {
            "success": True,
            "message": "Risk, market data, and decision checks passed",
            "risk_score": risk_score,
            "decision": decision,
        }
    except Exception as e:
        return {"success": False, "message": redact_text(str(e)), "traceback": redact_text(traceback.format_exc())}


# Agents whose health check is more than "does this method exist".
_CUSTOM_CHECKS = {
    "agent_1": _check_ingestion_agent,
    "agent_2": _check_content_understanding_agent,
    "simulation_engine": _check_simulation_engine,
}


def get_test_summary(test_results):
    """Generate summary of test results"""
    if not test_results:
        return dbc.Alert("No tests run yet. Click 'Test All Agents' or test individual agents.", color="info")

    total = len(test_results)
    passed = sum(1 for r in test_results.values() if r.get("success"))
    failed = total - passed

    return dbc.Card([
        dbc.CardBody([
            dbc.Row([
                dbc.Col([
                    html.Div([
                        html.Div(f"{passed}/{total}", className="metric-value text-success"),
                        html.P("Tests Passed", className="text-muted small mb-0")
                    ], className="text-center")
                ], width=3),
                dbc.Col([
                    html.Div([
                        html.Div(f"{failed}", className="metric-value text-danger"),
                        html.P("Tests Failed", className="text-muted small mb-0")
                    ], className="text-center")
                ], width=3),
                dbc.Col([
                    html.Div([
                        html.Div(f"{(passed/total*100):.0f}%", className="metric-value text-primary"),
                        html.P("Success Rate", className="text-muted small mb-0")
                    ], className="text-center")
                ], width=3),
                dbc.Col([
                    html.Div([
                        html.Div(icon("circle-check", "text-success") if failed == 0 else icon("triangle-alert", "text-warning"), className="metric-value"),
                        html.P("Overall Status", className="text-muted small mb-0")
                    ], className="text-center")
                ], width=3)
            ])
        ])
    ])


def format_test_result(success, message, details):
    """Format test result for display"""
    if success:
        note = details.get("message", "")
    else:
        note = "Open the details for the full error" if details.get("traceback") else ""
    return html.Div([
        icon_text("circle-check" if success else "circle-x", message,
                  "text-success" if success else "text-danger"),
        html.Span(note, className="text-muted") if note else None,
    ], className="agent-message")


def register_callbacks(app):
    """Register testing tab callbacks."""

    for agent_key in AGENT_TESTS.keys():
        @app.callback(
            [
                Output(f"result-{agent_key}", "children"),
                Output(f"badge-{agent_key}", "children"),
                Output(f"badge-{agent_key}", "color"),
                Output(f"btn-details-{agent_key}", "disabled"),
                Output("store-test-results", "data", allow_duplicate=True),
            ],
            Input(f"btn-test-{agent_key}", "n_clicks"),
            State("store-test-results", "data"),
            prevent_initial_call=True,
        )
        def _test_single_agent(n_clicks, test_results, _key=agent_key):
            if not n_clicks:
                return dash.no_update
            success, message, details = test_agent(_key)
            test_results = test_results or {}
            test_results[_key] = {
                "success": success,
                "message": message,
                "details": details,
                "timestamp": datetime.now().isoformat(),
            }
            result_display = format_test_result(success, message, details)
            badge_text = "Pass" if success else "Fail"
            badge_color = "success" if success else "danger"
            details_disabled = not bool(details.get("traceback"))
            return result_display, badge_text, badge_color, details_disabled, test_results

    @app.callback(
        [
            Output("store-test-results", "data", allow_duplicate=True),
            Output("test-summary", "children"),
        ],
        Input("btn-test-all", "n_clicks"),
        prevent_initial_call=True,
    )
    def _test_all_agents(n_clicks):
        if not n_clicks:
            return dash.no_update
        test_results = {}
        for k in AGENT_TESTS.keys():
            success, message, details = test_agent(k)
            test_results[k] = {
                "success": success,
                "message": message,
                "details": details,
                "timestamp": datetime.now().isoformat(),
            }
        return test_results, get_test_summary(test_results)

    @app.callback(
        Output("test-summary", "children", allow_duplicate=True),
        Input("store-test-results", "data"),
        prevent_initial_call=True,
    )
    def _update_test_summary(test_results):
        return get_test_summary(test_results)

    @app.callback(
        Output("store-test-results", "data", allow_duplicate=True),
        Input("btn-reset-tests", "n_clicks"),
        prevent_initial_call=True,
    )
    def _reset_tests(n_clicks):
        if not n_clicks:
            return dash.no_update
        return {}

    for agent_key in AGENT_TESTS.keys():
        @app.callback(
            [
                Output(f"badge-{agent_key}", "children", allow_duplicate=True),
                Output(f"badge-{agent_key}", "color", allow_duplicate=True),
                Output(f"result-{agent_key}", "children", allow_duplicate=True),
                Output(f"btn-details-{agent_key}", "disabled", allow_duplicate=True),
            ],
            Input("store-test-results", "data"),
            prevent_initial_call=True,
        )
        def _update_agent_status_from_store(test_results, _key=agent_key):
            if not test_results or _key not in test_results:
                return "", "secondary", "", True
            r = test_results[_key]
            success = r.get("success", False)
            message = r.get("message", "")
            details = r.get("details", {})
            badge_text = "Pass" if success else "Fail"
            badge_color = "success" if success else "danger"
            result_display = format_test_result(success, message, details)
            details_disabled = not bool(details.get("traceback"))
            return badge_text, badge_color, result_display, details_disabled

    for agent_key in AGENT_TESTS.keys():
        @app.callback(
            [
                Output("error-modal", "is_open", allow_duplicate=True),
                Output("error-detail-content", "children", allow_duplicate=True),
            ],
            Input(f"btn-details-{agent_key}", "n_clicks"),
            State("store-test-results", "data"),
            prevent_initial_call=True,
        )
        def _show_error_details(n_clicks, test_results, _key=agent_key):
            if not n_clicks or not test_results or _key not in test_results:
                return False, ""
            r = test_results[_key]
            details = r.get("details", {})
            meta = AGENT_TESTS[_key]
            parts = [
                html.H5(f"Agent {meta['id']}: {meta['name']}"),
                html.Hr(),
                html.H6("Error Message:"),
                html.Pre(r.get("message", "No message"), className="bg-dark p-3 text-light"),
                html.H6("Details:", className="mt-3"),
                html.Pre(details.get("error", "No details"), className="bg-dark p-3 text-light"),
            ]
            if details.get("traceback"):
                parts.append(html.H6("Traceback:", className="mt-3"))
                parts.append(html.Pre(details.get("traceback", ""), className="bg-dark p-3 text-light", style={"fontSize": "11px"}))
            content = html.Div(parts)
            return True, content

    @app.callback(
        Output("error-modal", "is_open", allow_duplicate=True),
        Input("close-error-modal", "n_clicks"),
        prevent_initial_call=True,
    )
    def _close_error_modal(n_clicks):
        return False
