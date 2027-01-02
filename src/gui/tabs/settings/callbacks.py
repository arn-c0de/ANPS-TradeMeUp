"""Settings tab: callbacks."""

import dash
import dash_bootstrap_components as dbc
from dash import Input, Output, State, html
from sqlalchemy import delete
from sqlalchemy.orm import Session

from src.gui.utils.ticks import tab_opened
from src.models.database import engine as _engine
from src.models.entities import Entity, EntityRelationship
from src.models.news_fingerprint import NewsFingerprint
from src.models.predictions import Prediction
from src.models.raw_news import RawNews
from src.services.news_records import delete_news
from src.utils.activity_logger import activity_logger

from .deletion import _delete_predictions, _parse_day, _range_cutoff
from .env_file import (
    _current_settings,
    _env_bool,
    _save_settings,
    _validate_model_name,
    _validate_provider,
)
from .layout import LLM_MODELS


def register_environment_callbacks(app) -> None:
    @app.callback(
        Output("settings-llm-provider", "value"),
        tab_opened("settings"),
        prevent_initial_call=True,
    )
    def _load_current_llm_provider(_opened):
        return _current_settings().llm_provider

    @app.callback(
        [
            Output("settings-llm-model", "options"),
            Output("settings-llm-model", "value"),
            Output("llm-provider-settings", "children"),
            Output("llm-cost-info", "children"),
        ],
        Input("settings-llm-provider", "value"),
        prevent_initial_call=True,  # the provider is set when the tab is opened
    )
    def _update_llm_model_options(provider):
        if not provider:
            return [], None, html.Div(), ""
        current_model = getattr(_current_settings(), f"{provider}_model", None)
        models = list(LLM_MODELS.get(provider, []))
        if current_model and current_model not in [model["value"] for model in models]:
            # Otherwise the field is empty, and saving would replace the model in use
            models.insert(0, {"label": f"{current_model} (in use)", "value": current_model})
        default_model = current_model or (models[0]["value"] if models else None)
        if provider == "ollama":
            provider_settings = html.Div([html.Small("API URL is configured in .env file", className="text-muted")])
            cost_info = html.Div([
                html.Strong("Local Ollama:"),
                html.Ul([
                    html.Li("Free (no API costs)"),
                    html.Li("~30-60s per article"),
                    html.Li("Requires local GPU (8GB+ VRAM recommended)"),
                ]),
            ])
        elif provider == "openai":
            provider_settings = html.Div([html.Small("API key in .env (OPENAI_API_KEY)", className="text-muted")])
            cost_info = html.Div([
                html.Strong("OpenAI Costs (GPT-4o-mini):"),
                html.Ul([
                    html.Li("~$0.0005 per article"),
                    html.Li("~5-10s per article"),
                    html.Li("No hardware required"),
                ]),
            ])
        elif provider == "anthropic":
            provider_settings = html.Div([html.Small("API key in .env (ANTHROPIC_API_KEY)", className="text-muted")])
            cost_info = html.Div([
                html.Strong("Anthropic:"),
                html.Ul([
                    html.Li("Paid per token: Haiku costs least, Opus most"),
                    html.Li("No hardware required"),
                ]),
            ])
        else:
            provider_settings = html.Div()
            cost_info = ""
        return models, default_model, provider_settings, cost_info

    @app.callback(
        Output("llm-settings-save-status", "children"),
        Input("btn-save-llm-settings", "n_clicks"),
        [State("settings-llm-provider", "value"), State("settings-llm-model", "value")],
        prevent_initial_call=True,
    )
    def _save_llm_settings(n_clicks, provider, model):
        if not n_clicks:
            return ""
        try:
            provider = _validate_provider(provider)
            model = _validate_model_name(model)
        except ValueError as e:
            return dbc.Alert(str(e), color="danger", dismissable=True)
        return _save_settings({"LLM_PROVIDER": provider, f"{provider.upper()}_MODEL": model},
                              f"Provider: {provider}, model: {model}.")

    @app.callback(
        [
            Output("settings-interval", "value"),
            Output("settings-enable-fact-checking", "value"),
            Output("settings-enable-calibration", "value"),
            Output("settings-enable-meta-strategy", "value"),
            Output("settings-enable-scenarios", "value"),
        ],
        tab_opened("settings"),
        prevent_initial_call=True,
    )
    def _load_pipeline_phase_settings(_opened):
        current = _current_settings()
        return (current.pipeline_interval_minutes, current.enable_fact_checking, current.enable_calibration,
                current.enable_meta_strategy, current.enable_scenarios)

    @app.callback(
        Output("settings-save-status", "children"),
        Input("btn-save-settings", "n_clicks"),
        [
            State("settings-interval", "value"),
            State("settings-enable-fact-checking", "value"),
            State("settings-enable-calibration", "value"),
            State("settings-enable-meta-strategy", "value"),
            State("settings-enable-scenarios", "value"),
        ],
        prevent_initial_call=True,
    )
    def _save_pipeline_settings(n_clicks, interval, enable_fact_checking, enable_calibration, enable_meta_strategy, enable_scenarios):
        if not n_clicks:
            return ""
        try:
            minutes = min(60, max(1, int(interval or 5)))
        except (OverflowError, TypeError, ValueError):
            return dbc.Alert("The interval is not a number.", color="danger", dismissable=True)
        return _save_settings({
            "PIPELINE_INTERVAL_MINUTES": str(minutes),
            "ENABLE_FACT_CHECKING": _env_bool(enable_fact_checking),
            "ENABLE_CALIBRATION": _env_bool(enable_calibration),
            "ENABLE_META_STRATEGY": _env_bool(enable_meta_strategy),
            "ENABLE_SCENARIOS": _env_bool(enable_scenarios),
        }, f"Interval: {minutes} min.")

    @app.callback(
        Output("tabs", "active_tab", allow_duplicate=True),
        Input("btn-open-settings", "n_clicks"),
        prevent_initial_call=True,
    )
    def _open_settings(n_clicks):
        if n_clicks:
            return "settings"
        return dash.no_update


def register_deletion_callbacks(app) -> None:
    @app.callback(
        Output("settings-news-custom-dates", "disabled"),
        Input("settings-news-timerange", "value"),
        prevent_initial_call=True,
    )
    def _toggle_custom_dates(timerange):
        return timerange != "custom"

    @app.callback(
        [Output("confirm-modal", "is_open"), Output("confirm-modal-body", "children"), Output("delete-action-store", "data")],
        [
            Input("btn-clear-news", "n_clicks"),
            Input("btn-clear-predictions", "n_clicks"),
            Input("btn-clear-all", "n_clicks"),
            Input("btn-confirm-cancel", "n_clicks"),
            Input("btn-confirm-delete", "n_clicks"),
        ],
        [
            State("settings-news-timerange", "value"),
            State("settings-news-custom-dates", "start_date"),
            State("settings-news-custom-dates", "end_date"),
            State("settings-pred-timerange", "value"),
            State("delete-action-store", "data"),
            State("confirm-modal", "is_open"),
        ],
        prevent_initial_call=True,
    )
    def _handle_delete_confirmation(clear_news, clear_pred, clear_all, cancel, confirm, news_range, custom_start, custom_end, pred_range, action_store, modal_open):
        ctx = dash.callback_context
        if not ctx.triggered:
            return dash.no_update
        bid = ctx.triggered[0]["prop_id"].split(".")[0]
        if bid == "btn-clear-news":
            timerange_text = {"all": "ALL NEWS ARTICLES", "1d": "news from last 24 hours", "7d": "last 7 days", "30d": "last 30 days", "90d": "last 90 days", "custom": f"news from {custom_start} to {custom_end}"}.get(news_range, "selected news")
            return True, html.Div([
                html.H5("Delete News Articles", className="text-danger mb-3"),
                html.P(f"You are about to delete: {timerange_text}"),
                html.P("Deleted articles are not fetched again. Only clearing the entire database resets this."),
                html.P("This action cannot be undone!", className="fw-bold text-warning"),
            ]), {"action": "clear_news", "params": {"range": news_range, "start": custom_start, "end": custom_end}}
        if bid == "btn-clear-predictions":
            timerange_text = {"all": "ALL PREDICTIONS", "1d": "last 24 hours", "7d": "last 7 days", "30d": "last 30 days"}.get(pred_range, "selected")
            return True, html.Div([
                html.H5("Delete Predictions", className="text-danger mb-3"),
                html.P(f"You are about to delete: {timerange_text}"),
                html.P("This action cannot be undone!", className="fw-bold text-warning"),
            ]), {"action": "clear_predictions", "params": {"range": pred_range}}
        if bid == "btn-clear-all":
            return True, html.Div([
                html.H5("NUCLEAR OPTION", className="text-danger mb-3"),
                html.P("Delete all news and everything derived from them:", className="fw-bold"),
                html.Ul([html.Li("All news"), html.Li("All predictions"), html.Li("All entities/mappings"), html.Li("All impact/quality data")]),
                html.P("Your portfolio, chart drawings and backtest results are kept."),
                html.P("THIS ACTION CANNOT BE UNDONE!", className="fw-bold text-danger fs-5"),
            ]), {"action": "clear_all", "params": {}}
        if bid == "btn-confirm-cancel":
            return False, "", {"action": None, "params": None}
        if bid == "btn-confirm-delete":
            return False, "", action_store
        return dash.no_update

    @app.callback(
        [Output("news-clear-status", "children"), Output("pred-clear-status", "children"), Output("all-clear-status", "children")],
        Input("btn-confirm-delete", "n_clicks"),
        State("delete-action-store", "data"),
        prevent_initial_call=True,
    )
    def _execute_delete_action(n_clicks, action_data):
        if not n_clicks or not action_data or not action_data.get("action"):
            return dash.no_update
        action = action_data["action"]
        params = action_data.get("params", {})
        news_msg = pred_msg = all_msg = dash.no_update
        try:
            with Session(_engine) as db:
                if action == "clear_news":
                    time_range = params.get("range")
                    cutoff_date = _range_cutoff(time_range)
                    if time_range == "all":
                        count_raw, _ = delete_news(db)
                    elif time_range == "custom" and params.get("start"):
                        conditions = [RawNews.created_at >= _parse_day(params["start"])]
                        if params.get("end"):
                            conditions.append(RawNews.created_at < _parse_day(params["end"], end_of_day=True))
                        count_raw, _ = delete_news(db, *conditions)
                    elif cutoff_date:
                        count_raw, _ = delete_news(db, RawNews.created_at >= cutoff_date)
                    else:
                        count_raw = 0
                    db.commit()
                    # The processed rows are the analysis of the same articles
                    activity_logger.log_activity(f"Deleted {count_raw} news articles", "INFO")
                    news_msg = dbc.Alert(f"Successfully deleted {count_raw} news articles", color="success", dismissable=True)
                elif action == "clear_predictions":
                    time_range = params.get("range")
                    cutoff_date = _range_cutoff(time_range)
                    if time_range == "all":
                        count = _delete_predictions(db)
                    elif cutoff_date:
                        count = _delete_predictions(db, Prediction.created_at >= cutoff_date)
                    else:
                        count = 0
                    db.commit()
                    activity_logger.log_activity(f"Deleted {count} predictions", "INFO")
                    pred_msg = dbc.Alert(f"Successfully deleted {count} predictions", color="success", dismissable=True)
                elif action == "clear_all":
                    _delete_predictions(db)
                    delete_news(db)
                    db.execute(delete(NewsFingerprint))
                    db.execute(delete(EntityRelationship))
                    db.execute(delete(Entity))
                    db.commit()
                    activity_logger.log_activity("DATABASE CLEARED - All news and their analysis deleted", "WARNING")
                    all_msg = dbc.Alert("All news and everything derived from them has been deleted. Your portfolio is kept.", color="danger", dismissable=True)
            return news_msg, pred_msg, all_msg
        except Exception as e:
            activity_logger.log_activity(f"Error deleting data ({type(e).__name__})", "ERROR")
            err = dbc.Alert("Delete failed. Check the system logs.", color="danger", dismissable=True)
            if action == "clear_news":
                return err, dash.no_update, dash.no_update
            if action == "clear_predictions":
                return dash.no_update, err, dash.no_update
            return dash.no_update, dash.no_update, err
