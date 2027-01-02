import socket
from types import SimpleNamespace

import httpx
import pytest

from src.agents import ingestion_agent


@pytest.fixture
def rss_transport(monkeypatch):
    client = httpx.Client
    # Only for this module: patched in `socket` itself, it also sent the database
    # connections of other threads to this address, where they waited for minutes
    monkeypatch.setattr(ingestion_agent, "socket", SimpleNamespace(
        SOCK_STREAM=socket.SOCK_STREAM,
        getaddrinfo=lambda *_a, **_kw: [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 443))],
    ))

    def install(handle):
        monkeypatch.setattr(ingestion_agent.httpx, "Client", lambda **kwargs: client(
            transport=httpx.MockTransport(handle), **kwargs,
        ))

    return install


def test_rss_same_host_redirect_preserves_relative_links(rss_transport):
    def handle(request):
        assert request.url.host == "93.184.216.34"
        assert request.headers["host"] == "feeds.example"
        assert request.extensions["sni_hostname"] == "feeds.example"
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
        requests.append(request.headers["host"])
        return httpx.Response(302, headers={"Location": "https://different.example/feed"})

    rss_transport(handle)
    with pytest.raises(ValueError, match="different origin"):
        ingestion_agent._fetch_feed("https://feeds.example/feed")
    assert requests == ["feeds.example"]


@pytest.mark.parametrize(("family", "address"), [
    (socket.AF_INET, "127.0.0.1"),
    (socket.AF_INET, "10.0.0.2"),
    (socket.AF_INET, "169.254.169.254"),
    (socket.AF_INET6, "::ffff:127.0.0.1"),
])
def test_rss_rejects_nonpublic_dns_answers(rss_transport, monkeypatch, family, address):
    resolve = ingestion_agent.socket.getaddrinfo
    monkeypatch.setattr(ingestion_agent.socket, "getaddrinfo", lambda *a, **kw: [
        *resolve(*a, **kw), (family, socket.SOCK_STREAM, 0, "", (address, 443)),
    ])
    rss_transport(lambda request: pytest.fail("RSS must reject the entire DNS answer before connecting"))

    with pytest.raises(ValueError, match="public addresses"):
        ingestion_agent._fetch_feed("https://feeds.example/feed")


def test_rss_caps_bytes_before_parsing(rss_transport, monkeypatch):
    rss_transport(lambda request: httpx.Response(200, stream=httpx.ByteStream(b"0123456789")))
    monkeypatch.setattr(ingestion_agent, "MAX_FEED_BYTES", 8)

    with pytest.raises(ValueError, match="size limit"):
        ingestion_agent._fetch_feed("https://feeds.example/feed")


@pytest.mark.parametrize(("response", "reason"), [
    (httpx.Response(404), "HTTP 404"),
    (httpx.Response(301, headers={"Location": "https://moved.example/"}),
     "RSS feed redirected to a different origin"),
])
def test_the_log_names_the_reason_of_a_failure_but_not_the_url(rss_transport, caplog, response, reason):
    rss_transport(lambda request: response)
    agent = ingestion_agent.IngestionAgent(db=None)
    assert agent._parse_rss_feed("https://feeds.example/?key=secret", "Example") == []
    assert f"Example ({reason})" in caplog.text
    assert "secret" not in caplog.text
