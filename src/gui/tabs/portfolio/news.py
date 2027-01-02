"""Portfolio tab: latest news about the holdings, from the local database."""

from dataclasses import dataclass
from datetime import date

from dash import html
from sqlalchemy import select

from src.gui.utils.article_companies import company_logos
from src.gui.utils.article_list import article_row, articles_about
from src.models.database import get_scoped_session
from src.models.portfolio import PortfolioAsset, PortfolioTransaction
from src.services.portfolio_advice import link_news, load_news_names
from src.services.portfolio_ledger import replay
from src.services.portfolio_valuation import Holding

NEWS_DAYS = 7

_NO_REPORTS = ("CRYPTOCURRENCY", "CURRENCY", "INDEX", "FUTURE")


@dataclass(frozen=True)
class HeldSecurity:
    """A security the user holds, without amounts, for tabs that only need to know which."""
    symbol: str
    ticker: str  # the symbol the news use
    name: str
    has_reports: bool  # a company, not a fund or a coin


def held_securities() -> list[HeldSecurity]:
    """What the user holds. Must not reach a log or ``cached_query``."""
    with get_scoped_session() as db:
        held = {symbol for symbol, _ in replay(db.scalars(select(PortfolioTransaction))).open_lots}
        if not held:
            return []
        holdings = [
            Holding(asset.symbol, asset.name, (), "", asset.asset_type, asset.prediction_ticker or asset.symbol,
                    0.0, date.min, None)
            for asset in db.scalars(select(PortfolioAsset).where(PortfolioAsset.symbol.in_(held))
                                    .order_by(PortfolioAsset.name))
        ]
        return [HeldSecurity(h.symbol, h.prediction_ticker, h.name,
                             not h.is_fund and h.asset_type not in _NO_REPORTS)
                for h in link_news(holdings, load_news_names(db))]


def news_names(holdings: list[Holding]) -> dict[str, str]:
    """Symbol the news may use -> name of the holding."""
    return {symbol: h.name for h in holdings for symbol in (h.symbol, h.prediction_ticker) if symbol}


def holdings_news(holdings: list[Holding], limit: int = 12) -> html.Div:
    with get_scoped_session() as db:
        names = news_names(link_news(holdings, load_news_names(db)))
        articles = articles_about(db, names, NEWS_DAYS, limit)
    if not articles:
        return html.Div(f"No news about your holdings in the last {NEWS_DAYS} days.", className="text-muted small")
    return html.Div([
        article_row(row, company_logos([(symbol, names[symbol]) for symbol in row["entities"]])) for row in articles
    ])
