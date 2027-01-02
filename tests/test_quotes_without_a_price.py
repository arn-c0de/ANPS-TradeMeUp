"""Answers of the providers that hold no result must not be stored as one."""

import sys
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

from src.services.llm_service import LLMService, is_provider_failure
from src.services.market_data import MarketDataProvider
from src.simulations.trading_simulator import TradingSimulationEngine

NO_PRICE = {"trailingPegRatio": None}


@pytest.fixture
def provider(monkeypatch):
    """A provider whose answers are taken from ``answers``, one per request."""
    answers = []
    monkeypatch.setattr(sys.modules[MarketDataProvider.__module__], "yf",
                        SimpleNamespace(Ticker=lambda symbol: SimpleNamespace(info=answers.pop(0))))
    result = MarketDataProvider()
    result.answers = answers
    return result


def test_the_last_quote_survives_an_answer_without_a_price(provider):
    provider.answers += [{"currentPrice": 100.0}, NO_PRICE]
    assert provider.get_live_price("ACME")["price"] == 100.0
    provider.cache["ACME"]["timestamp"] -= timedelta(seconds=provider.cache_timeout + 1)
    assert provider.get_live_price("ACME")["price"] == 100.0
    assert provider.answers == []  # it did ask


@pytest.mark.parametrize("info, price", [
    ({"currentPrice": None, "regularMarketPrice": 5.0}, 5.0), ({"currentPrice": 0, "regularMarketPrice": 5.0}, 5.0),
    ({"currentPrice": float("nan")}, None), (NO_PRICE, None),
])
def test_price_is_the_first_usable_one(provider, info, price):
    provider.answers.append(info)
    quote = provider.get_live_price("ACME")
    assert (quote and quote["price"]) == price


def test_a_stored_trade_survives_an_answer_without_a_price(provider, monkeypatch):
    provider.answers.append(NO_PRICE)
    engine = TradingSimulationEngine(market_data_provider=provider)
    monkeypatch.setattr(engine, "_resolve_actual_return", lambda *args: (None, None))
    monkeypatch.setattr(engine, "_get_latest_regime", lambda db: None)
    stored = SimpleNamespace(decision="buy", position_value_usd=1000.0, stop_loss_price=95.0, expected_return_pct=2.0,
                             actual_return_pct=None, divergence_pct=None, simulation_id="s")
    prediction = SimpleNamespace(prediction_id="p", entity_id="ACME", horizon="5d", confidence=0.7,
                                 calibrated_confidence=None, direction_probabilities={"up": 1.0},
                                 expected_return={"mean": 2.0, "is_percentage": True})
    result = engine.simulate_prediction(None, prediction, SimpleNamespace(entity_id="ACME"), existing=stored)
    assert (result.decision, result.position_value_usd, result.stop_loss_price) == ("buy", 1000.0, 95.0)


@pytest.mark.parametrize("status, outage", [(400, False), (401, True), (404, True), (429, True), (500, True)])
def test_a_missing_model_is_a_failure_of_the_provider(status, outage):
    response = requests.Response()
    response.status_code = status
    error = requests.HTTPError("refused", response=response)
    assert is_provider_failure(error) is outage


def test_a_redirect_is_no_reply_to_an_article(monkeypatch):
    service = LLMService.__new__(LLMService)
    service.ollama_base_url, service.model = "http://localhost:11434", "m"
    reply = requests.Response()
    reply.status_code = 307
    reply.headers["Location"] = "https://provider.test/new-path"
    reply.raw = Mock()
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.test:3128")
    monkeypatch.setenv("ALL_PROXY", "http://proxy.test:3128")
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.delenv("no_proxy", raising=False)
    sent = Mock(return_value=reply)
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", sent)

    with pytest.raises(requests.RequestException) as caught:
        service._generate_ollama("p", None, 0.1, 10)

    assert is_provider_failure(caught.value) and not isinstance(caught.value, ValueError)
    sent.assert_called_once()
    request = sent.call_args.args[0]
    assert request.url == "http://localhost:11434/api/generate"
    assert not requests.utils.select_proxy(request.url, sent.call_args.kwargs["proxies"])
    reply.raw.stream.assert_not_called()
    reply.raw.read.assert_not_called()
    reply.raw.close.assert_called_once()
