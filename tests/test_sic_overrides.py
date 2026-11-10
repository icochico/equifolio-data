"""Filers whose SEC SIC code says lender but whose business is not lending.

TeraWulf files under 6199 (Finance Services), a leftover of the IKONICS shell
it reverse-merged into; IREN, Coinbase and Strategy file there too. The SIC
alone made each a bank: sector "Finance & Real Estate", the book-value lens's
bank cohort, and "not rated: lender" on quality and health.
"""
from __future__ import annotations

from datetime import date

import polars as pl

from src.ingest import sic_overrides as S
from src.ingest.company_profile import parse_submission
from src.transform import book_lens as B
from src.transform.ratings import features as F

WULF, IREN, COIN, MSTR, AXP = 1083301, 1878848, 1679788, 1050446, 4962


def test_miners_exchanges_and_treasuries_are_listed_and_real_lenders_are_not():
    for cik in (WULF, IREN, COIN, MSTR):
        assert S.override_for(cik) is not None, cik
    for lender in (AXP, 1818874, 1647639, 1601712):  # AXP, SOFI, UPST, SYF
        assert S.override_for(lender) is None, lender


def test_every_entry_names_a_category_that_exists_and_a_non_financial_sic():
    assert len(S.OVERRIDES) > 50
    for cik, o in S.OVERRIDES.items():
        assert isinstance(cik, int) and cik > 0
        assert o.sector and o.industry and o.sic
        assert B.cohort_of(o.sic) == "", cik
        assert not (6000 <= int(o.sic) <= 6799), cik


def test_effective_sic_replaces_only_listed_filers():
    assert S.effective_sic(WULF, "6199") == "7374"
    assert S.effective_sic(AXP, "6199") == "6199"
    assert S.effective_sic(None, "6022") == "6022"
    assert S.effective_sic("1083301", "6199") == "7374", "a CIK may arrive as a string"


def test_effective_sics_maps_symbol_rows():
    rows = [("WULF", "6199", WULF), ("AXP", "6199", AXP), ("JPM", "6021", 19617)]
    assert S.effective_sics(rows) == {"WULF": "7374", "AXP": "6199", "JPM": "6021"}


def test_profile_takes_the_override_sector_and_industry_but_keeps_the_filed_sic():
    p = parse_submission({"cik": WULF, "name": "TERAWULF INC.", "sic": "6199",
                          "sicDescription": "Finance Services", "tickers": ["WULF"]})
    assert p.sic == "6199"
    assert p.sector == "Technology"
    assert p.industry == "Bitcoin Mining & AI Data Centers"
    axp = parse_submission({"cik": AXP, "name": "AMERICAN EXPRESS CO", "sic": "6199",
                            "sicDescription": "Finance Services", "tickers": ["AXP"]})
    assert (axp.sector, axp.industry) == ("Finance & Real Estate", "Finance Services")


def _wulf_panel():
    """TeraWulf's balance sheet at 2026-09-30 as the book lens read it: equity
    $870.7M, intangibles $55.5M, 501.5M shares at $11.37 (WULF audit W7)."""
    rows = [
        {"symbol": "WULF", "field": "stockholders_equity", "pe": "2026-09-30",
         "period_type": "quarterly", "value": 870.682e6},
        {"symbol": "WULF", "field": "intangibles", "pe": "2026-09-30",
         "period_type": "quarterly", "value": 55.457e6},
        {"symbol": "WULF", "field": "net_income", "pe": "2025-12-31",
         "period_type": "annual", "value": -100e6},
    ]
    val = pl.DataFrame({"symbol": ["WULF"], "price": [11.37], "market_cap": [11.37 * 501.5e6]})
    return rows, val


def test_book_lens_puts_wulf_in_the_bank_cohort_on_its_filed_sic():
    rows, val = _wulf_panel()
    out = B.assemble(rows, {"WULF": "6199"}, val, date(2026, 11, 10))
    assert out["book_lens_cohort"].to_list() == ["bank"]


def test_book_lens_leaves_an_overridden_filer_out():
    rows, val = _wulf_panel()
    sic = S.effective_sics([("WULF", "6199", WULF)])
    out = B.assemble(rows, sic, val, date(2026, 11, 10))
    assert out.height == 0


def _lender_flag(sic: dict[str, str]) -> bool:
    row = ("WULF", "fs", "annual", date(2025, 12, 31), "revenue", 140e6, date(2026, 2, 27))
    schema = {"symbol": pl.Utf8, "source": pl.Utf8, "period_type": pl.Utf8, "dt": pl.Date,
              "metric": pl.Utf8, "value": pl.Float64, "known": pl.Date}
    facts = pl.DataFrame([row], schema=schema, orient="row")
    s = F.Store(facts=facts, sic=sic, guidance=pl.DataFrame(schema=F.GUIDANCE_SCHEMA))
    return F.features_at(s, date(2026, 6, 30), ratio_lag_days=0)["is_lender"][0]


def test_ratings_flag_wulf_as_a_lender_on_its_filed_sic_only():
    assert _lender_flag({"WULF": "6199"}) is True
    assert _lender_flag(S.effective_sics([("WULF", "6199", WULF)])) is False


def test_the_served_profile_corrects_a_row_stored_before_the_list():
    """A company_profiles row ingested before the list keeps the SIC's sector
    until it is re-fetched; the profile serves the listed one meanwhile, and
    `effective_sic` for equifolio-api's fair value."""
    assert S.served_classification(WULF, "6199", "Finance & Real Estate", "Finance Services") == (
        "Technology", "Bitcoin Mining & AI Data Centers", "7374")
    assert S.served_classification(AXP, "6199", "Finance & Real Estate", "Finance Services") == (
        "Finance & Real Estate", "Finance Services", "6199")


def test_the_profile_model_carries_effective_sic():
    from src.api.models import ProfileResponse
    p = ProfileResponse(symbol="WULF", sic="6199", effective_sic="7374").model_dump()
    assert p["effective_sic"] == "7374"
