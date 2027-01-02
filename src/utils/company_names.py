"""Comparing company names from different sources."""
import re

_LEGAL_FORMS = frozenset(
    "ag aktiengesellschaft se sa nv plc inc corp corporation co company the ltd limited kgaa group holding holdings com".split())


def plain_name(name: str) -> str:
    """A company name without legal form and punctuation: "Siemens AG" and "siemens" are the same."""
    words = re.findall(r"\w+", re.sub(r"\.com\b", " ", name.lower()).replace(".", "").replace("'", ""))
    return " ".join(word for word in words if word not in _LEGAL_FORMS) or name.lower()


def short_name(name: str) -> str:
    """A company name as it is written, without the legal form at its end: "Apple Inc." becomes "Apple"."""
    words = name.split()
    while len(words) > 1 and plain_word(words[-1]) in _LEGAL_FORMS:
        words.pop()
    return " ".join(words).rstrip(" ,&")


def plain_word(word: str) -> str:
    return "".join(char for char in word.lower() if char.isalnum())
