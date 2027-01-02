"""Numbers typed into the dialog for trades and into number fields."""
import json
import shutil
import subprocess
from decimal import Decimal
from pathlib import Path

import pytest

from src.gui.tabs.portfolio.forms import _trade_total
from src.services.portfolio_csv import form_number, trade_numbers
from src.services.portfolio_ledger import PortfolioInputError


def test_both_notations_are_read():
    assert trade_numbers(quantity="12,5", price="1.234,56", amount="", fee=None) == {
        "quantity": "12.5", "price": "1234.56", "amount": None, "fee": None}


@pytest.mark.parametrize("text", ["1.000", "1,000"])
def test_a_number_with_two_meanings_is_refused(text):
    # Even if the other field shows a notation: the program may have filled it in
    with pytest.raises(PortfolioInputError, match="can mean 1.000 or 1000"):
        trade_numbers(quantity=text, price="98.20")


@pytest.mark.parametrize("value", ["1.125", "1000", "0.0000001", "41.2537", "1234567.5"])
def test_a_stored_number_can_be_edited_and_stays_the_same(value):
    assert Decimal(trade_numbers(price=form_number(Decimal(value)))["price"]) == Decimal(value)
    assert form_number(None) is None


def test_the_dialog_shows_what_it_understood():
    assert "12.5 × 1.25 EUR" in _trade_total("buy", "12,5", "1,25", None, "EUR").children
    assert "can mean" in _trade_total("buy", "1.000", "5", None, "EUR").children
    assert _trade_total("buy", "12,5", None, None, "EUR") is None
    assert _trade_total("split", "4", "5", None, "EUR") is None


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js")
def test_pasted_numbers():
    expected = {"12,5": "12.5", "1.234,56": "1234.56", "1,234.56": "1234.56", "-0,5": "-0.5",
                "0,125": "0.125", "-0,125": "-0.125", "12345,678": "12345.678", "1,000": None, "-12,345": None, "12.5": None, "a,b": None}
    script = f"""
    global.window = {{}};
    global.document = {{addEventListener() {{}}}};
    {Path("src/gui/assets/number_fields.js").read_text(encoding="utf-8")}
    console.log(JSON.stringify({json.dumps(list(expected))}.map(window.tradeMeUpNormalNumber)));
    """
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True, timeout=30)
    assert dict(zip(expected, json.loads(result.stdout), strict=True)) == expected
