"""Database models for the user's own portfolio."""
import uuid

from sqlalchemy import CheckConstraint, Column, Date, DateTime, ForeignKey, Index, Numeric, String

from src.models.database import Base, utc_now
from src.models.types import GUID, ClippedString


class PortfolioAsset(Base):
    """A security the user trades, with what the quote provider says about it."""

    __tablename__ = "portfolio_assets"

    symbol = Column(String(20), primary_key=True)  # Yahoo symbol, e.g. SAP.DE
    name = Column(ClippedString(200), nullable=False)
    asset_type = Column(ClippedString(30))  # EQUITY, ETF, MUTUALFUND, CRYPTOCURRENCY
    sector = Column(ClippedString(80))
    # Entity whose news apply, if it has another ticker: SAP for SAP.DE
    prediction_ticker = Column(String(50))
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)


class PortfolioTransaction(Base):
    """One purchase, sale, dividend or split. Holdings are calculated from these, never stored.

    A dividend has the quantity 1, its gross amount as price and the tax as fee.
    The quantity of a split is the number of new shares for each old one.
    """

    __tablename__ = "portfolio_transactions"

    transaction_id = Column(GUID, primary_key=True, default=uuid.uuid4)
    symbol = Column(String(20), ForeignKey('portfolio_assets.symbol'), nullable=False)
    broker = Column(String(80), nullable=False)
    kind = Column(String(10), nullable=False)  # buy, sell, dividend, split
    traded_on = Column(Date, nullable=False)
    quantity = Column(Numeric(24, 10), nullable=False)  # fractions of a share are common
    price = Column(Numeric(24, 10), nullable=False)  # per share
    fee = Column(Numeric(24, 10), nullable=False, default=0)
    currency = Column(String(3), nullable=False)  # of price and fee
    note = Column(ClippedString(300))
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)

    __table_args__ = (
        CheckConstraint("kind IN ('buy', 'sell', 'dividend', 'split')", name='ck_portfolio_kind'),
        CheckConstraint('quantity > 0 AND price >= 0 AND fee >= 0', name='ck_portfolio_amounts'),
        Index('idx_portfolio_transactions_symbol', 'symbol', 'traded_on'),
    )


class PortfolioCash(Base):
    """Cash balance at a broker, as the user last entered it. Trades do not change it."""

    __tablename__ = "portfolio_cash"

    broker = Column(String(80), primary_key=True)
    currency = Column(String(3), primary_key=True)
    amount = Column(Numeric(24, 10), nullable=False)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)
