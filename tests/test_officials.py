"""Officials' disclosures: excerpts of the real reports, and the portfolio rebuilt."""
from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from src.investors import house, oge, officials, people

FIX = Path(__file__).parent / "fixtures" / "officials"


def _text(name):
    return (FIX / name).read_text()


def test_house_trades_with_wrapped_names_and_amounts():
    rows, bad = house.trades(_text("house_trades.txt"), date(2026, 1, 23))
    assert bad == 0
    first = rows[1]
    assert (first["symbol"], first["kind"], first["side"], first["traded"], first["low"], first["high"], first["owner"]) == (
        "GOOGL", "stock", "buy", date(2026, 1, 16), 500001, 1000000, "SP")
    assert [r["side"] for r in rows if r["symbol"] == "AMZN"] == ["buy", "sell_partial", "buy"]
    assert next(r for r in rows if r["symbol"] == "AMZN")["kind"] == "option"


def test_house_holdings():
    rows = house.holdings(_text("house_annual.txt"))
    got = {(r["symbol"], r["kind"]): (r["low"], r["high"]) for r in rows}
    assert got[("AAPL", "stock")] == (5000001, 25000000)
    assert got[("AAPL", "option")] == (250001, 500000)
    assert got[("T", "stock")] == (100001, 250000)
    assert not any("Vineyard" in r["asset"] or "Checking" in r["asset"] for r in rows)
    # Broadcom's expired calls are listed at "None": not a holding.
    assert ("AVGO", "option") not in got


def test_a_house_name_split_by_a_page_break():
    text = ("SP Tempus AI, Inc. - Class A Common P 01/16/2026 01/16/2026 $50,001 -\nStock (TEM)ID Owner Asset Transaction Date\n"
            "Type Date Gains >\n$200?\n[ST] $100,000\nF S: New")
    [r], bad = house.trades(text, date(2026, 1, 23))
    assert (r["symbol"], r["kind"], bad) == ("TEM", "stock", 0)


@pytest.mark.parametrize("word,want", [("salo", "sell"), ("sale", "sell"), ("Durchaso", "buy"), ("purchase", "buy"), ("exchange", "exchange"),
                                       ("yes", None), ("mortgage", None)])
def test_the_scanned_word_for_a_side(word, want):
    assert oge.side(word) == want


@pytest.mark.parametrize("text,want", [("no $15 001 -$50 000", (15001, 50000)), ("Yos $50.001 -$100.000", (50001, 100000)),
                                       ("no S15,001 -$50 000", (15001, 50000)), ("Yes $15,001 - $$0.000", None),
                                       ("Yes $15,001 - $100,000", None), ("no", None)])
def test_an_amount_must_be_one_of_the_forms_own(text, want):
    assert oge.amount(text) == want


def test_reading_a_scan():
    rows, _ = oge.read(_text("oge_scan_ocr.txt"), date(2026, 9, 22))
    by = {r["line"]: r for r in rows}
    assert (by[629]["asset"], by[629]["side"], by[629]["traded"], by[629]["low"]) == ("PATRICK INDS INC", "sell", date(2026, 7, 29), 15001)
    assert by[302]["asset"] == "NVIDIA CORP" and by[302]["side"] == "buy"
    assert by[299]["kind"] == "bond"
    # "7129/2026" is not a date: the row is counted, not guessed.
    assert 635 not in by


def test_two_readings_fill_each_others_gaps():
    filed = date(2026, 9, 22)
    ours, theirs = oge.read(_text("oge_scan_ocr.txt"), filed), oge.read(_text("oge_scan_layer.txt"), filed)
    rows, unread = oge.merge(ours, theirs)
    assert 635 in {r["line"] for r in rows} and len(rows) > len(ours[0]) and unread >= 0


def test_two_readings_that_disagree_drop_the_row():
    a = {"line": 1, "asset": "KO", "side": "buy", "traded": date(2026, 7, 1), "low": 1001}
    assert oge.merge(([a], 0), ([a | {"low": 15001}], 0)) == ([], 1)
    # The same trade under a misread line number is one trade.
    assert len(oge.merge(([a], 0), ([a | {"line": 7}], 0))[0]) == 1


def test_the_yearly_report():
    held, traded, _ = oge.annual(_text("oge_annual.txt"))
    assert any(h["asset"] == "NVIDIA CORP" and h["low"] == 1000001 for h in held)
    assert any(t["asset"] == "METLIFE INC" and t["traded"] == date(2025, 5, 15) and t["side"] == "buy" for t in traded)
    assert oge.trump_media(_text("oge_annual.txt")) == 114_750_000


def test_names_find_their_ticker():
    find = oge.tickers({"PATRICK INDS INC": ("PATK", 1), "ALPHABET INC CL A": ("GOOGL", 5), "ALPHABET INC CL C": ("GOOG", 4),
                        "Tesla Motors, Inc.": ("TSLA", 9), "KROGER CO": ("KR", 1), "AMERICAN AIRLS": ("AAL", 1), "META PLATFORMS INC CL A": ("META", 3)})
    assert [find(n) for n in ("PATRICK INDS INC", "ALPHABET INC CLA", "ALPHABET INC CL C", "TESLAMOTORSINC", "THEKROGERCO", "META PLATFORMS INC CLA",
                              "3M CO", "NOBODY LTD")] == ["PATK", "GOOGL", "GOOG", "TSLA", "KR", "META", "MMM", ""]


T = date(2026, 12, 24)
PRICE = {"A": 10.0, "B": 100.0}


def _rebuild(holdings, trades, start=date(2025, 12, 31)):
    h = [{"symbol": s, "asset": s, "kind": "stock", "as_of": start, "low": lo, "high": hi, "shares": n, "owner": ""} for s, lo, hi, n in holdings]
    t = [{"symbol": s, "asset": s, "kind": k, "side": side, "traded": d, "low": lo, "high": hi, "owner": "", "whole": True}
         for s, k, side, d, lo, hi in trades]
    return {r["symbol"]: r for r in officials.rebuild(h, t, lambda s, d: PRICE.get(s), T)}


def test_rebuilding_a_portfolio():
    got = _rebuild([("A", 15001, 50000, None), ("B", 50001, 100000, None)],
                   [("A", "stock", "buy", date(2026, 2, 1), 1001, 15000), ("B", "stock", "sell", date(2026, 3, 1), 15001, 50000)])
    assert set(got) == {"A"}                               # B was sold whole
    assert got["A"]["value"] == pytest.approx(40501) and got["A"]["value_low"] == pytest.approx(16002)
    assert got["A"]["value_high"] == pytest.approx(65000)


def test_options_and_part_sales():
    got = _rebuild([("A", 50001, 100000, None)], [("A", "stock", "sell_partial", date(2026, 2, 1), 15001, 50000),
                                                 ("A", "option", "buy", date(2026, 2, 1), 100001, 250000)])
    assert got["A"]["value"] == pytest.approx(75000.5 - 32500.5)


def test_exact_shares_beat_a_range():
    assert _rebuild([("A", 50000001, None, 1000.0)], [])["A"]["value"] == 10000


def test_how_purchases_did():
    trades = [{"symbol": "A", "kind": "stock", "side": "buy", "traded": date(2026, 6, 1)}, {"symbol": "A", "kind": "stock", "side": "sell", "traded": T}]
    got = officials.buys_since(trades, lambda s, d: 12.0 if d == T else 10.0, lambda d: 105.0 if d == T else 100.0, T)
    assert got["n"] == 1 and got["ret"] == pytest.approx(20) and got["excess"] == pytest.approx(15) and got["beat"] == 100


def test_wikipedia_titles_are_followed():
    got = people.resolve({"query": {"redirects": [{"from": "Kenneth C. Griffin", "to": "Ken Griffin"}],
                                    "pages": {"1": {"title": "Ken Griffin", "pageimage": "Ken_G.jpg"}, "-1": {"title": "Nobody", "missing": ""}}}})
    assert got["Kenneth C. Griffin"] == ("Ken Griffin", "Ken G.jpg") and "Nobody" not in got


def _t(doc, filed, status="new", **x):
    return {"symbol": "NVDA", "asset": "NVIDIA", "side": "buy", "traded": date(2022, 3, 1), "owner": "SP", "low": 1001, "high": 15000,
            "doc_id": doc, "filed": filed, "status": status} | x


def test_an_amended_report_takes_the_place_of_the_first_and_a_deleted_one_removes_it():
    first, fixed = _t("a", date(2022, 3, 20)), _t("b", date(2022, 6, 1), "amended", low=15001, high=50000)
    other = _t("a", date(2022, 3, 20), symbol="AAPL")
    assert officials.once([first, other, fixed], []) == [other, fixed]
    assert officials.once([first, other, _t("b", date(2022, 6, 1), "deleted")], []) == [other]
    # Two new reports of the same trade are two trades.
    assert len(officials.once([first, _t("c", date(2022, 4, 1))], [])) == 2


def test_a_yearly_report_counts_instead_of_the_periodic_ones_only_when_it_was_read():
    told, again = _t("p", date(2022, 3, 20)), _t("y", date(2023, 5, 15))
    later = _t("q", date(2023, 2, 1), traded=date(2023, 1, 5))
    year = {"doc_id": "y", "kind": "annual", "as_of": date(2022, 12, 31), "rows_read": 100, "rows_unread": 0}
    assert officials.once([told, again, later], [year]) == [again, later]
    assert officials.once([told, again, later], [year | {"rows_unread": 10}]) == [told, later]


def test_a_yearly_trade_that_cannot_be_read_is_counted():
    held, traded, unread = oge.annual("1 APPLE INC purchase 01/05/2025 $1,001 - $15,000\n2 NVIDIA CORP sale 13/45/2025 $1,001 - $15,000\n"
                                      "3 VISA INC purchase 01/06/2025 $1,0")
    assert (len(held), len(traded), unread) == (0, 1, 2)


def test_house_status_is_read():
    text = _text("house_trades.txt").replace("F S: New", "F S: Amended", 1)
    rows, _ = house.trades(text, date(2026, 1, 23))
    assert [r["status"] for r in rows][:2] == ["amended", "new"]
