"""Purchases and sales of the user's portfolio, and what follows from them.

Shares are sold first in, first out within one broker account, which is also how
German banks calculate the taxable gain.
"""
import re
import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.models.database import utc_now
from src.models.portfolio import PortfolioAsset, PortfolioCash, PortfolioTransaction

KINDS = ("buy", "sell", "dividend", "split")
DAY_TRADE_NOTE = "Day trade"  # a purchase whose note begins like this is to be sold in the same session
# A split applies before the market opens; the time of other trades is unknown, so
# purchases of a day count before its sales
_DAY_ORDER = {"split": 0, "buy": 1, "sell": 2, "dividend": 3}

CURRENCIES = ("EUR", "USD", "GBP", "CHF", "JPY", "CAD", "AUD", "SEK", "NOK", "DKK", "PLN", "HKD")

# Largest relative gap between amount and quantity x price, for brokers that round
AMOUNT_TOLERANCE = Decimal("0.01")
SMALLEST_UNIT = Decimal("1e-10")  # as stored
_SYMBOL = re.compile(r"[A-Z0-9^][A-Z0-9.\-=^&]{0,19}")


class PortfolioInputError(ValueError):
    """Input that cannot be stored; the message is meant for the user."""


@dataclass(frozen=True)
class Lot:
    """Shares bought together; the unit cost includes the fee."""
    bought_on: date
    quantity: Decimal
    unit_cost: Decimal
    currency: str


@dataclass(frozen=True)
class Sale:
    """One sale with the lots it consumed; the proceeds are net of the fee."""
    transaction_id: uuid.UUID
    symbol: str
    broker: str
    sold_on: date
    proceeds: Decimal
    currency: str
    lots: tuple[Lot, ...]


@dataclass(frozen=True)
class Dividend:
    """One payment, net of the tax withheld."""
    symbol: str
    broker: str
    paid_on: date
    amount: Decimal
    currency: str


@dataclass
class Ledger:
    open_lots: dict[tuple[str, str], list[Lot]] = field(default_factory=dict)  # by (symbol, broker)
    sales: list[Sale] = field(default_factory=list)
    dividends: list[Dividend] = field(default_factory=list)


def replay(transactions: Iterable[PortfolioTransaction]) -> Ledger:
    """Calculate open lots and sales.

    Raises:
        PortfolioInputError: If more is sold than was held on that day.
    """
    lots: dict[tuple[str, str], list[Lot]] = defaultdict(list)
    # Share of a position that the rounding of its split ratios can add or take away:
    # 1:3 is stored as 0.3333333333, which leaves 99.99999999 of 300 shares
    inexact: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    sales, dividends = [], []
    for item in sorted(transactions, key=lambda t: (t.traded_on, _DAY_ORDER[t.kind], t.created_at)):
        account = lots[item.symbol, item.broker]
        if item.kind == "buy":
            account.append(Lot(item.traded_on, item.quantity,
                               item.price + item.fee / item.quantity, item.currency))
            continue
        if item.kind == "dividend":
            dividends.append(Dividend(item.symbol, item.broker, item.traded_on,
                                      item.price - item.fee, item.currency))
            continue
        if item.kind == "split":
            if not account:
                raise PortfolioInputError(
                    f"{item.traded_on}: split of {item.symbol}, but none held at {item.broker} on that day.")
            account[:] = [_split(lot, item.quantity) for lot in account]
            inexact[item.symbol, item.broker] += SMALLEST_UNIT / item.quantity
            continue
        held = sum((lot.quantity for lot in account), Decimal(0))
        tolerance = held * inexact[item.symbol, item.broker]
        if item.quantity > held + tolerance:
            raise PortfolioInputError(
                f"{item.traded_on}: sale of {plain_number(item.quantity)} {item.symbol}, but only "
                f"{plain_number(held)} held at {item.broker} on that day.")
        sells_all = abs(held - item.quantity) <= tolerance
        consumed, missing = [], held if sells_all else item.quantity
        while missing > 0:
            lot = account.pop(0)
            used = min(lot.quantity, missing)
            consumed.append(Lot(lot.bought_on, used, lot.unit_cost, lot.currency))
            if used < lot.quantity:
                account.insert(0, Lot(lot.bought_on, lot.quantity - used, lot.unit_cost, lot.currency))
            missing -= used
        sales.append(Sale(item.transaction_id, item.symbol, item.broker, item.traded_on,
                          item.quantity * item.price - item.fee, item.currency, tuple(consumed)))
    return Ledger({account: held for account, held in lots.items() if held}, sales, dividends)


def _split(lot: Lot, ratio: Decimal) -> Lot:
    """The lot after a split: more shares for the same total cost."""
    quantity = max((lot.quantity * ratio).quantize(SMALLEST_UNIT), SMALLEST_UNIT)
    return Lot(lot.bought_on, quantity, lot.quantity * lot.unit_cost / quantity, lot.currency)


def plain_number(value) -> str:
    """A quantity without trailing zeros: 1.2500000000 -> 1.25."""
    text = f"{Decimal(value):,.10f}"
    return text.rstrip("0").rstrip(".")


def _decimal(value, label: str) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        number = Decimal("NaN")
    if not number.is_finite() or number < 0 or number >= Decimal("1e13"):
        raise PortfolioInputError(f"{label} is not a valid number.")
    return number


def complete_amounts(quantity, price, amount) -> tuple[Decimal, Decimal]:
    """Quantity and price per share from any two of quantity, price and amount."""
    quantity = _decimal(quantity, "Quantity")
    price = _decimal(price, "Price")
    amount = _decimal(amount, "Amount")
    if sum(value is not None for value in (quantity, price, amount)) < 2:
        raise PortfolioInputError("Fill in two of quantity, price per share and amount.")
    if quantity == 0 or (quantity is None and not price):
        raise PortfolioInputError("Quantity and price must be above zero.")
    if quantity is None:
        quantity = amount / price
    elif price is None:
        price = amount / quantity
    elif amount is not None and abs(quantity * price - amount) > amount * AMOUNT_TOLERANCE:
        raise PortfolioInputError("Quantity x price does not match the amount. Leave one of them empty.")
    quantity, price = quantity.quantize(SMALLEST_UNIT), price.quantize(SMALLEST_UNIT)
    if not quantity:
        raise PortfolioInputError("Quantity and price must be above zero.")
    return quantity, price


def normalize_symbol(symbol: str | None) -> str:
    symbol = (symbol or "").strip().upper()
    if not _SYMBOL.fullmatch(symbol):
        raise PortfolioInputError("Enter a Yahoo symbol such as AAPL, SAP.DE or BTC-EUR, or an ISIN.")
    return symbol


def _known_broker(db: Session, broker: str | None) -> str:
    """The broker as it was written before, so that one account does not become two."""
    broker = " ".join((broker or "").split())
    if not broker:
        raise PortfolioInputError("Enter the broker that holds the shares.")
    if len(broker) > 80:
        raise PortfolioInputError("The name of the broker is too long.")
    for column in (PortfolioTransaction.broker, PortfolioCash.broker):
        if known := db.scalar(select(column).where(func.lower(column) == broker.lower()).limit(1)):
            return known
    return broker


def check_ledger(db: Session) -> None:
    """Raise PortfolioInputError if the stored trades contradict each other."""
    db.flush()
    replay(db.scalars(select(PortfolioTransaction)))


def save_transaction(
    db: Session, *, symbol, broker, kind, traded_on, quantity=None, price=None, amount=None,
    fee=None, currency="EUR", note=None, prediction_ticker=None, quote: dict | None = None,
    transaction_id=None, check: bool = True,
) -> PortfolioTransaction:
    """Add a transaction, or change the one with ``transaction_id``.

    For purchases and sales, two of ``quantity``, ``price`` and ``amount`` are enough.
    A dividend takes its gross ``amount``, a split its ratio as ``quantity``. ``quote``
    comes from MarketDataProvider and names the security. Without ``check`` the caller
    has to call :func:`check_ledger` after the last trade.

    Raises:
        PortfolioInputError: If the input is incomplete or sells more than is held.
    """
    symbol = normalize_symbol(symbol)
    if kind not in KINDS:
        raise PortfolioInputError("Choose the type of the trade.")
    if currency not in CURRENCIES:
        raise PortfolioInputError("Choose a currency.")
    try:
        traded_on = traded_on if isinstance(traded_on, date) else date.fromisoformat(str(traded_on)[:10])
    except ValueError:
        raise PortfolioInputError("Enter the date of the trade.") from None
    if traded_on > date.today():
        raise PortfolioInputError("The date of the trade is in the future.")
    # Rounded as the database does, or an import would not recognize its own trades
    fee = (_decimal(fee, "Fee") or Decimal(0)).quantize(SMALLEST_UNIT)
    if kind == "dividend":
        quantity, price = Decimal(1), (_decimal(amount, "Amount") or Decimal(0)).quantize(SMALLEST_UNIT)
        if not price or fee > price:
            raise PortfolioInputError("Enter the amount of the dividend before tax.")
    elif kind == "split":
        quantity, price, fee = (_decimal(quantity, "Ratio") or Decimal(0)).quantize(SMALLEST_UNIT), Decimal(0), Decimal(0)
        if not quantity or quantity == 1:
            raise PortfolioInputError("Enter the new shares for each old one, e.g. 4 for a 4:1 split.")
    else:
        quantity, price = complete_amounts(quantity, price, amount)

    asset = db.get(PortfolioAsset, symbol)
    if asset is None:
        asset = PortfolioAsset(symbol=symbol, name=symbol)
        db.add(asset)
    if quote:
        asset.name = quote.get("name") or asset.name
        asset.asset_type = quote.get("asset_type") or asset.asset_type
        asset.sector = quote.get("sector") or asset.sector
    if prediction_ticker is not None:
        asset.prediction_ticker = prediction_ticker.strip().upper()[:50] or None

    if transaction_id:
        item = db.get(PortfolioTransaction, uuid.UUID(str(transaction_id)))
        if item is None:
            raise PortfolioInputError("This transaction no longer exists.")
    else:
        item = PortfolioTransaction()
    item.broker = _known_broker(db, broker)
    item.symbol, item.kind, item.traded_on = symbol, kind, traded_on
    item.quantity, item.price = quantity, price
    item.fee = fee
    item.currency, item.note = currency, (note or "").strip() or None
    db.add(item)
    if check:
        check_ledger(db)
    return item


def set_trade_dates(db: Session, dates: dict) -> list[PortfolioTransaction]:
    """Move transactions to other days, given by transaction id; returns those that changed.

    Raises:
        PortfolioInputError: If a date is missing or in the future, or a sale would come
            before its purchase. Nothing is changed then.
    """
    changed = []
    for transaction_id, day in dates.items():
        try:
            day = day if isinstance(day, date) else date.fromisoformat(str(day)[:10])
        except ValueError:
            raise PortfolioInputError("Enter a date for every trade.") from None
        if day > date.today():
            raise PortfolioInputError(f"{day} is in the future.")
        item = db.get(PortfolioTransaction, uuid.UUID(str(transaction_id)))
        if item is not None and item.traded_on != day:
            item.traded_on = day
            changed.append(item)
    if changed:
        check_ledger(db)
    return changed


def delete_transaction(db: Session, transaction_id) -> None:
    """Delete a transaction, unless a later sale needs the shares it bought."""
    item = db.get(PortfolioTransaction, uuid.UUID(str(transaction_id)))
    if item is not None:
        db.delete(item)
        check_ledger(db)


def set_cash(db: Session, *, broker, currency, amount) -> None:
    """Store the cash balance at a broker; zero removes the entry."""
    if currency not in CURRENCIES:
        raise PortfolioInputError("Choose a currency.")
    amount = _decimal(amount, "Amount")
    if amount is None:
        raise PortfolioInputError("Enter the amount; 0 removes the entry.")
    broker = _known_broker(db, broker)
    entry = db.get(PortfolioCash, (broker, currency))
    if amount == 0:
        if entry is not None:
            db.delete(entry)
    elif entry is not None:
        entry.amount = amount
        entry.updated_at = utc_now()  # also if it is confirmed unchanged: trades since then count against it
    else:
        db.add(PortfolioCash(broker=broker, currency=currency, amount=amount))
    db.flush()
