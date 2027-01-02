"""Logos of securities: the right company, or initials, and no request that names it."""
import json
import os
import re

import pytest

from src.gui.utils import company_logos as logos


@pytest.fixture(autouse=True)
def no_own_logos(monkeypatch, tmp_path):
    """Images on this computer must not change the results."""
    monkeypatch.setattr(logos, "OWN_LOGOS", tmp_path)
    logos._own_logos.cache_clear()
    yield tmp_path
    logos._own_logos.cache_clear()


def test_companies_are_found_by_symbol_alias_and_name():
    apple = logos.find_logo("AAPL")
    assert apple and apple == logos.find_logo("XYZ.DE", "Apple Inc.")
    assert logos.find_logo("XYZ.DE", "Something", "SAP") == logos.find_logo("SAP.DE")


@pytest.mark.parametrize("symbol, name", [
    ("MRK.DE", "MERCK Kommanditgesellschaft auf Aktien"), ("MRK.DE", "Merck KGaA"),  # not Merck & Co.
    ("RMS.PA", "Hermès International"), ("AIR", "AAR Corp."), ("ALV.DE", "Allianz SE"),
    ("XYZ", ""),
])
def test_no_logo_is_better_than_a_wrong_one(symbol, name):
    assert logos.find_logo(symbol, name) is None


def test_no_symbol_or_name_belongs_to_two_companies():
    data = json.loads((logos._CONFIG / "company_logos.json").read_text(encoding="utf-8"))["logos"]
    for key, plain in (("symbols", str), ("names", logos.plain_name)):
        entries = [text for logo in data.values() for text in {plain(text) for text in logo[key]}]
        assert len(entries) == len(set(entries))
    for logo in data.values():
        assert re.fullmatch(r"#[0-9A-F]{6}", logo["color"]) and re.fullmatch(r"[\w\s.,+-]+", logo["path"])


@pytest.mark.parametrize("symbol, name, letters", [
    ("ALV.DE", "Allianz SE", "AL"), ("BLK", "Palm Tree Inc.", "PT"), ("9999.T", "", "9T"), ("X", "", "X"),
])
def test_initials(symbol, name, letters):
    assert logos.initials(symbol, name) == letters
    assert logos.company_logo(symbol, name).children == letters


def test_own_images_come_first(no_own_logos):
    (no_own_logos / "aapl.png").write_bytes(b"png")
    (no_own_logos / "notes.txt").write_text("x")
    (no_own_logos / "MSFT.png").write_bytes(b"x" * (logos._MAX_BYTES + 1))
    assert logos.find_logo("AAPL") == "data:image/png;base64,cG5n"
    assert set(logos._own_logos()) == {"AAPL"}


@pytest.mark.skipif(os.name != "posix", reason="requires POSIX links")
@pytest.mark.parametrize("method", ["symlink_to", "hardlink_to"])
def test_linked_files_are_not_embedded_as_logos(no_own_logos, monkeypatch, method):
    directory = no_own_logos / "logos"
    directory.mkdir()
    monkeypatch.setattr(logos, "OWN_LOGOS", directory)
    target = no_own_logos / "fixture.txt"
    target.write_bytes(b"synthetic fixture")
    getattr(directory / "CUSTOM.png", method)(target)
    (directory / "aapl.png").write_bytes(b"png")

    assert logos.find_logo("CUSTOM") is None
    assert logos.find_logo("AAPL") == "data:image/png;base64,cG5n"


def test_label_falls_back_to_the_symbol():
    logo, text = logos.company_label("XYZ").children
    assert (logo.children, text.children) == ("XY", "XYZ")
    assert logos.company_label("KO", "Coca-Cola").children[1].children == "Coca-Cola"


def test_images_are_embedded():
    """A file per company would put the user's securities into the access log."""
    assert logos.company_logo("AAPL").src.startswith("data:image/svg+xml,")
