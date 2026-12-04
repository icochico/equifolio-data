"""A new listing's prospectus statements, bridged into financials_std.

Every reader but /v1/fundamentals reads financials_std, so until the company's
first 10-K a new listing had no ratios, growth, margins or market value. The
figures here are Anthropic's, from its 424B4 and the 8-K that closed the
underwriters' option."""
from __future__ import annotations

from datetime import date

from src.transform.prospectus_financials import bridge_rows

ACC = "0001628280-26-074944"
IPO = date(2026, 11, 19)
CIK = 2130357


def _row(source: str, end: date, months: int, field: str, value: float, symbol: str = "ANT",
         ptype: str | None = None, filed: date = IPO) -> dict:
    """One prospectus_financials row as `rows_for` writes it."""
    if ptype is None:
        ptype = {12: "annual", 3: "quarterly", 0: "instant"}.get(months, f"ytd{months}")
    return {"symbol": symbol, "cik": CIK, "accession": ACC, "ipo_date": IPO, "source": source,
            "period_end": end, "months": months, "period_type": ptype, "field": field,
            "value": value, "filed": filed, "first_filed": filed}


ANT = [
    _row("424B4", date(2023, 12, 31), 12, "revenue", 41e6),
    _row("424B4", date(2024, 12, 31), 12, "revenue", 386e6),
    _row("424B4", date(2025, 12, 31), 12, "revenue", 4_585e6),
    _row("424B4", date(2025, 12, 31), 12, "operating_cash_flow", -2_637e6),
    _row("424B4", date(2025, 9, 30), 9, "revenue", 2_545e6),
    _row("424B4", date(2026, 9, 30), 9, "revenue", 33_242e6),
    _row("424B4", date(2025, 12, 31), 0, "total_assets", 24_661e6),
    _row("424B4", date(2026, 9, 30), 0, "total_assets", 154_320e6),
    _row("424B4 quarterly", date(2025, 12, 31), 3, "revenue", 2_040e6),
    _row("424B4 quarterly", date(2026, 9, 30), 3, "revenue", 16_956e6),
    _row("424B4 as adjusted + 8-K option", IPO, 0, "total_assets", 267_049e6),
    _row("424B4 as adjusted + 8-K option", IPO, 0, "cash_and_equivalents", 208_317e6),
    _row("424B4 capitalization + 8-K option", IPO, 0, "shares_outstanding", 12_519_801_316),
    _row("10-Q", date(2027, 6, 30), 6, "operating_cash_flow", 9e9, filed=date(2027, 8, 10)),
]


def _by(out: list[dict]) -> dict[tuple, dict]:
    return {(r["statement"], r["period_end"], r["period_type"], r["field"]): r for r in out}


def test_an_annual_flow_is_the_fiscal_year():
    r = _by(bridge_rows(ANT))[("income", date(2025, 12, 31), "annual", "revenue")]
    assert r == {"symbol": "ANT", "cik": CIK, "statement": "income",
                 "period_end": date(2025, 12, 31), "period_type": "annual", "fy": 2025, "fp": "FY",
                 "field": "revenue", "value": 4_585e6,
                 "filed": IPO, "first_filed": IPO, "map_version": "prospectus",
                 "tag": f"prospectus:{ACC}"}


def test_every_year_the_prospectus_gives_is_bridged():
    got = {k[1].year: r["value"] for k, r in _by(bridge_rows(ANT)).items()
           if k[0] == "income" and k[2] == "annual" and k[3] == "revenue"}
    assert got == {2023: 41e6, 2024: 386e6, 2025: 4_585e6}


def test_a_cash_flow_line_is_on_the_cash_flow_statement():
    r = _by(bridge_rows(ANT))[("cashflow", date(2025, 12, 31), "annual", "operating_cash_flow")]
    assert r["value"] == -2_637e6


def test_a_quarter_from_the_quarterly_table_is_tagged_as_such():
    out = _by(bridge_rows(ANT))
    r = out[("income", date(2026, 9, 30), "quarterly", "revenue")]
    assert (r["value"], r["fy"], r["fp"]) == (16_956e6, 2026, "Q3")
    assert r["tag"] == f"prospectus:{ACC}:quarterly"
    assert out[("income", date(2025, 12, 31), "quarterly", "revenue")]["fp"] == "Q4"


def test_a_year_end_balance_is_annual():
    r = _by(bridge_rows(ANT))[("balance", date(2025, 12, 31), "annual", "total_assets")]
    assert (r["value"], r["fy"], r["fp"]) == (24_661e6, 2025, "FY")


def test_an_interim_balance_is_quarterly():
    out = _by(bridge_rows(ANT))
    r = out[("balance", date(2026, 9, 30), "quarterly", "total_assets")]
    assert (r["value"], r["fy"], r["fp"]) == (154_320e6, 2026, "Q3")
    assert ("balance", date(2026, 9, 30), "annual", "total_assets") not in out


def test_the_share_count_is_a_cover_row_at_the_listing():
    r = _by(bridge_rows(ANT))[("dei", IPO, "quarterly", "shares_outstanding")]
    assert r["value"] == 12_519_801_316
    assert (r["fy"], r["fp"], r["filed"], r["first_filed"]) == (2026, "Q4", IPO, IPO)


def test_the_as_adjusted_balance_is_not_a_period():
    out = bridge_rows(ANT)
    assert [r["field"] for r in out if r["period_end"] == IPO] == ["shares_outstanding"]
    assert all(r["value"] not in (267_049e6, 208_317e6) for r in out)


def test_no_year_to_date_flow_is_bridged():
    out = bridge_rows(ANT)
    assert {r["period_type"] for r in out} == {"annual", "quarterly"}
    assert all(r["value"] not in (2_545e6, 33_242e6, 9e9) for r in out)


def test_a_figure_the_filings_already_carry_is_left_alone():
    filed = {("ANT", "income", date(2025, 12, 31), "annual", "revenue")}
    out = _by(bridge_rows(ANT, filed=filed))
    assert ("income", date(2025, 12, 31), "annual", "revenue") not in out
    # Only that figure: the quarter at the same date, and the year before, stay.
    assert ("income", date(2025, 12, 31), "quarterly", "revenue") in out
    assert ("income", date(2024, 12, 31), "annual", "revenue") in out


def test_a_field_financials_std_does_not_know_is_not_bridged():
    out = bridge_rows([_row("424B4", date(2025, 12, 31), 12, "net_income_parent", 1.0)])
    assert out == []


def test_a_june_year_from_the_prospectus_own_years():
    rows = [_row("424B4", date(2025, 6, 30), 12, "revenue", 100.0, symbol="JUN"),
            _row("424B4", date(2025, 6, 30), 0, "total_assets", 500.0, symbol="JUN"),
            _row("424B4", date(2025, 9, 30), 0, "total_assets", 600.0, symbol="JUN"),
            _row("424B4", date(2025, 9, 30), 3, "revenue", 30.0, symbol="JUN")]
    # The company profile says December; the prospectus's own year ends in June.
    out = _by(bridge_rows(rows, fye={"JUN": "1231"}))
    assert out[("income", date(2025, 6, 30), "annual", "revenue")]["fy"] == 2025
    assert out[("balance", date(2025, 6, 30), "annual", "total_assets")]["fp"] == "FY"
    q = out[("balance", date(2025, 9, 30), "quarterly", "total_assets")]
    assert (q["fy"], q["fp"]) == (2026, "Q1")
    assert out[("income", date(2025, 9, 30), "quarterly", "revenue")]["fp"] == "Q1"


def test_with_no_year_in_the_prospectus_the_profile_gives_the_year_end():
    rows = [_row("424B4", date(2025, 3, 31), 0, "total_assets", 500.0, symbol="MAR"),
            _row("424B4", date(2025, 6, 30), 0, "total_assets", 600.0, symbol="MAR")]
    out = _by(bridge_rows(rows, fye={"MAR": "0331"}))
    assert out[("balance", date(2025, 3, 31), "annual", "total_assets")]["fy"] == 2025
    q = out[("balance", date(2025, 6, 30), "quarterly", "total_assets")]
    assert (q["fy"], q["fp"]) == (2026, "Q1")


def test_a_52_53_week_year_end_early_in_the_month():
    # Fiscal 2025 ended on Saturday 4 October: it is the September year.
    rows = [_row("424B4", date(2025, 10, 4), 12, "revenue", 100.0, symbol="WK"),
            _row("424B4", date(2025, 10, 4), 0, "total_assets", 500.0, symbol="WK"),
            _row("424B4", date(2026, 1, 3), 0, "total_assets", 600.0, symbol="WK")]
    out = _by(bridge_rows(rows))
    assert out[("balance", date(2025, 10, 4), "annual", "total_assets")]["fy"] == 2025
    q = out[("balance", date(2026, 1, 3), "quarterly", "total_assets")]
    assert (q["fy"], q["fp"]) == (2026, "Q1")


def test_a_balance_late_in_the_fourth_quarter_is_not_the_year():
    # A January retailer with no year column and no profile defaults to
    # December; its 31 October balance is still not a year end.
    rows = [_row("424B4", date(2026, 10, 31), 0, "total_assets", 500.0, symbol="OCT")]
    out = _by(bridge_rows(rows))
    assert ("balance", date(2026, 10, 31), "annual", "total_assets") not in out
    q = out[("balance", date(2026, 10, 31), "quarterly", "total_assets")]
    assert (q["fy"], q["fp"]) == (2026, "Q4")


def test_a_balance_the_filings_carry_under_either_period_type_is_left_alone():
    # A 10-Q's comparative year-end balance is labelled quarterly.
    filed = {("ANT", "balance", date(2025, 12, 31), "quarterly", "total_assets")}
    out = _by(bridge_rows(ANT, filed=filed))
    assert ("balance", date(2025, 12, 31), "annual", "total_assets") not in out
    assert ("balance", date(2026, 9, 30), "quarterly", "total_assets") in out


def test_only_recent_listings_that_gave_rows_are_bridged():
    from src.transform.prospectus_financials import bridge_listings
    read = [("ANT", IPO, 111),
            # A backfill (`since`) reads IPOs long past: never bridged.
            ("OLD", date(2019, 5, 10), 40),
            # Read, but its prospectus gave nothing tonight: it keeps what it had.
            ("NIL", date(2026, 10, 1), 0)]
    assert bridge_listings(read, "2026-12-03") == ["ANT"]
    # The window is FETCH_WINDOW_DAYS, the daily run's own.
    assert bridge_listings([("EDGE", date(2025, 10, 29), 5)], "2026-12-03") == ["EDGE"]
    assert bridge_listings([("PAST", date(2025, 10, 28), 5)], "2026-12-03") == []


def test_a_quarter_of_cash_flow_is_bridged_where_the_prospectus_gives_one():
    # Anthropic's cash flow statements give years and nine months only, so it
    # has none; a prospectus with a three-month column does.
    rows = [_row("424B4", date(2026, 9, 30), 3, "operating_cash_flow", 7e9, symbol="CF")]
    r = _by(bridge_rows(rows))[("cashflow", date(2026, 9, 30), "quarterly", "operating_cash_flow")]
    assert (r["value"], r["fp"], r["tag"]) == (7e9, "Q3", f"prospectus:{ACC}")
