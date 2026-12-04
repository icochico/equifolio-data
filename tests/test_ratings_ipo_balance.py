"""Ratings read a new listing's balance after its offering, as the valuation
snapshot does (compute._ipo_balance_sql). Anthropic's 30 September balance has
equity of -$149.9bn and $131.8bn of cash and investments; after the offering
and the option, $141.1bn and $244.6bn. Its Health rating priced
book-to-market at -0.10 against +0.095."""
from __future__ import annotations

import re
from datetime import date

import pytest

from src.transform.ratings import features as F
from tests.test_ratings_features import monthly, store

IPO = date(2026, 11, 19)
SHARES = 12_519_801_316
SEPT = {"cash_and_equivalents": 95.562e9, "short_term_investments": 36.283e9,
        "total_assets": 154.320e9, "total_liabilities": 146.683e9,
        "debt_noncurrent": 130.502e9, "stockholders_equity": -149.873e9,
        "current_liabilities": 11.671e9}
ADJUSTED = {"cash_and_equivalents": 208.317e9, "short_term_investments": 36.283e9,
            "total_assets": 267.049e9, "total_liabilities": 125.913e9,
            "debt_noncurrent": 109.742e9, "stockholders_equity": 141.100e9}


def _ant(adjusted: bool = True):
    rows = [("ANT", "fs", "quarterly", date(2026, 9, 30), f, v, IPO) for f, v in SEPT.items()]
    rows.append(("ANT", "fs", "quarterly", IPO, "shares_outstanding", float(SHARES), IPO))
    if adjusted:
        # As `fs_facts_sql` returns them: balance observations at the IPO.
        rows += [("ANT", "fs", "instant", IPO, f, v, IPO) for f, v in ADJUSTED.items()]
    px = monthly("ANT", date(2026, 11, 30), 1, lambda i: 118.815)
    return F.features_at(store(rows, px, sic={"ANT": "7372"}), date(2026, 12, 3),
                         ratio_lag_days=0).row(0, named=True)


def test_book_to_market_is_on_the_balance_after_the_offering():
    f = _ant()
    assert f["mcap"] == pytest.approx(1_487.5e9, rel=1e-4)
    assert f["book_to_market"] == pytest.approx(141.1 / 1_487.5, abs=5e-4)     # +0.095
    assert f["cash_and_equivalents"] + f["short_term_investments"] == pytest.approx(244.6e9)
    # A line the prospectus does not restate stays September's.
    assert f["current_liabilities"] == pytest.approx(11.671e9)


def test_without_it_the_september_balance_stands():
    f = _ant(adjusted=False)
    assert f["book_to_market"] == pytest.approx(-149.873 / 1_487.5, abs=5e-4)


def test_a_later_filing_takes_over_by_date():
    rows = [("ANT", "fs", "instant", IPO, "stockholders_equity", 141.1e9, IPO),
            ("ANT", "fs", "annual", date(2026, 12, 31), "stockholders_equity", 150e9,
             date(2027, 2, 25)),
            ("ANT", "fs", "quarterly", IPO, "shares_outstanding", float(SHARES), IPO)]
    px = monthly("ANT", date(2027, 2, 28), 1, lambda i: 118.815)
    f = F.features_at(store(rows, px, sic={"ANT": "7372"}), date(2027, 3, 2),
                      ratio_lag_days=0).row(0, named=True)
    assert f["stockholders_equity"] == 150e9



def _session():
    pytest.importorskip("chdb")
    from chdb import session as chs
    s = chs.Session()
    s.query("CREATE TABLE financials_std (symbol String, period_type String, period_end Date, "
            "field String, value Float64, filed Date, first_filed Date, tag String) "
            "ENGINE=ReplacingMergeTree ORDER BY (symbol, period_end, period_type, field, filed)")
    s.query("CREATE TABLE prospectus_financials (symbol String, ipo_date Date, source String, "
            "period_end Date, period_type String, field String, value Float64, as_of Date) "
            "ENGINE=ReplacingMergeTree(as_of) ORDER BY (symbol, field, period_type, period_end)")
    s.query("INSERT INTO financials_std VALUES "
            "('ANT','quarterly','2026-09-30','stockholders_equity',-149.873e9,'2026-11-19',"
            "'2026-11-19','prospectus:0001628280-26-074944')")
    pf = []
    for sym in ("ANT", "OLD"):
        ipo = "2026-11-19" if sym == "ANT" else "2019-05-10"
        pf += [f"('{sym}','{ipo}','424B4 as adjusted + 8-K option','{ipo}','instant','{f}',{v},"
               "'2026-12-02')" for f, v in ADJUSTED.items()]
    # The share count and the statements are not the as-adjusted balance.
    pf += ["('ANT','2026-11-19','424B4 capitalization + 8-K option','2026-11-19','instant',"
           f"'shares_outstanding',{SHARES},'2026-12-02')",
           "('ANT','2026-11-19','424B4','2026-09-30','instant','stockholders_equity',"
           "-149.873e9,'2026-12-02')"]
    s.query("INSERT INTO prospectus_financials VALUES " + ",".join(pf))
    return s


def _run(s, since: date, fields: list[str]) -> list[tuple]:
    params = {"s": since.isoformat(), "f": fields}

    def sub(m):
        v = params[m.group(1)]
        return "[" + ",".join(f"'{x}'" for x in v) + "]" if isinstance(v, list) else f"'{v}'"
    out = str(s.query(re.sub(r"\{(\w+):[\w()]+\}", sub, F.fs_facts_sql()), "TabSeparated")).strip()
    return sorted(tuple(ln.split("\t")) for ln in out.splitlines())


def test_the_facts_query_reads_the_as_adjusted_balance_of_a_bridged_listing():
    s = _session()
    try:
        got = _run(s, date(2025, 1, 1), F.FS_FIELDS)
    finally:
        s.close()
    ipo = [r for r in got if r[3] == "2026-11-19"]
    assert {(r[0], r[1], r[2], r[4], float(r[5]), r[6]) for r in ipo} == {
        ("ANT", "fs", "instant", f, v, "2026-11-19") for f, v in ADJUSTED.items()}
    # A listing never bridged (a backfilled IPO) keeps its filed history.
    assert not [r for r in got if r[0] == "OLD"]
    # The bridged September row still comes from financials_std.
    assert ("ANT", "fs", "quarterly", "2026-09-30", "stockholders_equity", "-149873000000",
            "2026-11-19") in got


def test_only_the_fields_asked_for():
    s = _session()
    try:
        got = _run(s, date(2025, 1, 1), F.SHARE_FIELDS)
    finally:
        s.close()
    assert got == []
