"""Portfolio tab: latest news about the holdings, from the local database."""

from dash import html

from src.gui.utils.article_companies import company_logos
from src.gui.utils.article_list import article_row, articles_about
from src.models.database import get_scoped_session
from src.services.portfolio_advice import link_news, load_signals
from src.services.portfolio_valuation import Holding

NEWS_DAYS = 7


def news_names(holdings: list[Holding]) -> dict[str, str]:
    """Symbol the news may use -> name of the holding."""
    return {symbol: h.name for h in holdings for symbol in (h.symbol, h.prediction_ticker) if symbol}


def holdings_news(holdings: list[Holding], limit: int = 12) -> html.Div:
    with get_scoped_session() as db:
        names = news_names(link_news(holdings, load_signals(db)))
        articles = articles_about(db, names, NEWS_DAYS, limit)
    if not articles:
        return html.Div(f"No news about your holdings in the last {NEWS_DAYS} days.", className="text-muted small")
    return html.Div([
        article_row(row, company_logos([(symbol, names[symbol]) for symbol in row["entities"]])) for row in articles
    ])
