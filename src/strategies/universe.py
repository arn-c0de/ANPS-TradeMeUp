"""Stocks on which strategies are tested: the large US companies the project knows."""
import json
from functools import lru_cache
from pathlib import Path

_LOGOS = Path(__file__).resolve().parents[2] / "config" / "company_logos.json"


@lru_cache(maxsize=1)
def company_names() -> dict[str, str]:
    """Name of each company the project has a logo of, by its main symbol."""
    logos = json.loads(_LOGOS.read_text(encoding="utf-8"))["logos"].values()
    return {logo["symbols"][0]: logo["names"][0] if logo.get("names") else logo["title"]
            for logo in logos if logo.get("symbols")}


def large_us_stocks() -> list[str]:
    """Other exchanges close at other times and on other days, so they are left out."""
    return sorted(symbol for symbol in company_names()
                  if not symbol.endswith("-USD") and ("." not in symbol or symbol.endswith((".A", ".B"))))
