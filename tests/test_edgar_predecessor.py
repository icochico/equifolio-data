"""A redomiciled filer's history under its former CIK.

Marvell became Marvell Technology, Inc. (CIK 1835632) in April 2021; its 10-Ks
through fiscal 2021 were filed by Marvell Technology Group Ltd (CIK 1058057).
Only the new CIK was read, so its history began with the comparatives in its
first 10-K and ten-year figures had six years to work with.
"""
from __future__ import annotations

import polars as pl

from src.ingest.edgar import PREDECESSORS, ingest_fundamentals


def _cf(cik, years):
    pts = [{"start": f"{y - 1}-02-02", "end": f"{y}-01-31", "val": v, "fy": y, "fp": "FY",
            "form": "10-K", "filed": f"{y}-03-15"} for y, v in years.items()]
    return {"cik": cik, "facts": {"us-gaap": {
        "RevenueFromContractWithCustomerExcludingAssessedTax": {"units": {"USD": pts}}}}}


def test_the_former_cik_fills_the_years_the_current_one_does_not_report(tmp_path):
    assert PREDECESSORS["0001835632"] == ["0001058057"]
    facts = {"0001835632": _cf(1835632, {2021: 2969.1e6, 2026: 8194.6e6}),
             # The old CIK's own 2021 10-K says 2,968.9: the current filer's
             # restated comparative stands.
             "0001058057": _cf(1058057, {2019: 2866.0e6, 2021: 2968.9e6})}
    n, changed, _ = ingest_fundamentals([{"cik": 1835632, "ticker": "MRVL"}], "2026-10-30",
                                        data_dir=tmp_path, keep_bronze=False,
                                        fetch=lambda cik: facts[cik])
    assert changed == ["MRVL"]
    df = pl.read_parquet(tmp_path / "silver" / "financials_std" / "dt=2026-10-30" / "*.parquet")
    rev = {r["period_end"]: r for r in df.filter(pl.col("field") == "revenue").to_dicts()}
    assert rev["2019-01-31"]["value"] == 2866.0e6
    assert rev["2019-01-31"]["symbol"] == "MRVL" and rev["2019-01-31"]["cik"] == 1835632
    assert "CIK 1058057" in rev["2019-01-31"]["tag"]
    assert rev["2021-01-31"]["value"] == 2969.1e6


def test_a_missing_former_cik_does_not_cost_the_current_one(tmp_path):
    facts = {"0001835632": _cf(1835632, {2026: 8194.6e6})}

    def fetch(cik):
        return facts[cik]   # KeyError for the predecessor

    n, changed, _ = ingest_fundamentals([{"cik": 1835632, "ticker": "MRVL"}], "2026-10-30",
                                        data_dir=tmp_path, keep_bronze=False, fetch=fetch)
    assert changed == ["MRVL"] and n > 0


def test_a_reparse_from_bronze_keeps_the_former_cik_years(tmp_path):
    from src.ingest.reparse import reparse_partition

    facts = {"0001835632": _cf(1835632, {2026: 8194.6e6}),
             "0001058057": _cf(1058057, {2019: 2866.0e6})}
    ingest_fundamentals([{"cik": 1835632, "ticker": "MRVL"}], "2026-10-30",
                        data_dir=tmp_path, fetch=lambda cik: facts[cik])
    reparse_partition("2026-10-30", {"1835632": "MRVL"}, data_dir=tmp_path)
    df = pl.read_parquet(tmp_path / "silver" / "financials_std" / "dt=2026-10-30" / "*.parquet")
    assert set(df.filter(pl.col("field") == "revenue")["period_end"]) == {"2019-01-31", "2026-01-31"}
    assert set(df["symbol"]) == {"MRVL"}
