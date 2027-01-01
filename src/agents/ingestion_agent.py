"""Agent 1: Feed & Data Ingestion Agent - Fetches news from RSS feeds and APIs."""
import hashlib
import json
import logging
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic, sleep
from urllib.parse import urlsplit

import feedparser
import httpx
import requests
from bs4 import BeautifulSoup
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from src.config.settings import VERSION
from src.models.database import utc_now
from src.models.raw_news import RawNews
from src.utils.activity_logger import activity_logger
from src.utils.urls import public_web_link

logger = logging.getLogger(__name__)
# RSS hosts contacted at the same time
MAX_PARALLEL_HOSTS = 6
MAX_FEED_BYTES = 4 * 1024 * 1024
MAX_FEED_REDIRECTS = 3
ARTICLE_LOOKUP_BATCH_SIZE = 500
FEED_TIMEOUT_SECONDS = 15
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


def _fetch_feed(feed_url: str):
    """Fetch bounded RSS content without following redirects to another origin."""
    url = _feed_url(feed_url)
    deadline = monotonic() + FEED_TIMEOUT_SECONDS
    headers = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity"}
    with httpx.Client(headers=headers, follow_redirects=False) as client:
        for _ in range(MAX_FEED_REDIRECTS + 1):
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError("RSS request timed out")
            with client.stream("GET", url, timeout=min(remaining, 5)) as response:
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
                "name": "Yahoo Finance",
                "url": "https://finance.yahoo.com/news/rssindex",
                "category": "finance",
                "enabled": True
            },
            {
                "name": "MarketWatch",
                "url": "https://feeds.marketwatch.com/marketwatch/topstories/",
                "category": "markets",
                "enabled": True
            }
        ]

    def _calculate_content_hash(self, text: str) -> str:
        """Calculate SHA-256 hash of content for duplicate detection."""
        return hashlib.sha256(text.encode('utf-8')).hexdigest()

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
                    published = entry.get('published_parsed')
                    published_at = datetime(*published[:6], tzinfo=UTC) if published else utc_now()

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
                            'feed_url': feed_url
                        }
                    )

                    articles.append(article)

                except Exception as e:
                    logger.error("Error parsing entry from %s (%s)", source_name, type(e).__name__)
                    continue

            logger.info(f"Extracted {len(articles)} articles from {source_name}")

        except Exception as e:
            logger.error("Error fetching RSS feed %s (%s)", source_name, type(e).__name__)

        return articles

    def _save_article(self, article: NewsArticle) -> str | None:
        """
        Save article to database.

        Args:
            article: NewsArticle object

        Returns:
            UUID of saved article or None if duplicate/error
        """
        try:
            # Calculate content hash
            content_hash = self._calculate_content_hash(article.full_text)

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
            self.db.commit()

            logger.info(f"Saved article: {news_id} - {article.title[:50]}")
            return str(news_id)

        except IntegrityError:
            self.db.rollback()
            # Duplicate article (URL or content_hash already exists)
            logger.info(f"Duplicate article skipped: {article.title[:50]} (already in DB)")
            return None

        except Exception as e:
            self.db.rollback()
            logger.error(f"Error saving article: {e}")
            return None

    def _save_articles(self, articles: list[NewsArticle], limit: int | None = None) -> int:
        """Filter existing articles in bounded queries and count successful inserts."""
        saved = 0
        for offset in range(0, len(articles), ARTICLE_LOOKUP_BATCH_SIZE):
            if limit is not None and saved >= limit:
                break
            batch = articles[offset:offset + ARTICLE_LOOKUP_BATCH_SIZE]
            candidates = [(article, self._calculate_content_hash(article.full_text)) for article in batch]
            known_urls, known_hashes = set(), set()
            try:
                for url, content_hash in self.db.execute(select(RawNews.url, RawNews.content_hash).where(
                    or_(
                        RawNews.url.in_({article.url for article in batch}),
                        RawNews.content_hash.in_({content_hash for _, content_hash in candidates}),
                    )
                )):
                    known_urls.add(url)
                    known_hashes.add(content_hash)
            except SQLAlchemyError as exc:
                self.db.rollback()
                if saved == 0:
                    raise
                logger.error("Article lookup failed after %d inserts (%s)", saved, type(exc).__name__)
                break

            for article, content_hash in candidates:
                if article.url in known_urls or content_hash in known_hashes:
                    continue
                if self._save_article(article):
                    saved += 1
                    known_urls.add(article.url)
                    known_hashes.add(content_hash)
                    if limit is not None and saved >= limit:
                        return saved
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
        activity_logger.log_activity(f"Ingestion: {total_new} new articles saved", "INFO" if total_new > 0 else "WARNING")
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
            'pageSize': 50
        }

        try:
            response = self.session.get(
                url, params=params, headers={"X-Api-Key": normalized_api_key},
                timeout=30, allow_redirects=False,
            )
            response.raise_for_status()
            data = response.json()

            articles = []
            for item in data.get('articles', []):
                # News API sends null for missing fields, which defeats
                # dict.get() defaults. One bad item must not lose the batch.
                title, article_url = item.get('title'), item.get('url')
                if not title or not article_url:
                    continue
                try:
                    published_at = datetime.fromisoformat(item.get('publishedAt') or '')
                except ValueError:
                    published_at = utc_now()

                body = "\n\n".join(
                    part for part in (item.get('description'), item.get('content')) if part
                )
                articles.append(NewsArticle(
                    source=f"NewsAPI: {(item.get('source') or {}).get('name') or 'Unknown'}",
                    title=title,
                    full_text=body or title,
                    url=article_url,
                    published_at=published_at,
                    author=item.get('author'),
                    metadata={'image_url': item.get('urlToImage')}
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
