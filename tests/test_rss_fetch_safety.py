import httpx
import pytest

from src.agents import ingestion_agent


@pytest.fixture
def rss_transport(monkeypatch):
    client = httpx.Client

    def install(handle):
        monkeypatch.setattr(ingestion_agent.httpx, "Client", lambda **kwargs: client(
            transport=httpx.MockTransport(handle), **kwargs,
        ))

    return install


def test_rss_same_host_redirect_preserves_relative_links(rss_transport):
    def handle(request):
        if request.url.path == "/feed":
            return httpx.Response(302, headers={"Location": "/news/feed.xml"})
        return httpx.Response(
            200, headers={"Content-Type": "application/rss+xml"},
            stream=httpx.ByteStream(
                b"<rss version='2.0'><channel><item><title>Article</title>"
                b"<link>article.html</link></item></channel></rss>"
            ),
        )

    rss_transport(handle)
    feed = ingestion_agent._fetch_feed("https://feeds.example/feed")
    assert feed.entries[0].link == "https://feeds.example/news/article.html"


def test_rss_rejects_redirect_outside_the_feed_origin(rss_transport):
    requests = []

    def handle(request):
        requests.append(request.url.host)
        return httpx.Response(302, headers={"Location": "https://different.example/feed"})

    rss_transport(handle)
    with pytest.raises(ValueError, match="different origin"):
        ingestion_agent._fetch_feed("https://feeds.example/feed")
    assert requests == ["feeds.example"]


def test_rss_caps_bytes_before_parsing(rss_transport, monkeypatch):
    rss_transport(lambda request: httpx.Response(200, stream=httpx.ByteStream(b"0123456789")))
    monkeypatch.setattr(ingestion_agent, "MAX_FEED_BYTES", 8)

    with pytest.raises(ValueError, match="size limit"):
        ingestion_agent._fetch_feed("https://feeds.example/feed")
