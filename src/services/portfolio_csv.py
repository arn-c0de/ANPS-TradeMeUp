"""Import and export of portfolio trades as CSV."""
import csv
import io
import re
from collections import Counter
from collections.abc import Iterable
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.models.portfolio import PortfolioTransaction
from src.services.market_data import MINOR_UNITS
from src.services.portfolio_ledger import (
    PortfolioInputError,
    check_ledger,
    plain_number,
    save_transaction,
)
from src.utils.spreadsheet import TEXT_PREFIX, spreadsheet_text

COLUMNS = ("date", "type", "symbol", "broker", "quantity", "price", "amount", "fee", "currency", "note")
MAX_ROWS = 5000
MAX_CSV_BYTES = 12 * 1024 * 1024
TEXT_ENCODING = "text_encoding"
PREFIX_ENCODING = "text-prefix-v1"
TEXT_COLUMNS = ("symbol", "broker", "currency", "note")
NUMBER_COLUMNS = ("quantity", "price", "amount", "fee")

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


# 1.250 is a thousand in German and little more than one in English notation
_AMBIGUOUS = re.compile(r"[+-]?[1-9]\d{0,2}[.,]\d{3}")


def _compact(text: str | None) -> str:
    return re.sub(r"[\s'\u00a0]", "", text or "")


def is_ambiguous(text: str | None) -> bool:
    """Whether the only separator of a number can stand for thousands or for decimals."""
    return _AMBIGUOUS.fullmatch(_compact(text)) is not None


def decimal_mark(texts: Iterable[str | None]) -> str | None:
    """Decimal mark of numbers from one source; None if they do not show it or contradict each other."""
    marks = set()
    for text in map(_compact, texts):
        dots, commas = text.count("."), text.count(",")
        if not dots and not commas or is_ambiguous(text):
            continue
        if dots and commas:
            marks.add("." if text.rfind(".") > text.rfind(",") else ",")
        elif dots + commas > 1:  # 1.234.567
            marks.add("," if dots else ".")
        else:
            marks.add("." if dots else ",")
    return marks.pop() if len(marks) == 1 else None


def parse_number(text: str | None, mark: str | None = None) -> str | None:
    """A number in English or German notation: 1,234.5 and 1.234,5 are the same.

    ``mark`` from :func:`decimal_mark` decides what 1.250 means; without it, 1.25.
    """
    text = _compact(text)
    if not text:
        return None
    if mark and is_ambiguous(text) and mark not in text:
        return text.replace(",", "").replace(".", "")
    if "," in text and "." in text:
        thousands = "," if text.rfind(".") > text.rfind(",") else "."
        text = text.replace(thousands, "")
    elif text.count(",") > 1 or text.count(".") > 1:
        return text.replace(",", "").replace(".", "")
    return text.replace(",", ".")


def _two_meanings(text: str) -> PortfolioInputError:
    return PortfolioInputError(
        f"{text} can mean {parse_number(text)} or {re.sub('[.,]', '', text)}. "
        "Write it without a thousands separator, or with two decimals.")


def trade_numbers(**fields) -> dict:
    """Numbers as typed into a form, in English or German notation.

    Raises:
        PortfolioInputError: If a number can mean two things. Unlike in a file, the other
            fields do not decide that: some were filled in by the program.
    """
    for text in fields.values():
        if isinstance(text, str) and is_ambiguous(text):
            raise _two_meanings(text)
    return {name: parse_number(text) if isinstance(text, str) else text for name, text in fields.items()}


def form_number(value) -> str | None:
    """A stored number as text for a form, so that ``trade_numbers()`` reads the same again."""
    if value is None:
        return None
    text = plain_number(value).replace(",", "")
    return f"{text}0" if is_ambiguous(text) else text


def _hundredth(number: str | None) -> str | None:
    """Pence as pounds. What is no number stays as it is and is refused when it is stored."""
    try:
        return number and str(Decimal(number) / 100)
    except InvalidOperation:
        return number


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
    if len(content) > MAX_CSV_BYTES:
        raise PortfolioInputError("The CSV file exceeds the 12 MiB size limit.")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = content.decode("cp1252", errors="replace")  # Excel on Windows
    source = io.StringIO(text, newline="")
    delimiter = max(";,\t", key=source.readline().count)
    source.seek(0)
    reader = csv.reader(source, delimiter=delimiter, strict=True)
    lines = []
    try:
        names = [name.strip().lower() for name in next(reader, [])]
        names = [_HEADERS.get(name, name) for name in names]
        counts = Counter(names)
        if missing := {"date", "type", "symbol", "broker"} - counts.keys():
            raise PortfolioInputError(f"The file has no column for: {', '.join(sorted(missing))}.")
        repeated = [name for name in (*COLUMNS, TEXT_ENCODING) if counts[name] > 1]
        if repeated:
            raise PortfolioInputError(f"The file has duplicate columns for: {', '.join(repeated)}.")
        for values in reader:
            if not any(value.strip() for value in values):
                continue
            if any(value.strip() for value in values[len(names):]):
                raise PortfolioInputError(f"Line {reader.line_num}: a value has no matching column.")
            if len(lines) >= MAX_ROWS:
                raise PortfolioInputError(f"The file has more than {MAX_ROWS} trades.")
            raw = dict(zip(names, values, strict=False))
            own_export = raw.get(TEXT_ENCODING) == PREFIX_ENCODING
            if own_export:
                for name in TEXT_COLUMNS:
                    if name in raw:
                        raw[name] = raw[name].removeprefix(TEXT_PREFIX)
            lines.append((reader.line_num, own_export, {name: raw[name].strip() for name in COLUMNS if name in raw}))
    except csv.Error:
        raise PortfolioInputError(f"Line {max(1, reader.line_num)}: invalid CSV format or field too large.") from None

    file_mark = decimal_mark(raw.get(name) for _, _, raw in lines for name in NUMBER_COLUMNS)
    rows = []
    for line, own_export, raw in lines:
        mark = "." if own_export else file_mark
        try:
            kind = _KINDS.get(raw.get("type", "").lower())
            if kind is None:
                raise PortfolioInputError("The type must be buy, sell, dividend or split.")
            for name in NUMBER_COLUMNS:
                if mark is None and is_ambiguous(raw.get(name)):
                    raise _two_meanings(raw[name])
            currency = raw.get("currency", "")
            numbers = {name: parse_number(raw.get(name), mark) for name in NUMBER_COLUMNS}
            if major := MINOR_UNITS.get(currency):
                currency = major
                for name in ("price", "amount", "fee"):
                    numbers[name] = _hundredth(numbers[name])
            rows.append((line, {
                "kind": kind, "traded_on": parse_date(raw.get("date", "")),
                "symbol": raw.get("symbol", "").upper(), "broker": raw.get("broker"),
                **numbers, "currency": currency.upper() or "EUR", "note": raw.get("note"),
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
    writer = csv.writer(output, quoting=csv.QUOTE_ALL)
    writer.writerow((*COLUMNS, TEXT_ENCODING))

    def number(value) -> str:
        return plain_number(value).replace(",", "")

    for t in sorted(transactions, key=lambda t: (t.traded_on, t.created_at)):
        dividend, split = t.kind == "dividend", t.kind == "split"
        writer.writerow([
            t.traded_on.isoformat(), t.kind, spreadsheet_text(t.symbol), spreadsheet_text(t.broker),
            "" if dividend else number(t.quantity), "" if dividend or split else number(t.price),
            number(t.price) if dividend else "", number(t.fee), spreadsheet_text(t.currency),
            spreadsheet_text(t.note or ""), PREFIX_ENCODING,
        ])
    return output.getvalue()
