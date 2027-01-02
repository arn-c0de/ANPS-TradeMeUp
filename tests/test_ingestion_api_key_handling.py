import json
from unittest.mock import MagicMock, Mock

import requests

from src.agents import ingestion_agent
from src.agents.ingestion_agent import IngestionAgent
from src.utils.news_timing import PUBLICATION_PRECISION


def test_fetch_news_api_skips_placeholder_key_without_request():
    agent = IngestionAgent(db=Mock())
    agent.session.get = Mock()

    saved = agent.fetch_news_api("your_news_api_key_here")

    assert saved == 0
    agent.session.get.assert_not_called()


def test_news_api_key_is_sent_in_header_only():
    agent = IngestionAgent(db=Mock())
    agent.session.get = MagicMock()
    response = agent.session.get.return_value.__enter__.return_value
    response.status_code = 200
    response.iter_content.return_value = [b'{"articles": []}']
    key = "fixture value"

    assert agent.fetch_news_api(key) == 0

    kwargs = agent.session.get.call_args.kwargs
    assert key not in kwargs["params"].values()
    assert kwargs["headers"]["X-Api-Key"] == key
    assert kwargs["allow_redirects"] is False
    assert kwargs["stream"] is True


def test_news_api_distinguishes_source_time_from_fallback():
    agent = IngestionAgent(db=Mock())
    agent.session.get = MagicMock()
    response = agent.session.get.return_value.__enter__.return_value
    response.status_code = 200
    entries = [
        {"title": f"Report {number}", "url": f"https://example.com/{number}", "publishedAt": moment}
        for number, moment in enumerate(["2026-03-02T15:00:00-05:00", "2026-03-02", "invalid"])
    ]
    response.iter_content.return_value = [json.dumps({"articles": entries}).encode()]
    agent._save_articles = Mock(return_value=3)

    assert agent.fetch_news_api("fixture-key") == 3
    saved = agent._save_articles.call_args.args[0]
    assert [article.metadata[PUBLICATION_PRECISION] for article in saved] == ["timestamp", "date", "observed"]


def test_oversized_news_api_response_is_closed_before_saving(monkeypatch):
    agent = IngestionAgent(db=Mock())
    agent._save_articles = Mock()
    agent.session.get = MagicMock()
    request_result = agent.session.get.return_value
    response = request_result.__enter__.return_value
    response.status_code = 200
    response.iter_content.return_value = iter([b'{"articles":', b'[]}', b' '])
    monkeypatch.setattr(ingestion_agent, "MAX_NEWS_API_BYTES", 13)

    assert agent.fetch_news_api("fixture-key") == 0
    agent._save_articles.assert_not_called()
    request_result.__exit__.assert_called_once()
    assert next(response.iter_content.return_value) == b' '


def test_news_api_closes_redirect_without_reading_or_forwarding(monkeypatch):
    response = requests.Response()
    response.status_code = 307
    response.headers["Location"] = "https://redirect.test/news"
    response.raw = Mock()
    send = Mock(return_value=response)
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    agent = IngestionAgent(db=Mock())
    agent._save_articles = Mock()

    assert agent.fetch_news_api("synthetic-key") == 0

    send.assert_called_once()
    sent = send.call_args.args[0]
    assert sent.url.startswith("https://newsapi.org/v2/everything?")
    assert sent.headers["X-Api-Key"] == "synthetic-key"
    response.raw.read.assert_not_called()
    response.raw.stream.assert_not_called()
    response.raw.close.assert_called_once()
    agent._save_articles.assert_not_called()
