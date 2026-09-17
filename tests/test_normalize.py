"""Normalization: tag fallback, component-sum, sign=abs, PIT restatement dedupe."""
from __future__ import annotations

import importlib

norm = importlib.import_module("src.transform.normalize")

CF = {
    "cik": 320193,
    "facts": {
        "us-gaap": {
            # "Revenues" is the 2nd fallback tag (ASC606 tag absent) -> tests ordering.
            "Revenues": {"units": {"USD": [
                {"end": "2023-12-31", "fp": "FY", "fy": 2023, "filed": "2024-02-01", "val": 100},
                # a LATER-filed restatement of the same period -> should win (PIT).
                {"end": "2023-12-31", "fp": "FY", "fy": 2023, "filed": "2024-11-01", "val": 110},
                {"end": "2024-03-31", "fp": "Q1", "fy": 2024, "filed": "2024-04-25", "val": 30},
            ]}},
            "NetIncomeLoss": {"units": {"USD": [
                {"end": "2023-12-31", "fp": "FY", "fy": 2023, "filed": "2024-02-01", "val": 20},
            ]}},
            # capex reported negative here -> sign:abs must flip it positive.
            "PaymentsToAcquirePropertyPlantAndEquipment": {"units": {"USD": [
                {"end": "2023-12-31", "fp": "FY", "fy": 2023, "filed": "2024-02-01", "val": -25},
            ]}},
            # no combined D&A tag -> component sum (8 + 3 = 11).
            "Depreciation": {"units": {"USD": [
                {"end": "2023-12-31", "fp": "FY", "fy": 2023, "filed": "2024-02-01", "val": 8},
            ]}},
            "AmortizationOfIntangibleAssets": {"units": {"USD": [
                {"end": "2023-12-31", "fp": "FY", "fy": 2023, "filed": "2024-02-01", "val": 3},
            ]}},
        },
        "dei": {
            "EntityCommonStockSharesOutstanding": {"units": {"shares": [
                {"end": "2023-12-31", "fp": "FY", "fy": 2023, "filed": "2024-02-01", "val": 1000},
            ]}},
        },
    },
}


def _index(rows):
    return {(r["field"], r["period_end"], r["period_type"]): r for r in rows}


def test_pit_restatement_keeps_latest_filed():
    idx = _index(norm.standardize_company(CF))
    assert idx[("revenue", "2023-12-31", "annual")]["value"] == 110.0  # not 100


def test_period_type_mapping():
    idx = _index(norm.standardize_company(CF))
    assert ("revenue", "2024-03-31", "quarterly") in idx
    assert idx[("revenue", "2024-03-31", "quarterly")]["value"] == 30.0


def test_sign_abs_flips_capex():
    idx = _index(norm.standardize_company(CF))
    assert idx[("capex", "2023-12-31", "annual")]["value"] == 25.0


def test_component_sum_for_da():
    idx = _index(norm.standardize_company(CF))
    row = idx[("depreciation_amortization", "2023-12-31", "annual")]
    assert row["value"] == 11.0
    assert "+" in row["tag"]  # component-sum tag label


def test_dei_shares_outstanding():
    idx = _index(norm.standardize_company(CF))
    assert idx[("shares_outstanding", "2023-12-31", "annual")]["value"] == 1000.0


def test_quarterly_flow_drops_year_to_date_duration():
    # Q2 reports a 3-month (Apr-Jun) AND a 6-month YTD (Jan-Jun) value, same fp/end.
    cf = {"cik": 1, "facts": {"us-gaap": {"Revenues": {"units": {"USD": [
        {"start": "2024-04-01", "end": "2024-06-30", "fp": "Q2", "fy": 2024,
         "filed": "2024-07-25", "val": 30},   # the 3-month quarter we want
        {"start": "2024-01-01", "end": "2024-06-30", "fp": "Q2", "fy": 2024,
         "filed": "2024-07-25", "val": 55},   # 6-month YTD -> must be dropped
    ]}}}}}
    idx = _index(norm.standardize_company(cf))
    assert idx[("revenue", "2024-06-30", "quarterly")]["value"] == 30.0


def test_annual_flow_keeps_full_year_not_a_partial():
    cf = {"cik": 1, "facts": {"us-gaap": {"Revenues": {"units": {"USD": [
        {"start": "2024-01-01", "end": "2024-12-31", "fp": "FY", "fy": 2024,
         "filed": "2025-02-01", "val": 120},  # full year -> kept
        {"start": "2024-10-01", "end": "2024-12-31", "fp": "FY", "fy": 2024,
         "filed": "2025-02-01", "val": 35},   # a 3-month slice tagged FY -> dropped
    ]}}}}}
    idx = _index(norm.standardize_company(cf))
    assert idx[("revenue", "2024-12-31", "annual")]["value"] == 120.0


def test_the_map_priority_wins_within_one_filing():
    """NVE Corporation files both `Revenues` (11,034,057) and
    `RevenueFromContractWithCustomerIncludingAssessedTax` (299,322 — one revenue
    stream) in the same 10-Q. `Revenues` is second in the map's fallback list and
    the fragment is fourth, but the dedupe sorted on `filed` alone, so sort
    stability handed the win to whichever tag came LAST — the exact inverse of
    the declared priority. The result was a 19%-margin business served at a
    2996% gross margin.
    """
    cf = {
        "cik": 724910,
        "facts": {
            "us-gaap": {
                "Revenues": {
                    "units": {"USD": [{
                        "start": "2026-04-01", "end": "2026-06-30", "val": 11_034_057,
                        "fy": 2026, "fp": "Q2", "form": "10-Q", "filed": "2026-08-05",
                    }]}
                },
                "RevenueFromContractWithCustomerIncludingAssessedTax": {
                    "units": {"USD": [{
                        "start": "2026-04-01", "end": "2026-06-30", "val": 299_322,
                        "fy": 2026, "fp": "Q2", "form": "10-Q", "filed": "2026-08-05",
                    }]}
                },
            }
        },
    }
    rows = norm.standardize_company(cf)
    revenue = [r for r in rows if r["field"] == "revenue" and r["period_end"] == "2026-06-30"]
    assert len(revenue) == 1, "one value per field/period"
    assert revenue[0]["value"] == 11_034_057, f"got {revenue[0]}"
    assert revenue[0]["tag"] == "Revenues"


def test_a_later_filing_still_supersedes_a_higher_priority_tag():
    """Priority breaks ties WITHIN a filing; it must not defeat point-in-time.
    A restatement filed later is the better number even from a lesser tag."""
    cf = {
        "cik": 1,
        "facts": {
            "us-gaap": {
                "Revenues": {
                    "units": {"USD": [{
                        "start": "2026-04-01", "end": "2026-06-30", "val": 100,
                        "fy": 2026, "fp": "Q2", "form": "10-Q", "filed": "2026-08-05",
                    }]}
                },
                "RevenueFromContractWithCustomerIncludingAssessedTax": {
                    "units": {"USD": [{
                        "start": "2026-04-01", "end": "2026-06-30", "val": 250,
                        "fy": 2026, "fp": "Q2", "form": "10-Q/A", "filed": "2026-11-01",
                    }]}
                },
            }
        },
    }
    rows = norm.standardize_company(cf)
    revenue = [r for r in rows if r["field"] == "revenue"]
    assert revenue[0]["value"] == 250, "the restatement wins despite the lesser tag"


# --- select: max --------------------------------------------------------------

def _revenue(cf, period_end="2025-12-31"):
    rows = norm.standardize_company(cf)
    return next((r for r in rows
                 if r["field"] == "revenue" and r["period_end"] == period_end
                 and r["period_type"] == "annual"), None)


def _cf(**tags):
    return {"cik": 1507605, "facts": {"us-gaap": {
        tag: {"units": {"USD": [
            {"start": "2025-01-01", "end": "2025-12-31", "fp": "FY", "fy": 2025,
             "form": "10-K", "filed": "2026-02-20", "val": val},
        ]}} for tag, val in tags.items()}}}


def test_revenue_takes_the_total_not_the_asc606_slice():
    """MARA's mined bitcoin is not a contract with a customer.

    It reports $907.1M under `Revenues` and $58.7M under the ASC 606 tag, which
    covers only the slice that IS contractual. Rank order took the $58.7M and
    served a $907M miner as a $59M one, which made every multiple built on
    revenue meaningless.
    """
    row = _revenue(_cf(
        RevenueFromContractWithCustomerExcludingAssessedTax=58_704_000,
        Revenues=907_093_000,
    ))
    assert row["value"] == 907_093_000
    assert row["tag"] == "Revenues"


def test_revenue_keeps_the_asc606_tag_when_it_is_the_larger_one():
    """The mirror case, and why reordering the list would not have done.

    Peoples Bancorp files $61.4M under the ASC 606 tag and $197K under
    `Revenues`. Here it is `Revenues` that holds the partial figure, so a fixed
    preference for it would simply move the damage to a different set of filers.
    """
    row = _revenue(_cf(
        RevenueFromContractWithCustomerExcludingAssessedTax=61_372_000,
        Revenues=197_000,
    ))
    assert row["value"] == 61_372_000


def test_select_max_does_not_reach_outside_the_registry_candidates():
    """Largest-of-the-candidates, not largest-on-the-page.

    A bigger number under a tag the registry does not list for revenue must not
    be picked up — `select: max` ranks among declared alternatives only.
    """
    row = _revenue(_cf(
        Revenues=907_093_000,
        # not a revenue tag: an order book is not revenue however large
        RevenueRemainingPerformanceObligation=5_000_000_000,
    ))
    assert row["value"] == 907_093_000


def test_other_fields_still_rank_by_tag_position():
    """`select: max` is opt-in; nothing else changes behaviour.

    NVE files `Revenues` alongside a single-stream ASC 606 tag; for fields that
    have NOT opted in, the registry's declared order must still decide.
    """
    cf = {"cik": 724910, "facts": {"us-gaap": {
        "CostOfRevenue": {"units": {"USD": [
            {"start": "2025-01-01", "end": "2025-12-31", "fp": "FY", "fy": 2025,
             "form": "10-K", "filed": "2026-02-20", "val": 10},
        ]}},
        "CostOfGoodsAndServicesSold": {"units": {"USD": [
            {"start": "2025-01-01", "end": "2025-12-31", "fp": "FY", "fy": 2025,
             "form": "10-K", "filed": "2026-02-20", "val": 999},
        ]}},
    }}}
    rows = norm.standardize_company(cf)
    cost = next(r for r in rows if r["field"] == "cost_of_revenue")
    assert cost["value"] == 10, "first-ranked tag must still win where select is unset"


def test_reparse_emits_a_row_set_for_every_ticker_on_a_cik(tmp_path):
    """A CIK can carry several tickers; all of them need the financials.

    1,435 of 8,022 CIKs map to more than one ticker — common plus preferred
    series, or two share classes. Keyed by CIK in a dict, only the last survived:
    Rexford's corrected revenue landed on REXR-PC, a preferred series nobody
    reads, while the stale figure sat untouched under REXR.
    """
    import json as _json
    from src.ingest import reparse

    bronze = tmp_path / "bronze" / "edgar" / "financials_std" / "dt=2026-01-01"
    bronze.mkdir(parents=True)
    (bronze / "CIK0001571283.json").write_text(_json.dumps({
        "cik": 1571283,
        "facts": {"us-gaap": {"Revenues": {"units": {"USD": [
            {"start": "2025-01-01", "end": "2025-12-31", "fp": "FY", "fy": 2025,
             "form": "10-K", "filed": "2026-02-11", "val": 1_003_133_000},
        ]}}}},
    }))
    reparse.reparse_partition(
        "2026-01-01",
        cik_to_ticker={"1571283": ["REXR", "REXR-PB", "REXR-PC"]},
        data_dir=tmp_path,
    )
    import polars as pl
    out = pl.read_parquet(tmp_path / "silver" / "financials_std" / "dt=2026-01-01")
    got = set(out["symbol"].to_list())
    assert got == {"REXR", "REXR-PB", "REXR-PC"}, got
    rev = out.filter(pl.col("field") == "revenue")
    assert set(rev["value"].to_list()) == {1_003_133_000.0}


def test_revenue_uses_the_lender_top_line_when_it_is_the_largest():
    """A lender's revenue is mostly interest, not contracts.

    SoFi reports $3,613M under `RevenuesNetOfInterestExpense` and $619M under
    the ASC 606 tag. Without the lender tag, Wells Fargo, American Express and
    Goldman Sachs carried no revenue figure at all.
    """
    row = _revenue(_cf(
        RevenueFromContractWithCustomerExcludingAssessedTax=619_000_000,
        RevenuesNetOfInterestExpense=3_613_000_000,
    ))
    assert row["value"] == 3_613_000_000
    assert row["tag"] == "RevenuesNetOfInterestExpense"


def test_revenue_reads_the_ifrs_taxonomy_for_foreign_filers():
    """Foreign private issuers file under `ifrs-full`, not `us-gaap`.

    423 companies had no financials at all for this reason — Shell, Novartis,
    GSK, RELX, Kinross, Cameco.
    """
    cf = {"cik": 1306965, "facts": {"ifrs-full": {"Revenue": {"units": {"USD": [
        {"start": "2025-01-01", "end": "2025-12-31", "fp": "FY", "fy": 2025,
         "form": "20-F", "filed": "2026-03-12", "val": 266_886_000_000},
    ]}}}}}
    rows = norm.standardize_company(cf)
    rev = next(r for r in rows if r["field"] == "revenue")
    assert rev["value"] == 266_886_000_000
    assert rev["tag"] == "Revenue"


def test_a_non_usd_filer_is_skipped_rather_than_recorded_in_the_wrong_currency():
    """Cameco reports in CAD. Storing 3.48bn CAD as though it were USD would
    overstate it by roughly 40% and corrupt every multiple built on it, silently.
    Absent is the correct answer until FX conversion exists."""
    cf = {"cik": 1009001, "facts": {"ifrs-full": {"Revenue": {"units": {"CAD": [
        {"start": "2025-01-01", "end": "2025-12-31", "fp": "FY", "fy": 2025,
         "form": "40-F", "filed": "2026-03-19", "val": 3_481_933_000},
    ]}}}}}
    assert [r for r in norm.standardize_company(cf) if r["field"] == "revenue"] == []


# --- derived fourth quarter ---------------------------------------------------

def _fy_cf(q1, q2, q3, fy, *, q4=None, statement_tag="Revenues"):
    """A fiscal year of quarterly revenue plus the annual figure."""
    def pt(start, end, val, fp, form):
        return {"start": start, "end": end, "fp": fp, "fy": 2025, "form": form,
                "filed": "2026-02-20", "val": val}
    pts = [
        pt("2025-01-01", "2025-03-31", q1, "Q1", "10-Q"),
        pt("2025-04-01", "2025-06-30", q2, "Q2", "10-Q"),
        pt("2025-07-01", "2025-09-30", q3, "Q3", "10-Q"),
        pt("2025-01-01", "2025-12-31", fy, "FY", "10-K"),
    ]
    if q4 is not None:
        pts.append(pt("2025-10-01", "2025-12-31", q4, "Q4", "10-Q"))
    return {"cik": 1373715, "facts": {"us-gaap": {statement_tag: {"units": {"USD": pts}}}}}


def _quarters(cf):
    rows = norm.standardize_company(cf)
    return {r["period_end"]: r for r in rows
            if r["field"] == "revenue" and r["period_type"] == "quarterly"}


def test_fourth_quarter_is_derived_from_the_annual_figure():
    """A 10-K reports the year, not a separate Q4.

    Without this, a trailing-twelve sum skips the missing quarter and reaches
    back into the prior year: ServiceNow's quarters run 2026-03-31 straight to
    2025-09-30, Broadcom's 2026-02-01 to 2025-08-03.
    """
    qs = _quarters(_fy_cf(100, 110, 120, 500))
    assert "2025-12-31" in qs, sorted(qs)
    assert qs["2025-12-31"]["value"] == 170          # 500 - (100+110+120)
    assert qs["2025-12-31"]["tag"] == "derived:FY-Q1-Q2-Q3"


def test_a_reported_fourth_quarter_is_never_overwritten() :
    """A filer that does report Q4 keeps its own number."""
    qs = _quarters(_fy_cf(100, 110, 120, 500, q4=165))
    assert qs["2025-12-31"]["value"] == 165
    assert qs["2025-12-31"]["tag"] != "derived:FY-Q1-Q2-Q3"


def test_an_incomplete_year_derives_nothing():
    """Two quarters and an annual figure cannot locate the missing one."""
    cf = _fy_cf(100, 110, 120, 500)
    # drop Q3 -> only two quarters remain
    units = cf["facts"]["us-gaap"]["Revenues"]["units"]["USD"]
    cf["facts"]["us-gaap"]["Revenues"]["units"]["USD"] = [
        p for p in units if p["end"] != "2025-09-30"
    ]
    assert "2025-12-31" not in _quarters(cf)


def test_balance_sheet_instants_are_never_derived():
    """Closing cash is not the sum of four quarters' closing cash."""
    pts = [
        {"end": "2025-03-31", "fp": "Q1", "fy": 2025, "form": "10-Q", "filed": "2026-02-20", "val": 10},
        {"end": "2025-06-30", "fp": "Q2", "fy": 2025, "form": "10-Q", "filed": "2026-02-20", "val": 20},
        {"end": "2025-09-30", "fp": "Q3", "fy": 2025, "form": "10-Q", "filed": "2026-02-20", "val": 30},
        {"end": "2025-12-31", "fp": "FY", "fy": 2025, "form": "10-K", "filed": "2026-02-20", "val": 40},
    ]
    cf = {"cik": 1, "facts": {"us-gaap": {"CashAndCashEquivalentsAtCarryingValue":
          {"units": {"USD": pts}}}}}
    rows = norm.standardize_company(cf)
    q = [r for r in rows if r["field"] == "cash_and_equivalents"
         and r["period_type"] == "quarterly" and r["period_end"] == "2025-12-31"]
    assert q == [] or q[0].get("tag") != "derived:FY-Q1-Q2-Q3"
