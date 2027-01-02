"""Comparing company names from different sources."""
import re

_LEGAL_FORMS = frozenset(
    "ag aktiengesellschaft se sa nv plc inc corp corporation co company the ltd limited kgaa group holding holdings com".split())


def plain_name(name: str) -> str:
    """A company name without legal form and punctuation: "Siemens AG" and "siemens" are the same."""
    words = re.findall(r"\w+", name.lower().replace(".", "").replace("'", ""))
    return " ".join(word for word in words if word not in _LEGAL_FORMS) or name.lower()
