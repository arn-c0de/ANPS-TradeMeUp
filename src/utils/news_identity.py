"""Recognise a news article that was already fetched, also when it was edited."""
import hashlib
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Hashable
from datetime import datetime, timedelta

# Share of common three-word sequences from which two texts tell the same story
NEAR_DUPLICATE_THRESHOLD = 0.8
# Shorter bodies are often a feed's standing teaser, so the title counts as well
MIN_BODY_WORDS = 20
# Two reports with the same body still need headlines on the same subject
MIN_TITLE_OVERLAP = 0.5
# The same text counts as one report for this long. Central banks publish theirs
# under the same headline every few weeks.
DUPLICATE_WINDOW = timedelta(days=2)
# Agencies and papers share the opening of a story; the rest only costs time
MAX_COMPARED_WORDS = 400

_WORD = re.compile(r"\w+(?:[.,]\d+)*")


def _normalize(text: str | None) -> str:
    return " ".join(unicodedata.normalize("NFKC", text or "").casefold().split())


def content_fingerprint(title: str | None, text: str | None) -> str:
    """SHA-256 of title and text, ignoring case, spacing and Unicode variants.

    Migration news_fingerprints stores the same value for older articles. A
    change here makes every stored article look new, so it needs a migration.
    """
    return hashlib.sha256(f"{_normalize(title)}\n{_normalize(text)}".encode()).hexdigest()


def url_fingerprint(url: str) -> str:
    """SHA-256 of a URL, which itself can be too long for an index."""
    return hashlib.sha256(url.encode()).hexdigest()


class StoryText:
    """The parts of an article that decide whether another one tells the same story."""

    def __init__(self, title: str | None, text: str | None, source: str | None = None):
        title_words = self._words(title)
        body = self._words(text)[:MAX_COMPARED_WORDS]
        self.is_short = len(body) < MIN_BODY_WORDS
        self.title = {word.casefold() for word in title_words}
        self.numbers = {word.casefold() for word in title_words + body if any(c.isdigit() for c in word)}
        self._body = body
        self._full = title_words + body
        self._own_source = {word.casefold() for word in self._words(source)}
        self.body_shingles = self._shingles(body)
        self.full_shingles = self._shingles(self._full)

    @staticmethod
    def _words(text: str | None) -> list[str]:
        return _WORD.findall(unicodedata.normalize("NFKC", text or ""))

    @staticmethod
    def _shingles(words: list[str]) -> set[tuple[str, ...]]:
        folded = [word.casefold() for word in words]
        return {tuple(folded[i:i + 3]) for i in range(max(len(folded) - 2, 1))} if folded else set()

    def same_story(self, other: "StoryText") -> bool:
        """Whether both articles are the same report, apart from light editing.

        Wire reports often differ only in a company name or a figure. Such a
        difference makes them two stories, however similar the wording is.
        """
        if self.numbers != other.numbers:
            return False
        if self.is_short or other.is_short:
            mine, theirs = self._full, other._full
            shingles = self.full_shingles, other.full_shingles
        else:
            if _overlap(self.title, other.title) < MIN_TITLE_OVERLAP:
                return False
            mine, theirs = self._body, other._body
            shingles = self.body_shingles, other.body_shingles
        if _overlap(*shingles) < NEAR_DUPLICATE_THRESHOLD:
            return False
        sources = self._own_source | other._own_source
        return not (_names_only_in(mine, theirs) | _names_only_in(theirs, mine)) - sources


def _overlap(a: set, b: set) -> float:
    union = len(a | b)
    return len(a & b) / union if union else 0.0


def _names_only_in(words: list[str], others: list[str]) -> set[str]:
    known = {word.casefold() for word in others}
    return {word.casefold() for word in words if word[0].isupper()} - known


class StoryIndex:
    """Finds the earliest stored report of a story without comparing every pair."""

    def __init__(self, window: timedelta | None = None):
        """Articles published further apart than ``window`` are not compared."""
        self._window = window
        self._published: dict[Hashable, datetime] = {}
        self._stories: dict[Hashable, tuple[tuple, StoryText]] = {}
        self._by_shingle: dict[tuple[str, ...], list[Hashable]] = defaultdict(list)

    def add(self, key: Hashable, order: tuple, story: StoryText, published_at: datetime | None = None) -> None:
        """``order`` sorts the articles by arrival."""
        if published_at is not None:
            self._published[key] = published_at
        self._stories[key] = (order, story)
        for shingle in story.full_shingles:
            self._by_shingle[shingle].append(key)

    def earlier_report(self, key: Hashable) -> Hashable | None:
        """The first article that arrived before ``key`` and tells the same story."""
        if key not in self._stories:
            return None
        order, story = self._stories[key]
        shared = Counter(
            other for shingle in story.full_shingles for other in self._by_shingle[shingle]
        )
        # Generous lower bound; same_story() makes the decision
        needed = len(story.full_shingles) * 0.4
        matches = [
            (self._stories[other][0], other) for other, count in shared.items()
            if count >= needed and self._stories[other][0] < order and self._within_window(key, other)
            and story.same_story(self._stories[other][1])
        ]
        return min(matches)[1] if matches else None

    def _within_window(self, key: Hashable, other: Hashable) -> bool:
        mine, theirs = self._published.get(key), self._published.get(other)
        return self._window is None or mine is None or theirs is None or abs(mine - theirs) <= self._window
