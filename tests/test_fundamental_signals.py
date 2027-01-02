"""Figures from company reports must count only once filed, in the version filed then."""
import json
from unittest.mock import Mock

import numpy as np
import pandas as pd
import pytest
import requests

from src.ml import fundamental_signals as fs
from src.services import sec_edgar


def row(start, end, val, filed, form="10-Q"):
    return {"start": start, "end": end, "val": val, "filed": filed, "form": form}


def facts(**figures):
    return {"us-gaap": {name: {"units": {"shares" if "Shares" in name else "USD": rows}}
                        for name, rows in figures.items()}}


EARNINGS = [
    row("2024-01-01", "2024-03-31", 10, "2024-05-01"),
    row("2024-01-01", "2024-12-31", 100, "2025-02-10", "10-K"),
    row("2025-01-01", "2025-03-31", 30, "2025-05-02"),
]


def test_last_twelve_months_replace_the_same_part_of_last_year():
    values = fs._as_filed(facts(NetIncomeLoss=EARNINGS), fs.EARNINGS, "flow")
    assert np.isnan(values["2024-05-01"])
    assert values["2025-02-10"] == 100
    assert values["2025-05-02"] == 120


def test_a_later_correction_does_not_reach_back():
    corrected = [*EARNINGS, row("2024-01-01", "2024-12-31", 50, "2025-08-01", "10-K/A")]
    values = fs._as_filed(facts(NetIncomeLoss=corrected), fs.EARNINGS, "flow")
    assert values["2025-02-10"] == 100
    assert values["2025-05-02"] == 120
    assert values["2025-08-01"] == 70


def test_a_figure_continues_under_its_new_name():
    values = fs._as_filed(facts(
        SalesRevenueNet=[row("2017-01-01", "2017-12-31", 5, "2018-02-01", "10-K")],
        Revenues=[row("2018-01-01", "2018-12-31", 7, "2019-02-01", "10-K")],
    ), fs.REVENUE, "flow")
    assert values.tolist() == [5, 7]


def test_a_report_counts_from_the_day_after_the_filing_until_it_is_outdated():
    days = pd.date_range("2025-02-09", "2025-12-31")
    daily = fs._daily(pd.Series({pd.Timestamp("2025-02-10"): 1.0}), days)
    assert daily.first_valid_index() == pd.Timestamp("2025-02-11")
    assert daily.last_valid_index() == pd.Timestamp("2025-02-10") + fs.MAX_REPORT_AGE


def test_dividends_are_added_back_to_past_prices():
    paid = np.array([100.0, 102.0, 99.0, 101.0, 98.0])
    dividends = np.array([0, 0, 2.0, 0, 3.0])
    closes = paid.copy()
    for day in (2, 4):  # as Yahoo adjusts
        closes[:day] *= 1 - dividends[day] / paid[day - 1]
    bars = pd.DataFrame({"Close": closes, "Dividends": dividends}, index=pd.bdate_range("2025-01-01", periods=5))
    assert fs.paid_prices(bars).tolist() == pytest.approx(paid)


def test_a_split_does_not_change_the_earnings_yield():
    days = pd.bdate_range("2025-02-11", periods=40)
    splits = np.zeros(40)
    splits[20] = 10.0
    # Yahoo states closes in today's shares, the report counted the old ones
    bars = pd.DataFrame({"Close": 5.0, "Dividends": 0.0, "Stock Splits": splits}, index=days)
    reports = facts(NetIncomeLoss=EARNINGS, WeightedAverageNumberOfDilutedSharesOutstanding=[
        row("2024-01-01", "2024-12-31", 4e6, "2025-02-10", "10-K")])
    signals = fs.compute_fundamental_signals(reports, bars)
    assert signals["earnings_yield"].tolist() == pytest.approx([100 / (4e6 * 10 * 5)] * 40)
    assert signals["gross_profitability"].isna().all()


def test_share_counts_in_thousands_or_millions_are_repaired():
    counts = pd.Series([4.31e9, 4.31e3, 4.2e6, 2.0e9])
    assert fs._single_shares(counts).tolist() == pytest.approx([4.31e9, 4.31e9, 4.2e9, 2.0e9])
    assert fs._single_shares(pd.Series([700.0, 710.0])).empty


def test_future_share_counts_do_not_change_earlier_unit_corrections():
    counts = pd.Series([4.3e3, 4.3e6, 4.2e3, 4.31e9])
    prefix = fs._single_shares(counts.iloc[:3])
    pd.testing.assert_series_equal(prefix, fs._single_shares(counts).iloc[:len(prefix)])
    assert prefix.tolist() == pytest.approx([4.3e6, 4.2e6])


def test_free_cash_flow_yield_uses_a_matched_filing_and_adjusts_for_splits():
    annual = ("2024-01-01", "2024-12-31")
    days = pd.bdate_range("2025-02-10", "2025-03-10")
    bars = pd.DataFrame({"Close": 5.0, "Stock Splits": 0.0}, index=days)
    bars.loc["2025-03-03", "Stock Splits"] = 2.0
    reports = facts(
        NetCashProvidedByUsedInOperatingActivities=[
            dict(row(*annual, 12e6, "2025-02-10", "10-K"), accn="original"),
            dict(row(*annual, 10e6, "2025-02-21", "10-K/A"), accn="amended"),
        ],
        PaymentsToAcquirePropertyPlantAndEquipment=[
            dict(row(*annual, 2e6, "2025-02-10", "10-K"), accn="original"),
            dict(row(*annual, 9e6, "2025-02-21", "10-K/A"), accn="other"),
            dict(row(*annual, 4e6, "2025-02-21", "10-K/A"), accn="amended"),
        ],
        CommonStockSharesOutstanding=[
            row(None, annual[1], 10e6, "2025-02-10", "10-K"),
        ],
    )
    signal = fs.compute_free_cash_flow_yield(reports, bars)
    assert pd.isna(signal.loc["2025-02-10"])
    assert (signal.loc["2025-02-11":"2025-02-21"] == 0.10).all()
    assert (signal.loc["2025-02-24":] == 0.06).all()


def test_free_cash_flow_yield_keeps_missing_inputs_unknown():
    annual = ("2024-01-01", "2024-12-31")
    bars = pd.DataFrame({"Close": [5.0]}, index=pd.DatetimeIndex(["2025-02-11"]))
    reports = facts(
        NetCashProvidedByUsedInOperatingActivities=[
            row(*annual, 12e6, "2025-02-10", "10-K"),
        ],
        PaymentsToAcquirePropertyPlantAndEquipment=[
            row(*annual, 2e6, "2025-02-10", "10-K"),
        ],
    )
    assert fs.compute_free_cash_flow_yield(reports, bars).isna().all()
    reports["us-gaap"].update(facts(CommonStockSharesOutstanding=[
        row(None, annual[1], 10e6, "2025-02-10", "10-K"),
    ])["us-gaap"])
    reports["us-gaap"].pop("PaymentsToAcquirePropertyPlantAndEquipment")
    assert fs.compute_free_cash_flow_yield(reports, bars).isna().all()


class Response:
    def __init__(self, status, content=None):
        self.status_code, self.content = status, json.dumps(content).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def iter_content(self, chunk_size):
        return (self.content[i:i + chunk_size] for i in range(0, len(self.content), chunk_size))

    def raise_for_status(self):
        pass


def test_reports_are_downloaded_once_and_without_personal_details(monkeypatch, tmp_path):
    calls = []

    def get(url, headers, timeout, *, allow_redirects, stream, hooks):
        assert allow_redirects is False and stream is True
        assert callable(hooks["response"])
        calls.append((url, headers["User-Agent"]))
        if url == sec_edgar.TICKERS_URL:
            return Response(200, {"0": {"cik_str": 7, "ticker": "BRK-B"}})
        return Response(200, {"facts": {"us-gaap": {}}})

    monkeypatch.setattr(sec_edgar.requests, "get", get)
    monkeypatch.setattr(sec_edgar, "REQUEST_INTERVAL", 0)
    for _ in range(2):
        client = sec_edgar.EdgarClient(cache_dir=tmp_path)
        assert client.company_facts("BRK.B") == {"us-gaap": {}}
        assert client.company_facts("NONE") is None
    assert [url for url, _ in calls] == [sec_edgar.TICKERS_URL, sec_edgar.FACTS_URL.format(cik=7)]
    assert all("@" not in agent for _, agent in calls)


def test_the_list_of_companies_has_one_share_each_and_no_funds(monkeypatch, tmp_path):
    names = [(1, "GOOGL", "Alphabet"), (2, "AAA", "A"), (2, "AAB", "A"), (3, "SPY", "SPDR S&P 500"),
             (4, "BBB-PA", "B"), (4, "BBB", "B"), (5, "CCCYY", "C")]
    content = {str(i): dict(zip(("cik_str", "ticker", "title"), name, strict=True))
               for i, name in enumerate(names)}
    monkeypatch.setattr(sec_edgar.requests, "get", lambda *_, **__: Response(200, content))
    assert sec_edgar.EdgarClient(cache_dir=tmp_path).largest_companies(9) == ["GOOGL", "AAA", "BBB"]


@pytest.mark.parametrize("status", [403, 429])
def test_a_refusal_stops_instead_of_asking_again(monkeypatch, tmp_path, status):
    monkeypatch.setattr(sec_edgar.requests, "get", lambda *_, **__: Response(status))
    with pytest.raises(sec_edgar.EdgarRefusedError):
        sec_edgar.EdgarClient(cache_dir=tmp_path).company_facts("AAPL")
    assert not list(tmp_path.iterdir())


def test_edgar_closes_redirect_before_reading_the_body(monkeypatch, tmp_path):
    response = requests.Response()
    response.status_code = 302
    response.headers["Location"] = "https://redirect.test/company_tickers.json"
    response.raw = Mock()
    send = Mock(return_value=response)
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)

    with pytest.raises(sec_edgar.EdgarRefusedError, match="302"):
        sec_edgar.EdgarClient(cache_dir=tmp_path).company_facts("AAPL")

    send.assert_called_once()
    assert send.call_args.args[0].url == sec_edgar.TICKERS_URL
    response.raw.read.assert_not_called()
    response.raw.stream.assert_not_called()
    response.raw.close.assert_called_once()
    assert not list(tmp_path.iterdir())


def test_oversized_edgar_response_is_not_cached(monkeypatch, tmp_path):
    monkeypatch.setattr(sec_edgar, "MAX_JSON_BYTES", 8)
    monkeypatch.setattr(sec_edgar.requests, "get", lambda *_, **__: Response(200, {"too": "large"}))
    with pytest.raises(ValueError, match="size limit"):
        sec_edgar.EdgarClient(cache_dir=tmp_path).company_facts("AAPL")
    assert not list(tmp_path.iterdir())
