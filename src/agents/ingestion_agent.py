"""Agent 1: Feed & Data Ingestion Agent - Fetches news from RSS feeds and APIs."""
import json
import logging
import socket
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from ipaddress import IPv6Address, ip_address
from pathlib import Path
from time import monotonic, sleep
from urllib.parse import urlsplit

import feedparser
import httpx
import requests
from bs4 import BeautifulSoup
from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from src.config.settings import VERSION
from src.models.database import utc_now
from src.models.news_fingerprint import NewsFingerprint
from src.models.predictions import Prediction
from src.models.raw_news import RawNews
from src.services.news_records import delete_news_analysis
from src.utils.activity_logger import activity_logger
from src.utils.http_json import read_json_object, reject_redirect
from src.utils.news_identity import (
    DUPLICATE_WINDOW,
    StoryText,
    content_fingerprint,
    url_fingerprint,
)
from src.utils.news_timing import OBSERVED, PUBLICATION_PRECISION, publication_precision
from src.utils.urls import public_web_link

logger = logging.getLogger(__name__)
# RSS hosts contacted at the same time
MAX_PARALLEL_HOSTS = 6
MAX_FEED_BYTES = 4 * 1024 * 1024
MAX_NEWS_API_BYTES = 4 * 1024 * 1024
NEWS_API_TIMEOUT = 30
NEWS_API_PAGE_SIZE = 50
MAX_FEED_REDIRECTS = 3
ARTICLE_LOOKUP_BATCH_SIZE = 500
FEED_TIMEOUT_SECONDS = 15
# Live blogs change all day; each further version would cost another analysis
MAX_ARTICLE_REVISIONS = 3
USER_AGENT = f"ANPS-TradeMeUp/{VERSION} (Educational Research)"

PLACEHOLDER_API_KEYS = {
    "your_news_api_key_here",
    "your_alpha_vantage_key_here",
    "changeme",
}


def _feed_url(url: str) -> httpx.URL:
    if not public_web_link(url):
        raise ValueError("Invalid RSS feed URL")
    parsed = httpx.URL(url)
    if not parsed.host:
        raise ValueError("RSS feed URL has no host")
    return parsed


def _feed_addresses(url: httpx.URL) -> list[str]:
    port = url.port or (443 if url.scheme == "https" else 80)
    addresses = []
    for _, _, _, _, address in socket.getaddrinfo(
        url.raw_host.decode("ascii"), port, type=socket.SOCK_STREAM,
    ):
        ip = ip_address(address[0])
        if isinstance(ip, IPv6Address):
            ip = ip.ipv4_mapped or ip
        if (
            not ip.is_global or ip.is_multicast or ip.is_reserved
            or isinstance(ip, IPv6Address) and (ip.sixtofour or ip.teredo or ip.scope_id)
        ):
            raise ValueError("RSS feed must resolve to public addresses")
        addresses.append(str(ip))
    return list(dict.fromkeys(addresses))


@contextmanager
def _stream_feed(client: httpx.Client, url: httpx.URL, deadline: float):
    # Connect to the checked address, keeping the original HTTP Host and TLS name.
    # Following a redirect repeats validation before opening the next connection.
    for address in _feed_addresses(url):
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError("RSS request timed out")
        request = client.build_request(
            "GET", url.copy_with(host=address), timeout=min(remaining, 5),
            headers={"Host": url.netloc.decode("ascii")},
            extensions={"sni_hostname": url.raw_host.decode("ascii")},
        )
        try:
            response = client.send(request, stream=True)
        except (httpx.ConnectError, httpx.ConnectTimeout):
            continue
        with closing(response):
            yield response
        return
    raise ConnectionError("Could not connect to a public RSS address")


def _failure_reason(error: Exception) -> str:
    """Why a feed failed, without the URL: it can contain credentials."""
    if isinstance(error, httpx.HTTPStatusError):
        return f"HTTP {error.response.status_code}"
    # Plain ValueErrors are raised by this module, with a fixed text
    return str(error) if type(error) is ValueError else type(error).__name__


def _fetch_feed(feed_url: str):
    """Fetch bounded RSS content without following redirects to another origin."""
    url = _feed_url(feed_url)
    deadline = monotonic() + FEED_TIMEOUT_SECONDS
    headers = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity"}
    with httpx.Client(headers=headers, follow_redirects=False, trust_env=False) as client:
        for _ in range(MAX_FEED_REDIRECTS + 1):
            with _stream_feed(client, url, deadline) as response:
                if response.has_redirect_location:
                    target = _feed_url(str(url.join(response.headers["location"])))
                    # Permit an upgrade from the default HTTP port to HTTPS on the same host.
                    upgrade = url.scheme == "http" and target.scheme == "https" and url.port is target.port is None
                    if target.host != url.host or (
                        (target.scheme, target.port) != (url.scheme, url.port) and not upgrade
                    ):
                        raise ValueError("RSS feed redirected to a different origin")
                    url = target
                    continue
                response.raise_for_status()
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise ValueError("RSS feed returned an unsupported content encoding")
                body = bytearray()
                for chunk in response.iter_raw():
                    if monotonic() >= deadline:
                        raise TimeoutError("RSS response timed out")
                    if len(body) + len(chunk) > MAX_FEED_BYTES:
                        raise ValueError("RSS response exceeded the size limit")
                    body.extend(chunk)
                return feedparser.parse(bytes(body), response_headers={
                    "content-location": str(url),
                    "content-type": response.headers.get("content-type", ""),
                })
    raise ValueError("RSS feed exceeded the redirect limit")


def _publication_time(stated: datetime | None) -> datetime:
    """Publication time in UTC; now if it is unknown or lies in the future.

    An article dated ahead would count as the newest one until that day.
    """
    now = utc_now()
    if stated is None:
        return now
    return min(stated if stated.tzinfo else stated.replace(tzinfo=UTC), now)


@dataclass
class NewsArticle:
    """Data class for a news article."""
    source: str
    title: str
    full_text: str
    url: str
    published_at: datetime
    author: str | None = None
    language: str = "en"
    metadata: dict | None = None


class IngestionAgent:
    """
    Agent 1: Feed & Data Ingestion Agent

    Responsibilities:
    - Fetch news from RSS feeds
    - Fetch news from APIs
    - Rate limiting and politeness
    - Store raw articles in database
    """

    def __init__(self, db: Session, rate_limit_delay: float = 0.5, feeds_config: str | None = None):
        """
        Initialize the ingestion agent.

        Args:
            db: Database session
            rate_limit_delay: Delay between requests in seconds
            feeds_config: Path to RSS feeds JSON config file
        """
        self.db = db
        self.rate_limit_delay = rate_limit_delay
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT})

        # Load RSS feeds from JSON config
        self.RSS_FEEDS = self._load_rss_feeds(feeds_config)

    def _load_rss_feeds(self, config_path: str | None = None) -> list[dict]:
        """Load RSS feeds from JSON configuration file."""
        if config_path is None:
            # Default path
            project_root = Path(__file__).parent.parent.parent
            config_path = project_root / "config" / "rss_feeds.json"
        else:
            config_path = Path(config_path)

        try:
            if config_path.exists():
                with open(config_path, encoding='utf-8') as f:
                    config = json.load(f)
                    # Filter only enabled feeds
                    feeds = [feed for feed in config.get('feeds', []) if feed.get('enabled', True)]
                    logger.info(f"Loaded {len(feeds)} RSS feeds from {config_path}")
                    return feeds
            else:
                logger.warning(f"RSS feeds config not found at {config_path}, using defaults")
                return self._get_default_feeds()
        except Exception as e:
            logger.error(f"Error loading RSS feeds config: {e}, using defaults")
            return self._get_default_feeds()

    def _get_default_feeds(self) -> list[dict]:
        """Get default RSS feeds if config file is not available."""
        return [
            {
                "name": "CNBC Top News",
                "url": "https://www.cnbc.com/id/100003114/device/rss/rss.html",
                "category": "finance",
                "enabled": True
            },
            {
                "name": "MarketWatch",
                "url": "https://feeds.content.dowjones.io/public/rss/mw_topstories",
                "category": "markets",
                "enabled": True
            }
        ]

    def _parse_rss_feed(self, feed_url: str, source_name: str) -> list[NewsArticle]:
        """
        Parse RSS feed and extract articles.

        Args:
            feed_url: URL of the RSS feed
            source_name: Name of the news source

        Returns:
            List of NewsArticle objects
        """
        articles = []

        try:
            logger.info(f"Fetching RSS feed: {source_name}")
            feed = _fetch_feed(feed_url)

            for entry in feed.entries:
                try:
                    # Extract title
                    title = entry.get('title', '').strip()
                    if not title:
                        continue

                    # Extract URL
                    url = entry.get('link', '').strip()
                    if not public_web_link(url):
                        continue

                    # Extract published date
                    # feedparser sets published_parsed to None for a date it
                    # cannot parse, so the attribute existing is not enough.
                    # Many Atom feeds only state when an entry was updated.
                    published = entry.get('published_parsed')
                    reported = published or entry.get('updated_parsed')
                    stated = datetime(*reported[:6], tzinfo=UTC) if reported else None
                    published_at = _publication_time(stated)

                    # Extract text (summary or description)
                    full_text = entry.get('summary', entry.get('description', ''))

                    # Clean HTML tags
                    if full_text:
                        soup = BeautifulSoup(full_text, 'html.parser')
                        full_text = soup.get_text().strip()

                    # Extract author
                    author = entry.get('author', None)

                    # Create article object
                    article = NewsArticle(
                        source=source_name,
                        title=title,
                        full_text=full_text if full_text else title,  # Fallback to title
                        url=url,
                        published_at=published_at,
                        author=author,
                        metadata={
                            'tags': entry.get('tags', []),
                            'feed_url': feed_url,
                            PUBLICATION_PRECISION: publication_precision(
                                source_name, entry.get('published'), stated, published_at, updated_only=not published,
                            ),
                        }
                    )

                    articles.append(article)

                except Exception as e:
                    logger.error("Error parsing entry from %s (%s)", source_name, type(e).__name__)
                    continue

            logger.info(f"Extracted {len(articles)} articles from {source_name}")

        except Exception as e:
            logger.error("Error fetching RSS feed %s (%s)", source_name, _failure_reason(e))

        return articles

    def _remember(self, article: NewsArticle, content_hash: str) -> None:
        """Record this version of the article, so it is never taken for a new one."""
        self.db.execute(insert(NewsFingerprint).values(
            content_hash=content_hash, url_hash=url_fingerprint(article.url),
        ).on_conflict_do_nothing())

    def _save_article(self, article: NewsArticle) -> str | None:
        """
        Save article to database.

        Args:
            article: NewsArticle object

        Returns:
            UUID of saved article or None if duplicate/error
        """
        try:
            content_hash = content_fingerprint(article.title, article.full_text)

            # Create database object
            news_id = uuid.uuid4()
            raw_news = RawNews(
                news_id=news_id,
                source=article.source,
                source_url=article.metadata.get('feed_url') if article.metadata else None,
                title=article.title,
                full_text=article.full_text,
                url=article.url,
                published_at=article.published_at,
                fetched_at=utc_now(),
                content_hash=content_hash,
                author=article.author,
                language=article.language,
                metadata_=article.metadata
            )

            # Save to database
            self.db.add(raw_news)
            self._remember(article, content_hash)
            self.db.commit()

            logger.info(f"Saved article: {news_id} - {article.title[:50]}")
            return str(news_id)

        except IntegrityError:
            self.db.rollback()
            # Duplicate article (URL already exists)
            logger.info(f"Duplicate article skipped: {article.title[:50]} (already in DB)")
            return None

        except Exception as e:
            self.db.rollback()
            logger.error(f"Error saving article: {e}")
            return None

    def _update_article(self, news_id: uuid.UUID, article: NewsArticle, content_hash: str) -> bool:
        """Take over a new version of a stored article.

        A real change discards the analysis, so the pipeline repeats it. Once a
        prediction exists the article stays as it is: the prediction has to
        remain explainable by, and trainable on, what was known at the time.

        Returns:
            Whether the stored article changed
        """
        try:
            stored = self.db.scalar(
                select(RawNews).where(RawNews.news_id == news_id).with_for_update()
            )
            if stored is None:  # deleted in the meantime
                self.db.rollback()
                return False
            self._remember(article, content_hash)

            metadata = dict(stored.metadata_ or {})
            revision = metadata.get('revision', 0) + 1
            predicted = self.db.scalar(select(Prediction.prediction_id).where(
                Prediction.related_news_ids.contains([str(news_id)])
            ).limit(1))
            if predicted or revision > MAX_ARTICLE_REVISIONS:
                self.db.commit()
                return False

            if not StoryText(stored.title, stored.full_text).same_story(
                StoryText(article.title, article.full_text)
            ):
                delete_news_analysis(self.db, [news_id])
            metadata.update(revision=revision, revised_at=utc_now().isoformat())
            stored.title = article.title
            stored.full_text = article.full_text
            stored.content_hash = content_hash
            stored.metadata_ = metadata
            self.db.commit()
            logger.info(f"Updated article: {news_id} - {article.title[:50]}")
            return True
        except SQLAlchemyError as exc:
            self.db.rollback()
            logger.error("Error updating article %s (%s)", news_id, type(exc).__name__)
            return False

    @staticmethod
    def _repeats(article: NewsArticle, last_seen: datetime | None) -> bool:
        """Whether an article under a new address is a copy of the one last seen with its text.

        A later release may use the same words. Without a date of its own, an
        article cannot be told from an old one under a new address.
        """
        if last_seen is None:
            return False
        dated = (article.metadata or {}).get(PUBLICATION_PRECISION) != OBSERVED
        return not dated or article.published_at <= last_seen + DUPLICATE_WINDOW

    def _save_articles(self, articles: list[NewsArticle], limit: int | None = None) -> int:
        """Skip known articles, update changed ones and count the new ones saved."""
        saved = updated = 0
        for offset in range(0, len(articles), ARTICLE_LOOKUP_BATCH_SIZE):
            if limit is not None and saved >= limit:
                break
            batch = articles[offset:offset + ARTICLE_LOOKUP_BATCH_SIZE]
            candidates = [
                (article, content_fingerprint(article.title, article.full_text),
                 url_fingerprint(article.url))
                for article in batch
            ]
            hashes = {content_hash for _, content_hash, _ in candidates}
            stored_ids, known_urls = {}, set()
            last_seen: dict[str, datetime] = {}  # by content hash
            try:
                for news_id, url, content_hash, published_at in self.db.execute(select(
                    RawNews.news_id, RawNews.url, RawNews.content_hash, RawNews.published_at
                ).where(or_(
                    RawNews.url.in_({article.url for article in batch}),
                    RawNews.content_hash.in_(hashes),
                ))):
                    stored_ids[url] = news_id
                    last_seen[content_hash] = max(published_at, last_seen.get(content_hash, published_at))
                # Also covers articles that were deleted, and their older versions
                for content_hash, url_hash, seen_at in self.db.execute(select(
                    NewsFingerprint.content_hash, NewsFingerprint.url_hash, NewsFingerprint.first_seen_at
                ).where(or_(
                    NewsFingerprint.url_hash.in_({url_hash for _, _, url_hash in candidates}),
                    NewsFingerprint.content_hash.in_(hashes),
                ))):
                    last_seen[content_hash] = max(seen_at, last_seen.get(content_hash, seen_at))
                    known_urls.add(url_hash)
            except SQLAlchemyError as exc:
                self.db.rollback()
                if saved == 0:
                    raise
                logger.error("Article lookup failed after %d inserts (%s)", saved, type(exc).__name__)
                break

            for article, content_hash, url_hash in candidates:
                is_known_url = article.url in stored_ids or url_hash in known_urls
                if content_hash in last_seen if is_known_url else self._repeats(article, last_seen.get(content_hash)):
                    continue
                if article.url in stored_ids:
                    last_seen[content_hash] = article.published_at
                    # One version per fetch: a feed can list the same URL twice
                    updated += self._update_article(
                        stored_ids.pop(article.url), article, content_hash
                    )
                    known_urls.add(url_hash)
                    continue
                if url_hash in known_urls:
                    continue
                if self._save_article(article):
                    saved += 1
                    known_urls.add(url_hash)
                    last_seen[content_hash] = article.published_at
                    if limit is not None and saved >= limit:
                        break
        if updated:
            logger.info("Updated %d changed articles", updated)
        return saved

    def _fetch_feeds(self, feeds: list[dict]) -> list[list[NewsArticle]]:
        """Download feeds concurrently; results are in the order of ``feeds``.

        Feeds on the same host are still fetched one after the other with the
        rate limit delay in between, so no server sees more load than before.
        """
        by_host: dict[str, list[int]] = {}
        for index, feed in enumerate(feeds):
            by_host.setdefault(urlsplit(feed['url']).netloc, []).append(index)

        results: list[list[NewsArticle]] = [[] for _ in feeds]

        def fetch_host(indices: list[int]) -> None:
            for position, index in enumerate(indices):
                if position:
                    sleep(self.rate_limit_delay)
                results[index] = self._parse_rss_feed(feeds[index]['url'], feeds[index]['name'])

        if by_host:
            with ThreadPoolExecutor(max_workers=min(MAX_PARALLEL_HOSTS, len(by_host))) as pool:
                # list() re-raises whatever a worker raised
                list(pool.map(fetch_host, by_host.values()))
        return results

    def fetch_all_rss_feeds(self) -> dict[str, int]:
        """
        Fetch news from all configured RSS feeds.

        Returns:
            Dictionary with source names and count of new articles saved
        """
        results = {}

        # Only the downloads run in threads: the database session is not thread-safe
        for feed_config, articles in zip(
            self.RSS_FEEDS, self._fetch_feeds(self.RSS_FEEDS), strict=True
        ):
            source_name = feed_config['name']

            # Save articles
            saved_count = self._save_articles(articles)

            results[source_name] = results.get(source_name, 0) + saved_count
            logger.info(f"{source_name}: {saved_count} new articles saved (from {len(articles)} fetched)")

        total_new = sum(results.values())
        logger.info(f"Ingestion complete. Total NEW articles: {total_new}, Results by source: {results}")
        activity_logger.log_activity(f"Ingestion: {total_new} new articles saved", "INFO")
        return results

    def fetch_news_api(self, api_key: str, query: str = "stocks OR markets") -> int:
        """
        Fetch news from News API (newsapi.org).

        Args:
            api_key: News API key
            query: Search query

        Returns:
            Number of new articles saved
        """
        normalized_api_key = (api_key or "").strip()
        if not normalized_api_key or normalized_api_key.lower() in PLACEHOLDER_API_KEYS:
            logger.info("News API key not configured, skipping News API fetch")
            return 0

        url = "https://newsapi.org/v2/everything"
        params = {
            'q': query,
            'language': 'en',
            'sortBy': 'publishedAt',
            'pageSize': NEWS_API_PAGE_SIZE,
        }

        try:
            deadline = monotonic() + NEWS_API_TIMEOUT
            with self.session.get(
                url, params=params, headers={"X-Api-Key": normalized_api_key},
                timeout=(5, 10), allow_redirects=False, stream=True, hooks={"response": reject_redirect},
            ) as response:
                response.raise_for_status()
                data = read_json_object(response, max_bytes=MAX_NEWS_API_BYTES, deadline=deadline)

            articles = []
            items = data.get('articles', [])
            if not isinstance(items, list):
                raise ValueError("Expected a list of articles")
            for item in items[:NEWS_API_PAGE_SIZE]:
                if not isinstance(item, dict):
                    continue
                title, article_url = item.get('title'), public_web_link(item.get('url'))
                if not isinstance(title, str) or not title or not article_url:
                    continue
                raw_time = item.get('publishedAt')
                try:
                    stated = datetime.fromisoformat(raw_time or '')
                except (TypeError, ValueError):
                    stated = None
                published_at = _publication_time(stated)

                body = "\n\n".join(
                    part for part in (item.get('description'), item.get('content')) if isinstance(part, str) and part
                )
                source = item.get('source')
                source_name = source.get('name') if isinstance(source, dict) else None
                source_label = f"NewsAPI: {source_name}" if isinstance(source_name, str) and source_name else "NewsAPI: Unknown"
                author = item.get('author')
                image = public_web_link(item.get('urlToImage'))
                articles.append(NewsArticle(
                    source=source_label,
                    title=title,
                    full_text=body or title,
                    url=article_url,
                    published_at=published_at,
                    author=author if isinstance(author, str) else None,
                    metadata={'image_url': image, PUBLICATION_PRECISION: publication_precision(
                        source_label, raw_time, stated, published_at,
                    )},
                ))

            saved_count = self._save_articles(articles)

            logger.info(f"Saved {saved_count} articles from News API")
            return saved_count

        except Exception as e:
            logger.error("Error fetching from News API (%s)", type(e).__name__)
            return 0

    def process_batch(self, limit: int = 50) -> dict:
        """Process batch of RSS feeds and save articles."""
        if limit <= 0:
            return {'success': True, 'articles_saved': 0, 'feeds_processed': 0}
        total_saved = 0
        feeds_processed = 0

        for feed_config in self.RSS_FEEDS:
            try:
                articles = self._parse_rss_feed(
                    feed_config['url'],
                    feed_config['name']
                )
                saved = self._save_articles(articles, limit=limit - total_saved)
                total_saved += saved
                feeds_processed += 1

                if total_saved >= limit:
                    break

                sleep(self.rate_limit_delay)

            except Exception as e:
                self.db.rollback()
                logger.error("Error processing feed %s (%s)", feed_config['name'], type(e).__name__)

        return {
            'success': feeds_processed > 0 or not self.RSS_FEEDS,
            'articles_saved': total_saved,
            'feeds_processed': feeds_processed
        }

    def get_statistics(self) -> dict:
        """Get ingestion statistics."""
        from sqlalchemy import func
        total_articles = self.db.scalar(select(func.count()).select_from(RawNews))

        # Get count by source
        by_source = self.db.execute(select(
            RawNews.source,
            func.count(RawNews.news_id).label('count')
        ).group_by(RawNews.source)).all()

        # Get recent articles (last 24 hours)
        from datetime import timedelta
        yesterday = utc_now() - timedelta(days=1)
        recent_count = self.db.scalar(select(func.count()).select_from(RawNews).where(
            RawNews.fetched_at >= yesterday
        ))

        return {
            'total_articles': total_articles,
            'by_source': dict(by_source),
            'last_24_hours': recent_count
        }
