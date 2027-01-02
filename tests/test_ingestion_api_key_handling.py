from unittest.mock import MagicMock, Mock

from src.agents import ingestion_agent
from src.agents.ingestion_agent import IngestionAgent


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
