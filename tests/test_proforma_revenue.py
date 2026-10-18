"""Pro forma revenue pairs, read one filing at a time from companyfacts."""
from __future__ import annotations

import pytest

from src.transform.proforma_revenue import pairs


def _pt(start, end, val, accn, filed, form="10-K"):
    return {"start": start, "end": end, "val": val, "accn": accn, "filed": filed,
            "form": form, "fp": "FY"}


def _cf(*pts):
    return {"facts": {"us-gaap": {"BusinessAcquisitionsProFormaRevenue": {"units": {"USD": list(pts)}}}}}


def test_the_pair_is_the_two_latest_years_of_one_filing():
    # Armstrong World Industries, 10-K filed 2026-02-24: three years of pro forma.
    cf = _cf(_pt("2023-01-01", "2023-12-31", 1_431_200_000, "A2", "2026-02-24"),
             _pt("2024-01-01", "2024-12-31", 1_522_800_000, "A2", "2026-02-24"),
             _pt("2025-01-01", "2025-12-31", 1_628_500_000, "A2", "2026-02-24"))
    assert pairs(cf) == [{"accession": "A2", "filed": "2026-02-24", "fy_end": "2025-12-31",
                          "pf_current": 1_628_500_000.0, "pf_prior": 1_522_800_000.0}]


def test_a_later_filings_prior_year_never_pairs_with_an_earlier_filings_current_year():
    # The FY2024 10-K states only its own year; the FY2025 10-K restates 2024 for
    # a different acquisition. Mixing A1's 2024 with A2's 2025 is two hypotheticals.
    cf = _cf(_pt("2024-01-01", "2024-12-31", 1000.0, "A1", "2025-02-20"),
             _pt("2024-01-01", "2024-12-31", 1400.0, "A2", "2026-02-24"),
             _pt("2025-01-01", "2025-12-31", 1500.0, "A2", "2026-02-24"))
    assert [(r["accession"], r["pf_current"], r["pf_prior"]) for r in pairs(cf)] == [("A2", 1500.0, 1400.0)]


def test_quarterly_durations_and_quarterly_forms_are_ignored():
    cf = _cf(_pt("2025-04-01", "2025-06-30", 400.0, "Q1", "2025-08-01", form="10-Q"),
             _pt("2024-04-01", "2024-06-30", 380.0, "Q1", "2025-08-01", form="10-Q"),
             _pt("2025-01-01", "2025-06-30", 800.0, "K1", "2026-02-01"),
             _pt("2024-01-01", "2024-12-31", 1500.0, "K1", "2026-02-01"))
    assert pairs(cf) == []


def test_two_figures_for_one_year_in_one_filing_are_ambiguous():
    # Two acquisitions disclosed separately, both undimensioned in companyfacts.
    cf = _cf(_pt("2024-01-01", "2024-12-31", 1400.0, "A2", "2026-02-24"),
             _pt("2025-01-01", "2025-12-31", 1500.0, "A2", "2026-02-24"),
             _pt("2025-01-01", "2025-12-31", 1700.0, "A2", "2026-02-24"))
    assert pairs(cf) == []


def test_a_52_53_week_year_pairs():
    cf = _cf(_pt("2024-06-30", "2025-06-28", 1200.0, "V", "2026-08-13"),
             _pt("2025-06-29", "2026-06-27", 1600.0, "V", "2026-08-13"))
    assert [r["fy_end"] for r in pairs(cf)] == ["2026-06-27"]


def test_no_tag_no_pairs():
    assert pairs({"facts": {"us-gaap": {}}}) == [] and pairs({}) == []


_CF_WITH_PF = {"cik": 7431, "facts": {"us-gaap": {
    "Revenues": {"units": {"USD": [
        {"start": "2025-01-01", "end": "2025-12-31", "fp": "FY", "fy": 2025, "form": "10-K",
         "filed": "2026-02-24", "accn": "A2", "val": 1_600_000_000}]}},
    "BusinessAcquisitionsProFormaRevenue": {"units": {"USD": [
        _pt("2024-01-01", "2024-12-31", 1_522_800_000, "A2", "2026-02-24"),
        _pt("2025-01-01", "2025-12-31", 1_628_500_000, "A2", "2026-02-24")]}}}}}


def test_the_edgar_ingest_writes_the_pairs_beside_financials_std(tmp_path, monkeypatch):
    pl = pytest.importorskip("polars")
    monkeypatch.setattr("src.transform.normalize._fetch", lambda cik: _CF_WITH_PF)
    from src.ingest.edgar import ingest_fundamentals

    ingest_fundamentals([{"cik": "7431", "ticker": "AWI"}], "2026-10-17", state={},
                        data_dir=str(tmp_path), keep_bronze=False)
    files = sorted((tmp_path / "silver" / "proforma_revenue" / "dt=2026-10-17").glob("*.parquet"))
    df = pl.read_parquet(files[0])
    assert df["symbol"].to_list() == ["AWI"] and df["cik"].to_list() == [7431]
    assert df["pf_current"].to_list() == [1_628_500_000.0]


def test_an_unchanged_company_writes_no_pairs(tmp_path, monkeypatch):
    monkeypatch.setattr("src.transform.normalize._fetch", lambda cik: _CF_WITH_PF)
    from src.ingest.edgar import ingest_fundamentals

    ingest_fundamentals([{"cik": "7431", "ticker": "AWI"}], "2026-10-17",
                        state={"AWI": "2026-02-24"}, data_dir=str(tmp_path), keep_bronze=False)
    assert not list((tmp_path / "silver" / "proforma_revenue").glob("**/*.parquet"))


def test_the_dataset_loads_into_its_table():
    from src.load.clickhouse import DATASET_TABLE
    assert DATASET_TABLE["proforma_revenue"] == "proforma_revenue"


def test_pro_forma_pairs_do_not_count_as_ownership_data_in_the_realtime_poll():
    from src.runtime import FUNDAMENTALS_DATASETS
    assert {"financials_std", "proforma_revenue"} <= FUNDAMENTALS_DATASETS
    assert "institutional_holdings" not in FUNDAMENTALS_DATASETS
