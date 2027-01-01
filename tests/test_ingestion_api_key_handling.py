from unittest.mock import Mock

from src.agents.ingestion_agent import IngestionAgent


def test_fetch_news_api_skips_placeholder_key_without_request():
    agent = IngestionAgent(db=Mock())
    agent.session.get = Mock()

    saved = agent.fetch_news_api("your_news_api_key_here")

    assert saved == 0
    agent.session.get.assert_not_called()


def test_news_api_key_is_sent_in_header_only():
    agent = IngestionAgent(db=Mock())
    agent.session.get = Mock()
    agent.session.get.return_value.json.return_value = {"articles": []}
    key = "fixture value"

    assert agent.fetch_news_api(key) == 0

    kwargs = agent.session.get.call_args.kwargs
    assert key not in kwargs["params"].values()
    assert kwargs["headers"]["X-Api-Key"] == key
    assert kwargs["allow_redirects"] is False
