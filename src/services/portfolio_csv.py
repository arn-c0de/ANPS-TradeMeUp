"""Import and export of portfolio trades as CSV."""
import csv
import io
import re
from collections import Counter
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.models.portfolio import PortfolioTransaction
from src.services.portfolio_ledger import (
    PortfolioInputError,
    check_ledger,
    plain_number,
    save_transaction,
)

COLUMNS = ("date", "type", "symbol", "broker", "quantity", "price", "amount", "fee", "currency", "note")
MAX_ROWS = 5000

_HEADERS = {
    "datum": "date", "typ": "type", "art": "type", "isin": "symbol", "ticker": "symbol",
    "menge": "quantity", "anzahl": "quantity", "stück": "quantity", "stueck": "quantity",
    "shares": "quantity", "preis": "price", "kurs": "price", "betrag": "amount",
    "gebühr": "fee", "gebuehr": "fee", "gebühren": "fee", "währung": "currency",
    "waehrung": "currency", "notiz": "note",
}
_KINDS = {
    "buy": "buy", "purchase": "buy", "kauf": "buy", "sell": "sell", "sale": "sell", "verkauf": "sell",
    "dividend": "dividend", "dividende": "dividend", "split": "split",
}


def parse_number(text: str) -> str | None:
    """A number in English or German notation: 1,234.5 and 1.234,5 are the same."""
    text = re.sub(r"[\s'\u00a0]", "", text or "")
    if not text:
        return None
    if "," in text and "." in text:
        thousands = "," if text.rfind(".") > text.rfind(",") else "."
        text = text.replace(thousands, "")
    elif text.count(",") > 1 or text.count(".") > 1:
        return text.replace(",", "").replace(".", "")
    return text.replace(",", ".")


def parse_date(text: str) -> date:
    for pattern in ("%Y-%m-%d", "%d.%m.%Y", "%d.%m.%y"):
        try:
            return datetime.strptime(text.strip(), pattern).date()
        except ValueError:
            continue
    raise PortfolioInputError(f"'{text}' is not a date such as 2026-03-31 or 31.03.2026.")


def read_rows(content: bytes) -> list[tuple[int, dict]]:
    """Line number and fields of every trade in a CSV file.

    Raises:
        PortfolioInputError: If the file or one of its lines cannot be read.
    """
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = content.decode("cp1252", errors="replace")  # Excel on Windows
    header = text.partition("\n")[0]
    delimiter = max(";,\t", key=header.count)
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    names = [name.strip().lower() for name in next(reader, [])]
    names = [_HEADERS.get(name, name) for name in names]
    if missing := {"date", "type", "symbol", "broker"} - set(names):
        raise PortfolioInputError(f"The file has no column for: {', '.join(sorted(missing))}.")
    rows = []
    for values in reader:
        if not any(value.strip() for value in values):
            continue
        if len(rows) >= MAX_ROWS:
            raise PortfolioInputError(f"The file has more than {MAX_ROWS} trades.")
        raw = {name: value.strip() for name, value in zip(names, values, strict=False) if name in COLUMNS}
        line = reader.line_num
        try:
            kind = _KINDS.get(raw.get("type", "").lower())
            if kind is None:
                raise PortfolioInputError("The type must be buy, sell, dividend or split.")
            rows.append((line, {
                "kind": kind, "traded_on": parse_date(raw.get("date", "")),
                "symbol": raw.get("symbol", "").upper(), "broker": raw.get("broker"),
                **{name: parse_number(raw.get(name, "")) for name in ("quantity", "price", "amount", "fee")},
                "currency": raw.get("currency", "").upper() or "EUR", "note": raw.get("note"),
            }))
        except PortfolioInputError as error:
            raise PortfolioInputError(f"Line {line}: {error}") from None
    if not rows:
        raise PortfolioInputError("The file contains no trades.")
    return rows


def _identity(item: PortfolioTransaction) -> tuple:
    return (item.symbol, item.broker, item.kind, item.traded_on, item.quantity, item.price, item.currency)


def import_rows(db: Session, rows: list[tuple[int, dict]], quotes: dict[str, dict]) -> tuple[int, int]:
    """Store all rows or none; returns the number of stored and of already known trades.

    Importing a file twice changes nothing, while two equal trades within one file
    are both kept.
    """
    known = Counter(_identity(item) for item in db.scalars(select(PortfolioTransaction)))
    stored = skipped = 0
    for line, row in rows:
        try:
            item = save_transaction(db, **row, quote=quotes.get(row["symbol"]), check=False)
        except PortfolioInputError as error:
            raise PortfolioInputError(f"Line {line}: {error}") from None
        if known[_identity(item)] > 0:
            known[_identity(item)] -= 1
            db.expunge(item)  # not written yet
            skipped += 1
        else:
            stored += 1
        db.flush()
    check_ledger(db)
    return stored, skipped


def export_trades(transactions: list[PortfolioTransaction]) -> str:
    """All trades as CSV that :func:`read_rows` understands."""
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(COLUMNS)

    def number(value) -> str:
        return plain_number(value).replace(",", "")

    for t in sorted(transactions, key=lambda t: (t.traded_on, t.created_at)):
        dividend, split = t.kind == "dividend", t.kind == "split"
        writer.writerow([
            t.traded_on.isoformat(), t.kind, t.symbol, t.broker,
            "" if dividend else number(t.quantity), "" if dividend or split else number(t.price),
            number(t.price) if dividend else "", number(t.fee), t.currency, t.note or "",
        ])
    return output.getvalue()
