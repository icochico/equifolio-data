"""Macro series (spec 2026-11-03): catalog, the vintage rule, and each source's parser."""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

from src.ingest import macro_series as ms

FIXTURES = Path(__file__).parent / "fixtures" / "macro"


def FIX(name: str) -> str:
    return (FIXTURES / name).read_text()


def test_series_ids_are_unique_and_cover_the_spec():
    ids = set(ms.SERIES)
    for i in ("ust_par_1m", "ust_par_3m", "ust_par_10y", "ust_par_30y", "ust_real_10y", "effr",
              "fomc_target_lo", "fomc_target_hi", "cpi", "cpi_core", "cpi_nsa", "unrate", "payrolls",
              "ppi_fd", "jolts_openings", "gdp_real_saar", "gdp_nominal", "pce_price",
              "pce_core_price", "retail_sales", "housing_starts", "claims_initial"):
        assert i in ids
    assert len([i for i in ids if i.startswith("ust_par_")]) == 14
    assert {i for i in ids if i.startswith("ust_real_")} == \
        {f"ust_real_{m}" for m in ("5y", "7y", "10y", "20y", "30y")}
    assert all(s.id == k for k, s in ms.SERIES.items())


def test_pick_vintage_before_and_after_a_revision():
    rows = [(date(2026, 9, 1), date(2026, 10, 15), 3.0), (date(2026, 9, 1), date(2026, 11, 14), 3.1)]
    assert ms.pick_vintage(rows, date(2026, 11, 1)) == {date(2026, 9, 1): 3.0}
    assert ms.pick_vintage(rows, None) == {date(2026, 9, 1): 3.1}
    assert ms.pick_vintage(rows, date(2026, 10, 1)) == {}


def test_vintage_is_the_eastern_date():
    o = ms.Obs("cpi", date(2026, 9, 1), 3.0, datetime(2026, 10, 16, 2, 0), True)
    assert o.vintage == date(2026, 10, 15)


def test_estimated_release_for_a_monthly_series():
    # CPI lag 13 days after month end, 08:30 ET (EDT, UTC-4) -> 12:30 UTC
    assert ms.estimated_release("cpi", date(2026, 9, 1)) == datetime(2026, 10, 13, 12, 30)


def test_estimated_release_for_a_quarter_counts_from_quarter_end():
    # GDP lag 28 days after 2026-09-30, 08:30 EDT
    assert ms.estimated_release("gdp_real_saar", date(2026, 7, 1)) == datetime(2026, 10, 28, 12, 30)


def test_catalog_rows_carry_a_credit_per_series():
    rows = ms.catalog_rows()
    assert len(rows) == len(ms.SERIES)
    assert all(r[-1] for r in rows)
