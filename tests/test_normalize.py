"""Normalization: tag fallback, component-sum, sign=abs, PIT restatement dedupe."""
from __future__ import annotations

import importlib
import os
from datetime import date, timedelta

import pytest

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


def test_revenue_takes_the_statement_total_in_a_near_tie():
    """AEP's ASC 606 note read $19.97B for 2024 against $19.72B of filed total
    revenue. Within 10% of each other the larger figure is a disaggregation
    note, and `Revenues` the income statement's line."""
    row = _revenue(_cf(
        RevenueFromContractWithCustomerExcludingAssessedTax=19_970_000_000,
        Revenues=19_721_000_000,
    ))
    assert row["value"] == 19_721_000_000
    assert row["tag"] == "Revenues"


def test_a_year_and_its_quarters_stay_on_one_revenue_concept():
    """Value ranking chose per period: AEP's 2025 year and Q2-Q3 came from
    `Revenues` but Q1 from the ASC 606 note, so the quarters did not add up to
    the year. In a near-tie every period now takes the same tag."""
    def pts(vals):
        return [{"start": s, "end": e, "fp": fp, "fy": 2025, "form": form, "filed": f, "val": v}
                for (s, e, fp, form, f), v in zip(periods, vals)]
    periods = [("2025-01-01", "2025-03-31", "Q1", "10-Q", "2025-05-01"),
               ("2025-04-01", "2025-06-30", "Q2", "10-Q", "2025-08-01"),
               ("2025-07-01", "2025-09-30", "Q3", "10-Q", "2025-11-01"),
               ("2025-01-01", "2025-12-31", "FY", "10-K", "2026-02-12")]
    cf = {"cik": 4904, "facts": {"us-gaap": {
        "Revenues": {"units": {"USD": pts([5_463, 5_087, 6_010, 21_876])}},
        "RevenueFromContractWithCustomerExcludingAssessedTax":
            {"units": {"USD": pts([5_631, 5_055, 5_962, 21_702])}},
    }}}
    rows = [r for r in norm.standardize_company(cf) if r["field"] == "revenue"]
    assert all(r["tag"].startswith("Revenues") for r in rows), [r["tag"] for r in rows]
    quarters = sum(r["value"] for r in rows if r["period_type"] == "quarterly")
    year = next(r["value"] for r in rows if r["period_type"] == "annual")
    assert quarters == year


_QUARTERS = [("2025-01-01", "2025-03-31", "2025-05-08"), ("2025-04-01", "2025-06-30", "2025-08-07"),
             ("2025-07-01", "2025-09-30", "2025-11-05"), ("2026-01-01", "2026-03-31", "2026-05-05"),
             ("2026-04-01", "2026-06-30", "2026-08-05"), ("2026-07-01", "2026-09-30", "2026-11-03")]


def _by_quarter(**tags) -> dict[str, float]:
    """Revenue served per quarter end for a filer with these figures per quarter."""
    cf = {"cik": 1622536, "facts": {"us-gaap": {tag: {"units": {"USD": [
        {"start": s, "end": e, "fp": f"Q{(int(e[5:7]) + 2) // 3}", "fy": int(e[:4]), "form": "10-Q",
         "filed": f, "val": v} for (s, e, f), v in zip(_QUARTERS, vals, strict=True)]}}
        for tag, vals in tags.items()}}}
    return {r["period_end"]: r["value"] for r in norm.standardize_company(cf)
            if r["field"] == "revenue" and r["period_type"] == "quarterly"}


_ASC606 = "RevenueFromContractWithCustomerExcludingAssessedTax"


def test_a_total_with_hedging_losses_beats_its_larger_contract_revenue():
    """Talen's Q1 2026: $1,568M from contracts, $1,129M of operating revenues
    after its hedges. Its total is above the contracts in other quarters, which
    a single stream never is."""
    total = [630, 812, 500, 1129, 747, 1327]
    got = _by_quarter(**{"Revenues": total, _ASC606: [409, 697, 300, 1568, 894, 1663]})
    assert list(got.values()) == total


def test_one_stream_under_the_total_tag_never_wins():
    """Peoples Bancorp's shape: `Revenues` is a part, below in every quarter."""
    contracts = [409, 697, 300, 1568, 894, 1663]
    assert list(_by_quarter(**{"Revenues": [40, 60, 30, 900, 500, 900], _ASC606: contracts}).values()) == contracts


def test_a_filers_own_costs_settle_which_revenue_is_the_total():
    """Cannae's costs plus operating income give the contract tag, although its
    `Revenues` is above it in several quarters."""
    contracts, other = [400, 400, 400, 400, 400, 400], [500, 520, 510, 200, 210, 190]
    got = _by_quarter(**{"Revenues": other, _ASC606: contracts,
                         "CostsAndExpenses": [450] * 6, "OperatingIncomeLoss": [-50] * 6})
    assert [got[e] for _s, e, _f in _QUARTERS[3:]] == [400, 400, 400]


def test_a_fraction_of_the_contracts_is_not_a_total():
    got = _by_quarter(**{"Revenues": [630, 812, 500, 1129, 747, 1], _ASC606: [409, 697, 300, 1568, 894, 1663]})
    assert got["2026-09-30"] == 1663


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


def test_cik_ticker_map_prefers_our_master_over_secs_churning_file(monkeypatch):
    """SEC's ticker file drops companies; our accumulated master does not.

    Today's copy lists neither AvalonBay nor 93 other tickers that were in it
    before, which left 56 filers unmatched and their filings stored under an
    empty symbol — in the lake, invisible to anything that looks up by ticker.
    """
    from src.ingest import reparse

    class FakeConn:
        pass

    monkeypatch.setattr("src.db.pg.all_symbols",
                        lambda conn: [{"cik": 915912, "ticker": "AVB", "name": "AvalonBay"}])
    monkeypatch.setattr("src.ingest.symbols.fetch_symbols",
                        lambda: [{"cik": 320193, "ticker": "AAPL"}])
    m = reparse.cik_ticker_map(FakeConn())
    assert m["915912"] == ["AVB"], "a company SEC dropped must survive"
    assert m["320193"] == ["AAPL"], "newly listed tickers still arrive from SEC"


def test_cik_ticker_map_survives_an_unreachable_master(monkeypatch):
    """A Postgres outage must degrade to the SEC file, not fail the reparse."""
    from src.ingest import reparse

    def boom(conn):
        raise RuntimeError("no postgres")

    monkeypatch.setattr("src.db.pg.all_symbols", boom)
    monkeypatch.setattr("src.ingest.symbols.fetch_symbols",
                        lambda: [{"cik": 320193, "ticker": "AAPL"}])
    assert reparse.cik_ticker_map(object()) == {"320193": ["AAPL"]}


def test_cik_ticker_map_deduplicates_and_keeps_every_ticker_on_a_cik(monkeypatch):
    from src.ingest import reparse

    monkeypatch.setattr("src.db.pg.all_symbols",
                        lambda conn: [{"cik": 1571283, "ticker": "REXR", "name": "Rexford"},
                                      {"cik": 1571283, "ticker": "REXR-PC", "name": "Rexford"}])
    monkeypatch.setattr("src.ingest.symbols.fetch_symbols",
                        lambda: [{"cik": 1571283, "ticker": "rexr"}])
    assert reparse.cik_ticker_map(object())["1571283"] == ["REXR", "REXR-PC"]


def test_ifrs_net_income_prefers_the_parent_attributable_figure():
    """IFRS `ProfitLoss` includes minority interests; the US NetIncomeLoss the
    registry means is the parent's share. Rank order, not the larger value."""
    cf = {"cik": 1306965, "facts": {"ifrs-full": {
        "ProfitLoss": {"units": {"USD": [
            {"start": "2025-01-01", "end": "2025-12-31", "fp": "FY", "form": "20-F",
             "filed": "2026-03-12", "val": 18_500_000_000}]}},
        "ProfitLossAttributableToOwnersOfParent": {"units": {"USD": [
            {"start": "2025-01-01", "end": "2025-12-31", "fp": "FY", "form": "20-F",
             "filed": "2026-03-12", "val": 17_837_000_000}]}},
    }}}
    ni = next(r for r in norm.standardize_company(cf) if r["field"] == "net_income")
    assert ni["value"] == 17_837_000_000


def test_ifrs_balance_sheet_and_cash_flow_are_read():
    """Before this, an IFRS filer got revenue and nothing else."""
    def fact(val, instant=False):
        p = {"end": "2025-12-31", "fp": "FY", "form": "20-F", "filed": "2026-03-12", "val": val}
        if not instant: p["start"] = "2025-01-01"
        return {"units": {"USD": [p]}}
    cf = {"cik": 1306965, "facts": {"ifrs-full": {
        "Assets": fact(370_350_000_000, instant=True),
        "CashFlowsFromUsedInOperatingActivities": fact(42_863_000_000),
    }}}
    got = {r["field"]: r["value"] for r in norm.standardize_company(cf)}
    assert got["total_assets"] == 370_350_000_000
    assert got["operating_cash_flow"] == 42_863_000_000


def test_ifrs_long_term_borrowings_alone_is_long_term_debt():
    """IFRS debt is mapped now; the double-count it was once left out for is
    handled by `_reconcile_ifrs_debt` (tests at the end of this file)."""
    cf = {"cik": 1, "facts": {"ifrs-full": {"LongtermBorrowings": {"units": {"USD": [
        {"end": "2025-12-31", "fp": "FY", "form": "20-F", "filed": "2026-03-12", "val": 1}]}}}}}
    rows = [r for r in norm.standardize_company(cf) if r["field"].startswith("debt_")]
    assert [(r["field"], r["value"]) for r in rows] == [("debt_noncurrent", 1)]


# --- cumulative cash-flow series -> discrete quarters ------------------------

def _pt(start: str, end: str, val: float, fp: str = "", filed: str = "2026-01-01") -> dict:
    return {"start": start, "end": end, "val": val, "fp": fp, "fy": 2026, "filed": filed}


def test_a_cumulative_cash_flow_series_yields_each_quarter():
    """A 10-Q's cash flow statement is cumulative, so only Q1 is also a single
    quarter. Symbol P's fiscal 2026: $284m at Q1, $496m at H1, $612m at 9M and
    $880m for the year — which is $212m, $116m and $268m of actual quarters."""
    out = norm._ytd_to_quarters([
        _pt("2025-02-03", "2025-05-04", 284e6, "Q1"),
        _pt("2025-02-03", "2025-08-03", 496e6, "Q2"),
        _pt("2025-02-03", "2025-11-02", 612e6, "Q3"),
        _pt("2025-02-03", "2026-02-01", 880e6, "FY"),
    ])
    got = {r["end"]: round(r["val"] / 1e6) for r in out}
    assert got == {"2025-08-03": 212, "2025-11-02": 116, "2026-02-01": 268}


def test_the_fourth_quarter_comes_out_of_the_annual_figure():
    """A 10-K never reports Q4 separately; the year minus nine months is the
    only way to get one. It must not keep the `fp=FY` it was differenced from,
    which would collide with the annual figure itself."""
    out = norm._ytd_to_quarters([
        _pt("2025-02-03", "2025-05-04", 284e6, "Q1"),
        _pt("2025-02-03", "2025-08-03", 496e6, "Q2"),
        _pt("2025-02-03", "2025-11-02", 612e6, "Q3"),
        _pt("2025-02-03", "2026-02-01", 880e6, "FY"),
    ])
    q4 = next(r for r in out if r["end"] == "2026-02-01")
    assert q4["fp"] == "Q4"
    assert q4["start"] == "2025-11-02", "the derived point spans one quarter"


def test_a_fourth_quarter_is_known_when_its_10k_was_filed():
    """Every later 10-K repeats the year and its nine months as comparatives,
    and the latest version wins the value. The quarter was public once both
    were first filed: Viavi's FY2024 fourth quarter on 16 August 2024, not on
    13 August 2026 when the FY2026 10-K last repeated it."""
    out = norm._ytd_to_quarters([
        _pt("2023-07-02", "2024-03-30", 748.4e6, "Q3", filed="2024-05-03"),
        _pt("2023-07-02", "2024-03-30", 748.4e6, "Q3", filed="2025-05-02"),
        _pt("2023-07-02", "2024-06-29", 1000.4e6, "FY", filed="2024-08-16"),
        _pt("2023-07-02", "2024-06-29", 1000.4e6, "FY", filed="2026-08-13"),
    ])
    q4 = next(r for r in out if r["end"] == "2024-06-29")
    assert (q4["filed"], q4["known"]) == ("2026-08-13", "2024-08-16")


def test_a_quarter_of_cash_outflow_is_reported_as_negative():
    """P's Q2 fiscal 2027: cumulative operating cash flow *fell* from $180m to
    $44m, so the quarter itself consumed $136m. A full-year figure hides this
    entirely, which is the reason for deriving quarters at all."""
    out = norm._ytd_to_quarters([
        _pt("2026-02-02", "2026-05-03", 180e6, "Q1"),
        _pt("2026-02-02", "2026-08-02", 44e6, "Q2"),
    ])
    assert round(out[0]["val"] / 1e6) == -136


def test_half_a_year_is_never_presented_as_a_quarter():
    """A filer reporting only H1 and the full year offers no Q2 and no Q3.
    Differencing them would show six months of cash flow as three."""
    out = norm._ytd_to_quarters([
        _pt("2025-02-03", "2025-08-03", 496e6, "Q2"),
        _pt("2025-02-03", "2026-02-01", 880e6, "FY"),
    ])
    assert out == []


def test_series_from_different_years_are_never_differenced():
    """Points are grouped on the fiscal-year start. Without that, this year's
    first quarter would have last year's full-year total subtracted from it."""
    out = norm._ytd_to_quarters([
        _pt("2025-02-03", "2026-02-01", 880e6, "FY"),
        _pt("2026-02-02", "2026-05-03", 180e6, "Q1"),
    ])
    assert out == [], "different starts are different series"


def test_a_restated_cumulative_figure_supersedes_the_original():
    """Two filings carry the same period; the later one is the company's
    current statement of it, as the PIT dedupe does everywhere else."""
    out = norm._ytd_to_quarters([
        _pt("2025-02-03", "2025-05-04", 284e6, "Q1", filed="2025-06-01"),
        _pt("2025-02-03", "2025-08-03", 500e6, "Q2", filed="2025-09-01"),
        _pt("2025-02-03", "2025-08-03", 496e6, "Q2", filed="2025-12-01"),
    ])
    assert round(out[0]["val"] / 1e6) == 212, "the restated 496 wins, not the 500"


def test_a_single_point_yields_nothing():
    assert norm._ytd_to_quarters([_pt("2025-02-03", "2025-05-04", 284e6, "Q1")]) == []
    assert norm._ytd_to_quarters([]) == []


def _share_rows(diluted: float, cover: float) -> list[dict]:
    return [
        {"field": "shares_diluted", "period_end": "2026-06-30", "period_type": "quarterly",
         "value": diluted, "tag": "WeightedAverageNumberOfDilutedSharesOutstanding"},
        {"field": "shares_outstanding", "period_end": "2026-08-03", "period_type": "quarterly",
         "value": cover, "tag": "EntityCommonStockSharesOutstanding"},
    ]


def test_a_share_count_filed_in_thousands_is_rescaled_to_shares():
    """Nutanix files 292,183 diluted shares against 270.6 million on its cover."""
    rows = norm._rescale_share_counts(_share_rows(292_183, 270_570_179))
    dil = next(r for r in rows if r["field"] == "shares_diluted")
    assert dil["value"] == 292_183_000
    assert "rescaled x1000" in dil["tag"]


def test_a_share_count_scaled_twice_is_brought_back_down():
    """Waters files 98,204,000,000 against 98,248,111."""
    rows = norm._rescale_share_counts(_share_rows(98_204_000_000, 98_248_111))
    dil = next(r for r in rows if r["field"] == "shares_diluted")
    assert dil["value"] == 98_204_000
    assert "rescaled /1000" in dil["tag"]


def test_a_real_gap_between_share_counts_is_left_as_filed():
    """Off by 30x is not a scale slip — an ADR ratio or another share class.
    Only a clean power of a thousand that lands near the cover count is fixed."""
    rows = norm._rescale_share_counts(_share_rows(9_000_000, 270_000_000))
    assert next(r for r in rows if r["field"] == "shares_diluted")["value"] == 9_000_000
    rows = norm._rescale_share_counts(_share_rows(271_000_000, 270_000_000))
    assert next(r for r in rows if r["field"] == "shares_diluted")["value"] == 271_000_000


def test_first_filed_is_the_original_filing_not_the_restatement():
    """A 10-Q repeats last year's quarter as a comparative a year later. The
    value kept is the latest; the date a point-in-time read needs is the first."""
    cf = {"cik": 1, "facts": {"us-gaap": {"Revenues": {"units": {"USD": [
        {"start": "2025-01-01", "end": "2025-03-31", "val": 100.0, "fy": 2025, "fp": "Q1",
         "form": "10-Q", "filed": "2025-05-01"},
        {"start": "2025-01-01", "end": "2025-03-31", "val": 101.0, "fy": 2026, "fp": "Q1",
         "form": "10-Q", "filed": "2026-05-01"},
    ]}}}}}
    rows = [r for r in norm.standardize_company(cf) if r["field"] == "revenue"]
    assert len(rows) == 1
    assert rows[0]["value"] == 101.0
    assert rows[0]["filed"] == "2026-05-01"
    assert rows[0]["first_filed"] == "2025-05-01"


def test_the_filers_own_eps_overrules_a_misscaled_cover_page():
    """Alcoa's diluted count agreed with its EPS; the cover figure was the one
    off by a million. The EPS arithmetic decides, so the count stays."""
    rows = _share_rows(185_000_000, 185.0)
    rows += [
        {"field": "net_income", "period_end": "2026-06-30", "period_type": "quarterly",
         "value": 370_000_000.0, "tag": "NetIncomeLoss"},
        {"field": "eps_diluted", "period_end": "2026-06-30", "period_type": "quarterly",
         "value": 2.0, "tag": "EarningsPerShareDiluted"},
    ]
    out = norm._rescale_share_counts(rows)
    assert next(r for r in out if r["field"] == "shares_diluted")["value"] == 185_000_000


def test_eps_confirms_a_count_filed_in_thousands():
    rows = _share_rows(292_183, 270_570_179)
    rows += [
        {"field": "net_income", "period_end": "2026-06-30", "period_type": "quarterly",
         "value": 58_436_600.0, "tag": "NetIncomeLoss"},
        {"field": "eps_diluted", "period_end": "2026-06-30", "period_type": "quarterly",
         "value": 0.20, "tag": "EarningsPerShareDiluted"},
    ]
    out = norm._rescale_share_counts(rows)
    assert next(r for r in out if r["field"] == "shares_diluted")["value"] == 292_183_000


def test_a_rescale_the_cover_page_contradicts_is_not_applied():
    """Landmark's 2025 10-K: net income 18,775 (thousands, unscaled) and
    6,118,861,000 diluted shares (scaled twice). Their ratio implies 6,119
    shares; the cover page says 6.1 million, and that is the fix taken."""
    rows = _share_rows(6_118_861_000, 6_098_324)
    rows += [
        {"field": "net_income", "period_end": "2026-06-30", "period_type": "quarterly",
         "value": 18_775.0, "tag": "NetIncomeLoss"},
        {"field": "eps_diluted", "period_end": "2026-06-30", "period_type": "quarterly",
         "value": 3.07, "tag": "EarningsPerShareDiluted"},
    ]
    out = norm._rescale_share_counts(rows)
    assert next(r for r in out if r["field"] == "shares_diluted")["value"] == 6_118_861


def test_an_eps_rescale_stands_against_a_cover_from_before_the_share_count_changed():
    """CBL's Q3 2021: 196,454 weighted shares (thousands), -$0.21 on a $41.7M
    loss — 196.5 million — and a cover of 20.0 million filed six weeks later,
    after the restructuring cancelled the old stock. The cover vetoed the
    count's EPS rescale, and Q3 kept 196,454 shares: an EPS of -$212.

    Its income is in line with its other quarters, so the EPS arithmetic is
    the filer's own and stands. Landmark's veto (income filed 1,000x small)
    is untouched: there the income is the broken figure."""
    rows = [_q_row("2021-09-30", 196_454), _cover("2021-11-10", 19_988_600),
            _q_row("2021-09-30", -41_720_000, "net_income"),
            _q_row("2021-09-30", -0.21, "eps_diluted"),
            _q_row("2021-06-30", -8_882_000, "net_income"),
            _q_row("2021-03-31", -63_000_000, "net_income"),
            _q_row("2020-12-31", -120_000_000, "net_income")]
    out = norm._rescale_share_counts(rows)
    dil = next(r for r in out if r["field"] == "shares_diluted")
    assert dil["value"] == 196_454_000 and "rescaled x1000" in dil["tag"]


def test_a_coarse_eps_falls_back_to_the_cover_page():
    """Karyopharm Q1 2026: 24,715 filed, a loss per share implying 18.1M, and
    22.7M on the cover. The EPS rescale misses its tolerance; the cover's lands."""
    rows = _share_rows(24_715, 22_662_943)
    rows += [
        {"field": "net_income", "period_end": "2026-06-30", "period_type": "quarterly",
         "value": -22_392_000.0, "tag": "NetIncomeLoss"},
        {"field": "eps_diluted", "period_end": "2026-06-30", "period_type": "quarterly",
         "value": -1.24, "tag": "EarningsPerShareDiluted"},
    ]
    out = norm._rescale_share_counts(rows)
    assert next(r for r in out if r["field"] == "shares_diluted")["value"] == 24_715_000


def _cover(end: str, value: float) -> dict:
    return {"field": "shares_outstanding", "period_end": end, "period_type": "quarterly",
            "value": value, "tag": "EntityCommonStockSharesOutstanding"}


def test_a_cover_count_out_of_scale_with_its_neighbours_is_rescaled():
    """Karyopharm: 8.7M, then 17,050,876,000, then 18.3M."""
    rows = [_cover("2025-08-06", 8_671_278), _cover("2025-10-30", 17_050_876_000),
            _cover("2026-02-05", 18_343_968)]
    out = norm._rescale_cover_counts(rows)
    assert out[1]["value"] == 17_050_876
    assert "rescaled /1000" in out[1]["tag"]
    assert out[0]["value"] == 8_671_278 and out[2]["value"] == 18_343_968


def test_a_real_jump_in_cover_counts_is_left_alone():
    """A 10-for-1 split or a large issuance is not a power-of-a-thousand slip."""
    rows = [_cover("2025-08-06", 10_000_000), _cover("2025-10-30", 100_000_000),
            _cover("2026-02-05", 100_500_000)]
    out = norm._rescale_cover_counts(rows)
    assert [r["value"] for r in out] == [10_000_000, 100_000_000, 100_500_000]


def test_a_cover_rescale_that_moves_away_from_the_diluted_count_is_refused():
    """AEP 2010: both neighbouring covers are the broken ones. The diluted count
    beside the middle cover says it is right, so it is left alone."""
    rows = [_cover("2010-08-01", 480_000_000_000_000), _cover("2010-12-31", 480_807_156),
            _cover("2011-02-01", 481_000_000_000_000),
            {"field": "shares_diluted", "period_end": "2010-12-31", "period_type": "annual",
             "value": 479_601_442.0, "tag": "WeightedAverageNumberOfDilutedSharesOutstanding"}]
    out = norm._rescale_cover_counts(rows)
    assert out[1]["value"] == 480_807_156


def test_a_one_month_figure_is_not_a_quarter():
    """Realty Income's January-only buyback total became a quarter of its own."""
    assert not norm._duration_ok({"start": "2026-01-01", "end": "2026-01-31"}, "quarterly")
    assert norm._duration_ok({"start": "2026-01-01", "end": "2026-03-31"}, "quarterly")
    assert norm._duration_ok({"start": "2025-12-29", "end": "2026-03-29"}, "quarterly")


def _instant(tags: dict[str, float], end: str = "2026-07-26") -> dict:
    return {"cik": 1045810, "facts": {"us-gaap": {
        tag: {"units": {"USD": [
            {"end": end, "fp": "Q2", "fy": 2027, "form": "10-Q", "filed": "2026-08-26", "val": val},
        ]}} for tag, val in tags.items()}}}


def _field(cf: dict, field: str) -> dict:
    return next(r for r in norm.standardize_company(cf) if r["field"] == field)


def test_noncurrent_debt_prefers_the_exact_concept_over_the_larger_total():
    """NVIDIA files LongTermDebt ($33.4B, current portion included) beside
    LongTermDebtNoncurrent ($32.4B). By value the first won, and total debt —
    current plus non-current — counted the $1B current portion twice."""
    row = _field(_instant({"LongTermDebt": 33_366e6, "LongTermDebtNoncurrent": 32_366e6}), "debt_noncurrent")
    assert row["tag"] == "LongTermDebtNoncurrent" and row["value"] == 32_366e6


def test_noncurrent_debt_still_takes_the_largest_note_without_the_exact_concept():
    """The value rule stays for filers who tag instruments, not totals: TeraWulf's
    convertible notes are its debt, and a smaller tag must not win."""
    row = _field(_instant({"ConvertibleDebt": 1_500e6, "SecuredDebt": 300e6}), "debt_noncurrent")
    assert row["value"] == 1_500e6


def test_current_debt_reads_current_maturities_filed_with_lease_obligations():
    """Target, Lowe's, CVS and Sysco file their current maturities only as
    LongTermDebtAndCapitalLeaseObligationsCurrent, and had no current debt."""
    row = _field(_instant({"LongTermDebtAndCapitalLeaseObligationsCurrent": 1_636e6,
                           "LongTermDebtAndCapitalLeaseObligations": 14_304e6}), "debt_current")
    assert row["value"] == 1_636e6


def test_current_maturities_with_lease_obligations_do_not_displace_other_current_debt():
    """One current-debt line is picked, not summed: placed early, the tag took
    Coca-Cola's current maturities over its larger commercial paper."""
    row = _field(_instant({"LongTermDebtAndCapitalLeaseObligationsCurrent": 1_000e6,
                           "CommercialPaper": 5_000e6}), "debt_current")
    assert row["tag"] == "CommercialPaper"


def test_short_term_investments_read_debt_securities_current():
    """NVIDIA moved its marketable securities to DebtSecuritiesCurrent in fiscal
    2027 and had no short-term investments for three quarters."""
    row = _field(_instant({"DebtSecuritiesCurrent": 34_143e6}), "short_term_investments")
    assert row["value"] == 34_143e6


def test_a_share_count_off_by_a_thousand_is_judged_by_its_neighbours():
    """Taboola: a one-cent EPS cannot referee, the cover count is two years old,
    and two quarters are filed at 313.6bn and 291.4bn between ~300m quarters."""
    def row(end, v, field="shares_diluted"):
        return {"field": field, "period_end": end, "period_type": "quarterly", "value": v, "tag": "T"}
    rows = [row("2025-06-30", 313_572_282_000), row("2025-09-30", 305_679_079),
            row("2026-03-31", 288_764_244), row("2026-06-30", 291_392_907_000),
            row("2026-06-30", 4_317_000, "net_income"), row("2026-06-30", 0.01, "eps_diluted"),
            row("2025-06-30", -4_345_000, "net_income"), row("2025-06-30", -0.01, "eps_diluted"),
            row("2025-09-30", 5_244_000, "net_income"), row("2025-09-30", 0.02, "eps_diluted")]
    got = {r["period_end"]: r["value"] for r in norm._rescale_share_counts(rows)
           if r["field"] == "shares_diluted"}
    assert got["2026-06-30"] == 291_392_907 and got["2025-06-30"] == 313_572_282
    assert got["2025-09-30"] == 305_679_079


def _q_row(end, v, field="shares_diluted", pt="quarterly"):
    return {"field": field, "period_end": end, "period_type": pt, "value": v, "tag": "T"}


def test_a_count_stands_once_its_misfiled_cover_is_put_right():
    """Hecla Q1 2024: 616.2M weighted shares, a -$0.01 loss per share (-$5.9M
    over 616M is -0.0096) and a cover filed at 626,290,204,000. The cover won
    and the count became 616 billion."""
    rows = [_q_row("2024-03-31", 616_199_000),
            _cover("2023-11-01", 620_000_000), _cover("2024-02-15", 625_117_775),
            _cover("2024-05-09", 626_290_204_000), _cover("2024-08-07", 629_715_867_000),
            _cover("2024-11-07", 637_015_436), _cover("2025-02-14", 640_000_000),
            _q_row("2024-03-31", -5_891_000, "net_income_to_common"),
            _q_row("2024-03-31", -0.01, "eps_diluted")]
    # The covers are put right first, so the cover check agrees with the count.
    out = norm._rescale_share_counts(norm._rescale_cover_counts(rows))
    assert next(r for r in out if r["field"] == "shares_diluted")["value"] == 616_199_000


def test_counts_stand_beside_covers_filed_a_million_times_over():
    """ON Semiconductor 2012: covers filed a million times over, counts right,
    EPS of two and three cents that confirm the neighbours."""
    rows = [_q_row("2012-03-30", 460_600_000), _q_row("2012-03-30", 28_200_000, "net_income"),
            _q_row("2012-03-30", 0.06, "eps_diluted"),
            _q_row("2012-06-29", 457_500_000), _q_row("2012-06-29", 6_900_000, "net_income"),
            _q_row("2012-06-29", 0.02, "eps_diluted"),
            _q_row("2012-09-28", 456_200_000), _q_row("2012-09-28", 12_500_000, "net_income"),
            _q_row("2012-09-28", 0.03, "eps_diluted"),
            _cover("2012-05-04", 454_082_151), _cover("2012-08-03", 455_571_966_000_000),
            _cover("2012-11-02", 448_293_513_000_000), _cover("2013-02-15", 449_000_000),
            _cover("2011-11-01", 450_000_000)]
    got = {r["period_end"]: r["value"]
           for r in norm._rescale_share_counts(norm._rescale_cover_counts(rows))
           if r["field"] == "shares_diluted"}
    assert got == {"2012-03-30": 460_600_000, "2012-06-29": 457_500_000, "2012-09-28": 456_200_000}


def test_neighbours_their_own_eps_confirm_overrule_a_corrupt_eps():
    """Taboola's Q3 2026 10-Q re-files Q3 2025 at 305,679,079,000 shares and
    $20.00 a share (the original: 305.7M and $0.02). The EPS "confirmed" a
    count of 262 thousand; the quarters around it, each confirmed by its own
    EPS, say ~340 million."""
    rows = []
    for end, n, ni, eps in [("2024-06-30", 342_566_112, -4_291_000, -0.01),
                            ("2024-09-30", 342_886_216, -6_454_000, -0.02),
                            ("2025-03-31", 341_960_999, -8_750_000, -0.03),
                            ("2025-09-30", 305_679_079_000, 5_244_000, 20.0)]:
        rows += [_q_row(end, n), _q_row(end, ni, "net_income"), _q_row(end, eps, "eps_diluted")]
    got = {r["period_end"]: r["value"] for r in norm._rescale_share_counts(rows)
           if r["field"] == "shares_diluted"}
    assert got["2025-09-30"] == 305_679_079
    assert got["2024-09-30"] == 342_886_216


def test_a_coarse_eps_rescales_a_lone_count_that_it_matches_to_the_cent():
    """Yum China's first 10-K: 363,758,219,000 shares for 2014, a $7M loss and
    -$0.02 a share; no cover, no neighbours. 363.8M gives -0.019."""
    rows = [_q_row("2014-12-31", 363_758_219_000, pt="annual"),
            _q_row("2014-12-31", -7_000_000, "net_income", "annual"),
            _q_row("2014-12-31", -0.02, "eps_diluted", "annual")]
    out = norm._rescale_share_counts(rows)
    assert next(r for r in out if r["field"] == "shares_diluted")["value"] == 363_758_219


def test_a_bad_cover_between_a_bad_and_a_good_neighbour_takes_the_consensus():
    """Hecla's May and August 2024 covers are both filed a thousand times
    over; judged against its two nearest covers (one of them the other bad
    one) the May cover was never fixed."""
    rows = [_cover("2023-11-01", 620_000_000), _cover("2024-02-15", 625_117_775),
            _cover("2024-05-09", 626_290_204_000), _cover("2024-08-07", 629_715_867_000),
            _cover("2024-11-07", 637_015_436), _cover("2025-02-14", 640_000_000)]
    out = norm._rescale_cover_counts(rows)
    assert [r["value"] for r in out] == [620_000_000, 625_117_775, 626_290_204, 629_715_867,
                                         637_015_436, 640_000_000]


def test_a_corrupt_eps_is_rejudged_once_its_count_is_rescaled():
    """Taboola Q3 2025, as above: once the count is back at 305.7M the EPS of
    20 is a thousand times its income over shares, and the original 10-Q's
    0.02 for the quarter comes back, stamped with the bad filing's date."""
    best = {("eps_diluted", "2025-09-30", "quarterly"): {
                "field": "eps_diluted", "period_end": "2025-09-30", "period_type": "quarterly",
                "value": 20.0, "filed": "2026-11-04", "tag": "EarningsPerShareDiluted"},
            ("net_income", "2025-09-30", "quarterly"): {
                "field": "net_income", "period_end": "2025-09-30", "period_type": "quarterly",
                "value": 5_244_000.0, "filed": "2026-11-04", "tag": "NetIncomeLoss"},
            ("shares_diluted", "2025-09-30", "quarterly"): {
                "field": "shares_diluted", "period_end": "2025-09-30", "period_type": "quarterly",
                "value": 305_679_079.0, "filed": "2026-11-04", "tag": "W (rescaled /1000)"}}
    for end, ni in [("2025-03-31", -8_750_000.0), ("2025-06-30", -4_345_000.0)]:
        best[("net_income", end, "quarterly")] = {"field": "net_income", "period_end": end,
                                                  "period_type": "quarterly", "value": ni,
                                                  "filed": "2026-08-05", "tag": "NetIncomeLoss"}
    raw = [{"field": "eps_diluted", "period_end": "2025-09-30", "period_type": "quarterly",
            "value": 0.02, "filed": "2025-11-05", "tag": "EarningsPerShareDiluted"},
           {"field": "eps_diluted", "period_end": "2025-09-30", "period_type": "quarterly",
            "value": 20.0, "filed": "2026-11-04", "tag": "EarningsPerShareDiluted"}]
    norm._eps_against_its_own_income(best, raw, rescaled={("shares_diluted", "2025-09-30", "quarterly")})
    eps = best[("eps_diluted", "2025-09-30", "quarterly")]
    assert eps["value"] == 0.02 and eps["filed"] == "2026-11-04"


def _best(*rows, pt="quarterly", filed="2026-12-02"):
    """`best` from (field, end, value) triples."""
    return {(f, e, pt): {"field": f, "period_end": e, "period_type": pt, "value": float(v),
                         "filed": filed, "tag": f} for f, e, v in rows}


def _incomes(field="net_income"):
    return [(field, e, v) for e, v in (("2025-03-31", -14_931_000), ("2025-06-30", -10_693_000),
                                       ("2026-03-31", -9_044_000))]


def test_a_count_is_not_rescaled_down_to_an_eps_filed_a_thousand_times_over():
    """LYCA's Q3 2026: 3,255,086 weighted shares before its IPO, -$12.2M, and
    an EPS of -3,740 for -3.74; the cover after the IPO has 57.7 million. The
    count is right; the EPS is the slipped figure and is judged on its own."""
    rows = [_q_row("2026-09-30", 3_255_086), _cover("2026-11-30", 57_703_731),
            _q_row("2026-09-30", -12_170_000, "net_income"),
            _q_row("2026-09-30", -3740, "eps_diluted")]
    rows += [_q_row(e, v, f) for f, e, v in _incomes()]
    out = norm._rescale_share_counts(rows)
    assert next(r for r in out if r["field"] == "shares_diluted")["value"] == 3_255_086


def test_an_eps_a_thousand_times_its_income_over_shares_is_rescaled_without_a_cover():
    """LYCA again: no cover within the window vouches for a pre-IPO count, but
    an EPS of 3,740 beside income over shares of 3.74 is a slip either way."""
    best = _best(("eps_diluted", "2026-09-30", -3740), ("net_income", "2026-09-30", -12_170_000),
                 ("shares_diluted", "2026-09-30", 3_255_086),
                 ("shares_outstanding", "2026-11-30", 57_703_731),
                 *_incomes())
    norm._eps_against_its_own_income(best, [])
    assert best[("eps_diluted", "2026-09-30", "quarterly")]["value"] == -3.74


def test_an_eps_that_is_a_share_count_is_dropped_whatever_the_income():
    """US Antimony Q1 2020: diluted EPS filed as 69,697,150, its share count,
    beside a $321K loss. A small loss left it in place as "maybe the income
    is the broken figure"; no income makes an EPS of 69.7 million real."""
    best = _best(("eps_diluted", "2020-03-31", 69_697_150), ("net_income", "2020-03-31", -321_044),
                 ("shares_diluted", "2020-03-31", 69_697_150),
                 ("net_income", "2019-12-31", -900_000), ("net_income", "2019-09-30", -450_000))
    norm._eps_against_its_own_income(best, [])
    assert ("eps_diluted", "2020-03-31", "quarterly") not in best


def test_an_eps_a_hundred_times_over_is_dropped_beside_a_count_short_of_its_cover():
    """Worksport's Q3 2025: -$4.47M to common over 47,206 shares is -94.71, filed
    as -9,471. The count is a third of a thousandth of the 15.8 million cover —
    a reverse split, not a slip — so the EPS is judged, and nothing repairs it."""
    best = _best(("eps_diluted", "2025-09-30", -9471),
                 ("net_income_to_common", "2025-09-30", -4_470_711),
                 ("shares_diluted", "2025-09-30", 47_206),
                 ("shares_outstanding", "2025-11-12", 15_826_834),
                 ("net_income", "2025-06-30", -1_906_085), ("net_income", "2025-03-31", -2_500_000))
    # Income to common is tagged for this quarter only: its scale is judged
    # against net income's other quarters.
    norm._eps_against_its_own_income(best, [])
    assert ("eps_diluted", "2025-09-30", "quarterly") not in best


def test_a_year_with_no_count_of_its_own_is_judged_by_the_counts_around_it():
    """CervoMed's 2020 10-K: diluted EPS of 53,831,973 on a $16.1M loss, no
    weighted count for the year, quarters around it at 1.6-2.0 million."""
    best = _best(("eps_diluted", "2020-12-31", 53_831_973),
                 ("net_income_to_common", "2020-12-31", -16_135_684),
                 ("net_income_to_common", "2019-12-31", -12e6),
                 ("net_income_to_common", "2018-12-31", -20e6),
                 pt="annual")
    best.update(_best(("shares_diluted", "2021-03-31", 1_649_969),
                      ("shares_diluted", "2021-06-30", 2_037_978)))
    norm._eps_against_its_own_income(best, [])
    assert ("eps_diluted", "2020-12-31", "annual") not in best


def test_a_large_eps_beside_a_count_slipped_against_its_cover_is_left_to_the_count():
    """A real four-figure EPS (Berkshire's class A) beside a count filed a
    thousand times over: the count is the broken figure, and its own rescale
    puts it right. The EPS is not divided down to match it."""
    best = _best(("eps_diluted", "2026-09-30", 40_000), ("net_income", "2026-09-30", 56e9),
                 ("shares_diluted", "2026-09-30", 1_400_000_000),
                 ("shares_outstanding", "2026-10-25", 1_400_500),
                 ("net_income", "2026-06-30", 12e9), ("net_income", "2026-03-31", 30e9))
    norm._eps_against_its_own_income(best, [])
    assert best[("eps_diluted", "2026-09-30", "quarterly")]["value"] == 40_000


def test_an_eps_that_lost_its_sign_gets_it_back():
    """Greenland Acquisition's restated Q3 2024: 4,663 shares after a 1-for-1,200
    reverse split, a $5.1M loss, and an EPS of +1,092 for -1,092."""
    best = _best(("eps_diluted", "2024-09-30", 1092), ("net_income", "2024-09-30", -5_087_000),
                 ("shares_diluted", "2024-09-30", 4_663),
                 ("shares_outstanding", "2024-11-14", 5_772_026),
                 ("net_income", "2024-06-30", -4_489_000), ("net_income", "2024-03-31", -3_000_000))
    norm._eps_against_its_own_income(best, [])
    assert best[("eps_diluted", "2024-09-30", "quarterly")]["value"] == -1092


def test_an_eps_beside_a_net_loss_its_pretax_profit_contradicts_keeps_its_sign():
    """CIK 1047340's Q1 2013: EPS +0.71, net income -$41.1M over 58M shares,
    pretax income +$51.3M. The income's sign is the doubtful one."""
    best = _best(("eps_diluted", "2013-03-29", 0.71), ("net_income", "2013-03-29", -41_100_000),
                 ("pretax_income", "2013-03-29", 51_300_000),
                 ("shares_diluted", "2013-03-29", 58_000_771),
                 ("net_income", "2012-12-28", 40e6), ("net_income", "2012-09-28", 38e6))
    norm._eps_against_its_own_income(best, [])
    assert best[("eps_diluted", "2013-03-29", "quarterly")]["value"] == 0.71


def test_a_count_its_eps_confirms_in_magnitude_is_not_rescaled_to_the_cover():
    """Greenland's 4,663 (EPS +1,092 on a loss) and HIND's 386 shares (EPS
    -1,419 is net income over 386; income to common differs): both counts
    were multiplied a thousand times toward a pre-split cover."""
    rows = [_q_row("2024-09-30", 4_663), _cover("2024-11-14", 5_772_026),
            _q_row("2024-09-30", -5_087_000, "net_income"),
            _q_row("2024-09-30", 1092, "eps_diluted")]
    out = norm._rescale_share_counts(rows)
    assert next(r for r in out if r["field"] == "shares_diluted")["value"] == 4_663
    rows = [_q_row("2024-09-30", 386), _cover("2024-11-14", 712_680),
            _q_row("2024-09-30", -547_772, "net_income"),
            _q_row("2024-09-30", -1_581_000, "net_income_to_common"),
            _q_row("2024-09-30", -1419.1, "eps_diluted")]
    out = norm._rescale_share_counts(rows)
    assert next(r for r in out if r["field"] == "shares_diluted")["value"] == 386


def test_a_first_quarter_is_the_half_year_less_the_second():
    """SpaceX's first 10-Q is for Q2: six months and the quarter, no Q1."""
    def pt(start, end, val, fp):
        return {"start": start, "end": end, "val": val, "fp": fp, "fy": 2026, "form": "10-Q",
                "filed": "2026-08-04", "accn": "a"}
    cf = {"cik": 1181412, "facts": {"us-gaap": {"RevenueFromContractWithCustomerExcludingAssessedTax": {
        "units": {"USD": [pt("2026-01-01", "2026-06-30", 12_508e6, "Q2"),
                          pt("2026-04-01", "2026-06-30", 7_814e6, "Q2")]}}}}}
    rows = [r for r in norm.standardize_company(cf) if r["field"] == "revenue"]
    q = {r["period_end"]: r["value"] for r in rows if r["period_type"] == "quarterly"}
    assert q == {"2026-03-31": 4_694e6, "2026-06-30": 7_814e6}


def test_per_share_and_share_counts_are_not_differenced_into_a_first_quarter():
    def pt(start, end, val):
        return {"start": start, "end": end, "val": val, "fp": "Q2", "fy": 2026, "form": "10-Q",
                "filed": "2026-08-04", "accn": "a"}
    cf = {"cik": 1181412, "facts": {"us-gaap": {
        "EarningsPerShareDiluted": {"units": {"USD/shares": [pt("2026-01-01", "2026-06-30", -1.12),
                                                           pt("2026-04-01", "2026-06-30", -0.09)]}},
        "WeightedAverageNumberOfDilutedSharesOutstanding": {"units": {"shares": [
            pt("2026-01-01", "2026-06-30", 4_879e6), pt("2026-04-01", "2026-06-30", 5_864e6)]}}}}}
    rows = norm.standardize_company(cf)
    assert not [r for r in rows if r["period_end"] == "2026-03-31"]


# --- the fourth quarter on the income statement --------------------------------

def _q(start, end, val, fp, filed):
    return {"start": start, "end": end, "val": val, "fp": fp, "fy": 2025, "filed": filed}


def _revenue_rows(points):
    cf = {"cik": 1045810, "facts": {"us-gaap": {
        "RevenueFromContractWithCustomerExcludingAssessedTax": {"units": {"USD": points}}}}}
    return {(r["period_end"], r["period_type"]): r for r in norm.standardize_company(cf)
            if r["field"] == "revenue"}


def test_the_income_statement_fourth_quarter_is_the_year_less_nine_months():
    """NVIDIA fiscal 2025: the 10-K reports $130.5bn for the year, the Q3 10-Q
    $91.2bn for nine months, so the fourth quarter was $39.3bn."""
    got = _revenue_rows([
        _q("2024-01-29", "2024-04-28", 26.04e9, "Q1", "2024-05-29"),
        _q("2024-04-29", "2024-07-28", 30.04e9, "Q2", "2024-08-28"),
        _q("2024-01-29", "2024-07-28", 56.08e9, "Q2", "2024-08-28"),
        _q("2024-07-29", "2024-10-27", 35.08e9, "Q3", "2024-11-20"),
        _q("2024-01-29", "2024-10-27", 91.16e9, "Q3", "2024-11-20"),
        _q("2024-01-29", "2025-01-26", 130.50e9, "FY", "2025-02-26"),
    ])
    q4 = got[("2025-01-26", "quarterly")]
    assert round(q4["value"] / 1e9, 2) == 39.34
    assert q4["arithmetic"] and q4["first_filed"] == "2025-02-26"
    assert round(got[("2024-10-27", "quarterly")]["value"] / 1e9, 2) == 35.08, "reported Q3 kept"


def test_without_a_year_to_date_column_the_fourth_quarter_is_the_year_less_three():
    got = _revenue_rows([
        _q("2024-01-01", "2024-03-31", 100.0e6, "Q1", "2024-05-01"),
        _q("2024-04-01", "2024-06-30", 110.0e6, "Q2", "2024-08-01"),
        _q("2024-07-01", "2024-09-30", 120.0e6, "Q3", "2024-11-01"),
        _q("2024-01-01", "2024-12-31", 460.0e6, "FY", "2025-02-20"),
    ])
    assert got[("2024-12-31", "quarterly")]["value"] == 130.0e6


def test_a_reported_fourth_quarter_is_never_replaced_and_an_impossible_one_is_refused():
    reported = _revenue_rows([
        _q("2024-01-01", "2024-03-31", 100.0e6, "Q1", "2024-05-01"),
        _q("2024-04-01", "2024-06-30", 110.0e6, "Q2", "2024-08-01"),
        _q("2024-07-01", "2024-09-30", 120.0e6, "Q3", "2024-11-01"),
        _q("2024-10-01", "2024-12-31", 125.0e6, "Q4", "2025-02-20"),
        _q("2024-01-01", "2024-12-31", 460.0e6, "FY", "2025-02-20"),
    ])
    assert reported[("2024-12-31", "quarterly")]["value"] == 125.0e6
    # The year does not cover those quarters (a changed fiscal calendar):
    # a negative quarter of revenue is not a quarter.
    odd = _revenue_rows([
        _q("2024-01-01", "2024-03-31", 100.0e6, "Q1", "2024-05-01"),
        _q("2024-04-01", "2024-06-30", 110.0e6, "Q2", "2024-08-01"),
        _q("2024-07-01", "2024-09-30", 120.0e6, "Q3", "2024-11-01"),
        _q("2024-01-01", "2024-12-31", 300.0e6, "FY", "2025-02-20"),
    ])
    assert ("2024-12-31", "quarterly") not in odd


def test_liabilities_come_from_the_balance_sheet_identity_when_none_is_filed():
    """AMD tags assets and equity, never a liabilities total."""
    def pt(end, val):
        return {"end": end, "val": val, "fp": "Q2", "fy": 2026, "filed": "2026-08-05"}
    cf = {"cik": 2488, "facts": {"us-gaap": {
        "Assets": {"units": {"USD": [pt("2026-06-27", 80.0e9)]}},
        "StockholdersEquity": {"units": {"USD": [pt("2026-06-27", 62.0e9)]}}}}}
    rows = {r["field"]: r for r in norm.standardize_company(cf)}
    assert rows["total_liabilities"]["value"] == 18.0e9
    assert rows["total_liabilities"]["arithmetic"]


def test_new_fields_read_the_tags_filers_use():
    """R&D and SG&A lines, and Microsoft's selling-and-marketing plus G&A."""
    def pt(val):
        return {"start": "2026-04-01", "end": "2026-06-30", "val": val, "fp": "Q4", "fy": 2026,
                "filed": "2026-07-29"}
    cf = {"cik": 789019, "facts": {"us-gaap": {
        "ResearchAndDevelopmentExpense": {"units": {"USD": [pt(8.0e9)]}},
        "SellingAndMarketingExpense": {"units": {"USD": [pt(6.0e9)]}},
        "GeneralAndAdministrativeExpense": {"units": {"USD": [pt(2.0e9)]}},
        "InterestExpenseNonoperating": {"units": {"USD": [pt(0.7e9)]}},
        "NetCashProvidedByUsedInFinancingActivities": {"units": {"USD": [pt(-12.0e9)]}},
        "PaymentsToAcquireBusinessesNetOfCashAcquired": {"units": {"USD": [pt(1.5e9)]}}}}}
    got = {r["field"]: r["value"] for r in norm.standardize_company(cf)
           if r["period_type"] == "quarterly"}
    assert got["research_and_development"] == 8.0e9
    assert got["selling_general_admin"] == 8.0e9
    assert got["interest_expense"] == 0.7e9
    assert got["financing_cash_flow"] == -12.0e9 and got["acquisitions"] == 1.5e9


def test_the_fourth_quarter_eps_is_the_year_less_three_when_net_income_agrees():
    """NetApp fiscal 2026: $6.35 for the year, $1.15 + $1.51 + $1.67 in the
    10-Qs, so $2.02 for the April quarter — $404M over about 200M shares."""
    def pt(start, end, val, fp, filed):
        return {"start": start, "end": end, "val": val, "fp": fp, "fy": 2026, "filed": filed}
    quarters = [("2025-04-26", "2025-07-25", "Q1", "2025-08-27", 1.15, 233e6, 203e6),
                ("2025-07-26", "2025-10-24", "Q2", "2025-11-25", 1.51, 305e6, 202e6),
                ("2025-10-25", "2026-01-23", "Q3", "2026-02-26", 1.67, 334e6, 200e6)]
    fy = ("2025-04-26", "2026-04-24", "FY", "2026-06-05")

    def facts(fy_eps):
        return {"cik": 1002047, "facts": {"us-gaap": {
            "EarningsPerShareDiluted": {"units": {"USD/shares": [
                pt(a, b, e, fp, f) for a, b, fp, f, e, _n, _s in quarters] + [pt(*fy[:2], fy_eps, *fy[2:])]}},
            "NetIncomeLoss": {"units": {"USD": [
                pt(a, b, n, fp, f) for a, b, fp, f, _e, n, _s in quarters] + [pt(*fy[:2], 1276e6, *fy[2:])]}},
            "WeightedAverageNumberOfDilutedSharesOutstanding": {"units": {"shares": [
                pt(a, b, sh, fp, f) for a, b, fp, f, _e, _n, sh in quarters] + [pt(*fy[:2], 201e6, *fy[2:])]}}}}}

    def q4(fy_eps):
        return {(r["field"], r["period_end"], r["period_type"]): r
                for r in norm.standardize_company(facts(fy_eps))}.get(("eps_diluted", "2026-04-24", "quarterly"))

    got = q4(6.35)
    assert got["value"] == 2.02 and got["arithmetic"] and got["first_filed"] == "2026-06-05"
    # A year's EPS the quarter's own earnings cannot produce is refused.
    assert q4(7.35) is None


def test_a_fourth_quarter_profit_is_never_diluted_above_its_basic_eps():
    """VIAV fiscal 2026: a loss year, so its diluted EPS is its basic one, but
    its profitable quarters are diluted. The year less three quarters then put
    the fourth's diluted EPS at $0.15 above its basic $0.14, which dilution
    cannot do (its release: $0.13). Such a figure is refused, not stored."""
    def pt(start, end, val, fp, filed):
        return {"start": start, "end": end, "val": val, "fp": fp, "fy": 2026, "filed": filed}
    # (start, end, fp, filed, basic, diluted, net income, basic shares, diluted shares)
    quarters = [("2025-06-29", "2025-09-27", "Q1", "2025-11-05", -0.60, -0.60, -150e6, 245e6, 245e6),
                ("2025-09-28", "2025-12-27", "Q2", "2026-02-04", 0.10, 0.09, 25e6, 245e6, 255e6),
                ("2025-12-28", "2026-03-28", "Q3", "2026-05-06", 0.20, 0.19, 50e6, 245e6, 250e6)]
    fy = ("2025-06-29", "2026-06-27", "FY", "2026-08-13")

    def series(i, year):
        return [pt(q[0], q[1], q[i], q[2], q[3]) for q in quarters] + [pt(*fy[:2], year, *fy[2:])]

    cf = {"cik": 912093, "facts": {"us-gaap": {
        "EarningsPerShareBasic": {"units": {"USD/shares": series(4, -0.13)}},
        "EarningsPerShareDiluted": {"units": {"USD/shares": series(5, -0.13)}},
        "NetIncomeLoss": {"units": {"USD": series(6, -30e6)}},
        "WeightedAverageNumberOfSharesOutstandingBasic": {"units": {"shares": [
            pt(q[0], q[1], q[7], q[2], q[3]) for q in quarters]}},
        "WeightedAverageNumberOfDilutedSharesOutstanding": {"units": {"shares": [
            pt(q[0], q[1], q[8], q[2], q[3]) for q in quarters]}}}}}
    got = {(r["field"], r["period_end"], r["period_type"]): r["value"]
           for r in norm.standardize_company(cf)}
    assert got[("eps_basic", "2026-06-27", "quarterly")] == 0.17
    assert ("eps_diluted", "2026-06-27", "quarterly") not in got


# ---- IFRS debt -----------------------------------------------------------

def _ifrs_cf(tags: dict[str, float], end: str = "2025-12-31") -> dict:
    """A one-period 40-F companyfacts with the given ifrs-full balance values."""
    def pt(v):
        return {"end": end, "val": v, "fy": 2025, "fp": "FY", "form": "40-F",
                "filed": "2026-03-01"}
    return {"cik": 1, "facts": {"ifrs-full": {
        t: {"units": {"USD": [pt(v)]}} for t, v in tags.items()}}}


def _debt(rows: list[dict]) -> dict[str, tuple[float, str]]:
    return {r["field"]: (r["value"], r["tag"]) for r in rows
            if r["field"] in ("debt_current", "debt_noncurrent", "debt_total")}


def test_ifrs_current_and_long_term_borrowings_map_to_debt():
    """BCE files no total: its current and long-term lines are its debt."""
    from src.transform import normalize
    rows = normalize.standardize_company(_ifrs_cf({
        "CurrentBorrowingsAndCurrentPortionOfNoncurrentBorrowings": 6.155e9,
        "LongtermBorrowings": 34.904e9}))
    d = _debt(rows)
    assert d["debt_current"][0] == 6.155e9 and d["debt_noncurrent"][0] == 34.904e9


def test_ifrs_split_current_debt_is_added_unless_filed_twice():
    from src.transform import normalize
    eni = _debt(normalize.standardize_company(_ifrs_cf({
        "ShorttermBorrowings": 4.93e9, "CurrentPortionOfLongtermBorrowings": 3.43e9,
        "LongtermBorrowings": 20.14e9, "Borrowings": 28.5e9})))
    assert eni["debt_current"] == (8.36e9, "ShorttermBorrowings+CurrentPortionOfLongtermBorrowings")
    novo = _debt(normalize.standardize_company(_ifrs_cf({
        "ShorttermBorrowings": 12.02e9, "CurrentPortionOfLongtermBorrowings": 12.02e9,
        "LongtermBorrowings": 118.94e9, "Borrowings": 130.96e9})))
    assert novo["debt_current"][0] == 12.02e9


def test_one_total_filed_as_current_and_long_term_counts_once():
    """Cenovus: 11.03B under both lines, 11.0B of total borrowings."""
    from src.transform import normalize
    cve = _debt(normalize.standardize_company(_ifrs_cf({
        "CurrentBorrowingsAndCurrentPortionOfNoncurrentBorrowings": 11.03e9,
        "ShorttermBorrowings": 0.0, "CurrentPortionOfLongtermBorrowings": 0.0,
        "LongtermBorrowings": 11.03e9, "Borrowings": 11.0e9})))
    assert "debt_current" not in cve
    assert cve["debt_noncurrent"][0] == 11.03e9 and cve["debt_total"][0] == 11.0e9


# ---- debt and cash under instrument-specific tags --------------------------

def _usgaap_cf(tags: dict[str, float], end: str = "2026-06-30", form: str = "10-Q",
               filed: str = "2026-08-01") -> dict:
    def pt(v):
        return {"end": end, "val": v, "fy": 2026, "fp": "Q2", "form": form,
                "filed": filed}
    return {"cik": 1, "facts": {"us-gaap": {
        t: {"units": {"USD": [pt(v)]}} for t, v in tags.items()}}}


def _fields(rows, *names):
    return {r["field"]: r["value"] for r in rows if r["field"] in names}


def test_unsecured_notes_are_long_term_debt_and_unsecured_total_is_a_total():
    """CME files its notes only as UnsecuredLongTermDebt; Freedom Holding only
    an UnsecuredDebt total, which must not be added to a current line."""
    cme = _fields(norm.standardize_company(_usgaap_cf({
        "UnsecuredLongTermDebt": 3.4242e9, "ShortTermBorrowings": 0.0})),
        "debt_current", "debt_noncurrent")
    assert cme == {"debt_current": 0.0, "debt_noncurrent": 3.4242e9}
    frhc = _fields(norm.standardize_company(_usgaap_cf({"UnsecuredDebt": 1.47e9})),
                   "debt_noncurrent", "debt_total")
    assert frhc == {"debt_total": 1.47e9}


def test_a_line_tagged_cash_is_cash():
    """Schlumberger tags its balance-sheet cash `Cash` and had none without it."""
    slb = _fields(norm.standardize_company(_usgaap_cf({"Cash": 2.74e9})), "cash_and_equivalents")
    assert slb == {"cash_and_equivalents": 2.74e9}


def test_a_derived_quarter_of_the_primary_tag_beats_a_fallback_tags_reported_one():
    """Teradata tags `ShareBasedCompensation` (the cash-flow line, first in the
    map) only year-to-date, and `AllocatedShareBasedCompensationExpense` (a
    partial footnote figure, $17M of a $112M year) per quarter. Derived quarters
    only filled gaps, so the footnote's $5M won the second quarter over the
    $31M the cash-flow statement differences to, and TTM SBC read $67M
    against a filed $121M. Differencing a tag's own cumulative figures is
    arithmetic on what the filer reported; tag priority still applies."""
    def q(start, end, val, fp, filed):
        return {"start": start, "end": end, "val": val, "fy": 2025, "fp": fp,
                "form": "10-Q", "filed": filed}
    cf = {"cik": 816761, "facts": {"us-gaap": {
        "ShareBasedCompensation": {"units": {"USD": [
            q("2025-01-01", "2025-03-31", 22e6, "Q1", "2025-05-07"),
            q("2025-01-01", "2025-06-30", 53e6, "Q2", "2025-08-06"),
        ]}},
        "AllocatedShareBasedCompensationExpense": {"units": {"USD": [
            q("2025-01-01", "2025-03-31", 4e6, "Q1", "2025-05-07"),
            q("2025-04-01", "2025-06-30", 5e6, "Q2", "2025-08-06"),
        ]}},
    }}}
    got = _index(norm.standardize_company(cf))
    q1 = got[("sbc", "2025-03-31", "quarterly")]
    q2 = got[("sbc", "2025-06-30", "quarterly")]
    assert (q1["value"], q1["tag"]) == (22e6, "ShareBasedCompensation")
    assert (q2["value"], q2["tag"]) == (31e6, "ShareBasedCompensation")


def test_a_reported_quarter_of_the_same_tag_still_beats_its_derived_one():
    """The filer's own discrete figure wins over arithmetic on the same tag."""
    def q(start, end, val, fp):
        return {"start": start, "end": end, "val": val, "fy": 2025, "fp": fp,
                "form": "10-Q", "filed": "2025-08-06"}
    cf = {"cik": 1, "facts": {"us-gaap": {
        "ShareBasedCompensation": {"units": {"USD": [
            q("2025-01-01", "2025-03-31", 22e6, "Q1"),
            q("2025-01-01", "2025-06-30", 53e6, "Q2"),
            q("2025-04-01", "2025-06-30", 30e6, "Q2"),
        ]}},
    }}}
    got = _index(norm.standardize_company(cf))
    assert got[("sbc", "2025-06-30", "quarterly")]["value"] == 30e6


def test_a_component_filed_only_year_to_date_still_reaches_each_quarter():
    """Viavi files no D&A total, so it is Depreciation + AmortizationOfIntangible
    Assets. Depreciation is tagged only year-to-date, amortization per quarter;
    the sum used discrete points only, so Q2 and Q3 read amortization alone
    ($6.3M, $7.4M) and the year-less-three-quarters step put $37.9M in Q4."""
    def p(start, end, val, fp, form="10-Q"):
        return {"start": start, "end": end, "val": val, "fy": 2026, "fp": fp,
                "form": form, "filed": "2026-08-13"}
    cf = {"cik": 912093, "facts": {"us-gaap": {
        "Depreciation": {"units": {"USD": [
            p("2025-06-29", "2025-09-27", 9.8e6, "Q1"),
            p("2025-06-29", "2025-12-27", 19.8e6, "Q2"),
            p("2025-06-29", "2026-03-28", 30.1e6, "Q3"),
            p("2025-06-29", "2026-06-27", 40.4e6, "FY", "10-K"),
        ]}},
        "AmortizationOfIntangibleAssets": {"units": {"USD": [
            p("2025-06-29", "2025-09-27", 1.5e6, "Q1"),
            p("2025-09-28", "2025-12-27", 6.3e6, "Q2"),
            p("2025-06-29", "2025-12-27", 7.8e6, "Q2"),
            p("2025-12-28", "2026-03-28", 7.4e6, "Q3"),
            p("2025-06-29", "2026-03-28", 15.2e6, "Q3"),
            p("2025-06-29", "2026-06-27", 22.5e6, "FY", "10-K"),
        ]}},
    }}}
    got = _index(norm.standardize_company(cf))
    q = {end: round(got[("depreciation_amortization", end, "quarterly")]["value"] / 1e5) / 10
         for end in ("2025-09-27", "2025-12-27", "2026-03-28", "2026-06-27")}
    assert q == {"2025-09-27": 11.3, "2025-12-27": 16.3, "2026-03-28": 17.7, "2026-06-27": 17.6}
    assert got[("depreciation_amortization", "2026-06-27", "annual")]["value"] == 62.9e6


def _fact(field: str, end: str, value: float, period_type: str = "quarterly") -> dict:
    return {"field": field, "period_end": end, "period_type": period_type, "value": value, "tag": field}


def test_a_lone_neighbour_rescales_only_when_the_filers_arithmetic_agrees():
    """JBS listed in 2025: two covers, the June 2026 one a thousand times over
    (valued at $14.6 trillion). One neighbour is enough when net income over
    diluted EPS for the same period confirms the corrected count; the correct
    December cover, whose own arithmetic says 1.07 billion, is left alone."""
    rows = [_cover("2025-12-31", 1_068_508_877), _cover("2026-06-30", 1_070_929_187_000),
            _fact("net_income", "2025-12-31", 2_024_333_000, "annual"),
            _fact("eps_diluted", "2025-12-31", 1.89, "annual"),
            _fact("net_income", "2026-06-30", -102_109_000), _fact("eps_diluted", "2026-06-30", -0.09)]
    out = norm._rescale_cover_counts(rows)
    assert out[1]["value"] == 1_070_929_187 and "rescaled /1000" in out[1]["tag"]
    assert out[0]["value"] == 1_068_508_877


def test_a_lone_neighbour_without_a_witness_changes_nothing():
    rows = [_cover("2025-12-31", 1_068_508_877), _cover("2026-06-30", 1_070_929_187_000)]
    assert [r["value"] for r in norm._rescale_cover_counts(rows)] == [1_068_508_877, 1_070_929_187_000]


def test_a_cover_with_no_neighbour_rescales_on_the_filers_arithmetic_alone():
    """JBS's current companyfacts document holds only the broken June cover."""
    rows = [_cover("2026-06-30", 1_070_929_187_000),
            _fact("net_income", "2026-06-30", -102_109_000), _fact("eps_diluted", "2026-06-30", -0.09)]
    assert norm._rescale_cover_counts(rows)[0]["value"] == 1_070_929_187
    # Without the arithmetic a lone cover is left exactly as filed.
    assert norm._rescale_cover_counts(rows[:1])[0]["value"] == 1_070_929_187_000


def _std_field(cf, field, period_end="2025-12-31"):
    return next((r for r in norm.standardize_company(cf)
                 if r["field"] == field and r["period_end"] == period_end), None)


def test_an_insurers_premiums_claims_and_investments_are_standardised():
    """Lemonade's revenue grew 65% on less reinsurance while its premiums grew
    ~32%: the ratings need the premium lines themselves, and its liquidity
    sits in investments, not cash."""
    cf = _cf(PremiumsEarnedNet=526_000_000, PremiumsWrittenGross=1_100_000_000,
             PremiumsWrittenNet=763_500_000, PolicyholderBenefitsAndClaimsIncurredNet=347_000_000,
             Investments=777_700_000, LiabilityForClaimsAndClaimsAdjustmentExpense=307_500_000,
             UnearnedPremiums=661_700_000)
    want = {"premiums_earned_net": 526_000_000, "premiums_written_gross": 1_100_000_000,
            "premiums_written_net": 763_500_000, "claims_incurred_net": 347_000_000,
            "investments": 777_700_000, "claims_reserves": 307_500_000, "unearned_premiums": 661_700_000}
    for field, value in want.items():
        row = _std_field(cf, field)
        assert row is not None and row["value"] == value, field


def test_gross_written_premium_falls_back_to_direct_premium():
    row = _std_field(_cf(DirectPremiumsWritten=900_000_000), "premiums_written_gross")
    assert row is not None and row["value"] == 900_000_000


def test_claims_incurred_read_the_reserve_rollforward_line_too():
    # Hippo and Root tag their incurred losses only in the reserve roll-forward.
    row = _std_field(_cf(LiabilityForUnpaidClaimsAndClaimsAdjustmentExpenseIncurredClaims1=420_000_000),
                     "claims_incurred_net")
    assert row is not None and row["value"] == 420_000_000


def test_a_proxy_statement_never_replaces_the_audited_figure():
    """Doximity's July proxy repeats fiscal 2026 net income, rounded, in its
    pay-versus-performance table. Filed after the 10-K it was the latest value
    and won: $196.1M against $196,051K."""
    cf = {"cik": 1516513, "facts": {"us-gaap": {"NetIncomeLoss": {"units": {"USD": [
        {"start": "2025-04-01", "end": "2026-03-31", "fp": "FY", "fy": 2026,
         "form": "10-K", "filed": "2026-05-19", "val": 196_051_000},
        {"start": "2025-04-01", "end": "2026-03-31", "fp": "FY", "fy": 2026,
         "form": "DEF 14A", "filed": "2026-07-15", "val": 196_100_000},
    ]}}}}}
    rows = [r for r in norm.standardize_company(cf) if r["field"] == "net_income"]
    assert [(r["period_type"], r["value"]) for r in rows] == [("annual", 196_051_000)]
    assert rows[0]["filed"] == "2026-05-19"


def test_capitalised_software_is_its_own_fact():
    rows = norm.standardize_company(_cf(PaymentsToDevelopSoftware=-8_901_000))
    got = [(r["field"], r["value"]) for r in rows if r["field"] == "capitalized_software"]
    assert got == [("capitalized_software", 8_901_000)]


def _sec_point(start, end, val, form, filed, fp):
    return {**({"start": start} if start else {}), "end": end, "val": val,
            "form": form, "filed": filed, "fp": fp, "fy": int(end[:4])}


def test_a_lesser_tag_the_filer_shows_is_another_concept_never_replaces_the_first():
    """NuScale's June 2023 10-Q shows parent equity ($110.1M) and total equity
    ($224.2M) side by side. Later 10-Qs repeat only the total, in the equity
    roll-forward, and as the latest filing it replaced the parent figure."""
    cf = {"cik": 1822966, "facts": {"us-gaap": {
        "StockholdersEquity": {"units": {"USD": [
            _sec_point(None, "2023-06-30", 110_064_000, "10-Q", "2023-08-09", "Q2")]}},
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest": {"units": {
            "USD": [_sec_point(None, "2023-06-30", 224_204_000, "10-Q", "2023-08-09", "Q2"),
                    _sec_point(None, "2023-06-30", 224_204_000, "10-Q", "2024-11-08", "Q3")]}},
    }}}
    eq = [r for r in norm.standardize_company(cf) if r["field"] == "stockholders_equity"]
    assert [(r["value"], r["tag"]) for r in eq] == [(110_064_000, "StockholdersEquity")]


def test_a_fourth_quarter_is_differenced_from_the_tag_its_year_uses():
    """GM tags total `Revenues` and the ASC 606 slice in every filing. Its Q4 of
    2022 came from the slice ($39.8B) beside a total year ($156.7B)."""
    def series(q1, q2, q3, nine, year):
        return [_sec_point("2022-01-01", "2022-03-31", q1, "10-Q", "2022-04-27", "Q1"),
                _sec_point("2022-04-01", "2022-06-30", q2, "10-Q", "2022-07-26", "Q2"),
                _sec_point("2022-07-01", "2022-09-30", q3, "10-Q", "2022-10-25", "Q3"),
                _sec_point("2022-01-01", "2022-09-30", nine, "10-Q", "2022-10-25", "Q3"),
                _sec_point("2022-01-01", "2022-12-31", year, "10-K", "2023-01-31", "FY")]
    cf = {"cik": 1467858, "facts": {"us-gaap": {
        "RevenueFromContractWithCustomerExcludingAssessedTax": {"units": {"USD": series(
            32_824, 32_614, 38_703, 104_141, 143_975)}},
        "Revenues": {"units": {"USD": series(35_979, 35_759, 41_889, 113_627, 156_735)}},
    }}}
    rev = {(r["period_end"], r["period_type"]): r for r in norm.standardize_company(cf)
           if r["field"] == "revenue"}
    q4 = rev[("2022-12-31", "quarterly")]
    assert (q4["value"], q4["tag"]) == (43_108, "Revenues")
    assert sum(rev[(e, "quarterly")]["value"] for e in
               ("2022-03-31", "2022-06-30", "2022-09-30", "2022-12-31")) == 156_735


def test_a_utilitys_total_operating_revenue_is_revenue():
    """Xcel and DTE tag no `Revenues`: their total is regulated plus
    unregulated operating revenue, and without it they had no revenue."""
    row = _revenue(_cf(RegulatedAndUnregulatedOperatingRevenue=14_206_000_000,
                       RegulatedOperatingRevenueGas=2_645_000_000))
    assert row["value"] == 14_206_000_000
    assert row["tag"] == "RegulatedAndUnregulatedOperatingRevenue"


def test_reported_minority_interest_proves_total_equity_is_not_parent_equity():
    """No filing shows both equity tags for the period, so the first proof
    does not apply; the filer's own minority interest does."""
    cf = {"cik": 1, "facts": {"us-gaap": {
        "StockholdersEquity": {"units": {"USD": [
            _sec_point(None, "2024-12-31", 500, "10-K", "2025-02-20", "FY")]}},
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest": {"units": {
            "USD": [_sec_point(None, "2024-12-31", 620, "10-K", "2026-02-20", "FY")]}},
        "MinorityInterest": {"units": {"USD": [
            _sec_point(None, "2024-12-31", 120, "10-K", "2025-02-20", "FY")]}},
    }}}
    eq = [r for r in norm.standardize_company(cf) if r["field"] == "stockholders_equity"]
    assert [r["value"] for r in eq] == [500]


def test_a_total_alone_less_its_minority_interest_is_parent_equity():
    """An IFRS filer that tags only `Equity` and its `NoncontrollingInterests`:
    shareholders' equity is the one less the other."""
    cf = {"cik": 1, "facts": {"ifrs-full": {
        "Equity": {"units": {"USD": [
            _sec_point(None, "2025-12-31", 166_000, "20-F", "2026-03-18", "FY")]}},
        "NoncontrollingInterests": {"units": {"USD": [
            _sec_point(None, "2025-12-31", 124_000, "20-F", "2026-03-18", "FY")]}},
    }}}
    eq = [r for r in norm.standardize_company(cf) if r["field"] == "stockholders_equity"]
    assert [(r["value"], r["tag"]) for r in eq] == [(42_000, "Equity-MinorityInterest")]
    assert eq[0]["arithmetic"]


def test_a_minority_interest_above_the_total_is_a_deficit_on_the_same_balance_sheet():
    def cf(mi_filed):
        return {"cik": 1, "facts": {"us-gaap": {
            "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest": {"units": {
                "USD": [_sec_point(None, "2017-09-30", 26_640, "10-Q", "2017-11-08", "Q3")]}},
            "MinorityInterest": {"units": {"USD": [
                _sec_point(None, "2017-09-30", 27_832, "10-Q", mi_filed, "Q3")]}},
        }}}
    def eq(c):
        return [r["value"] for r in norm.standardize_company(c) if r["field"] == "stockholders_equity"]
    assert eq(cf("2017-11-08")) == [-1_192]
    assert eq(cf("2018-05-08")) == [26_640]


def test_a_total_alone_without_minority_interest_stands():
    cf = {"cik": 1, "facts": {"us-gaap": {
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest": {"units": {
            "USD": [_sec_point(None, "2025-12-31", 620, "10-K", "2026-02-20", "FY")]}},
        "MinorityInterest": {"units": {"USD": [
            _sec_point(None, "2025-12-31", 0, "10-K", "2026-02-20", "FY")]}},
    }}}
    eq = [r for r in norm.standardize_company(cf) if r["field"] == "stockholders_equity"]
    assert [r["value"] for r in eq] == [620]


def test_without_minority_interest_a_later_total_is_a_restatement_and_stands():
    cf = {"cik": 1, "facts": {"us-gaap": {
        "StockholdersEquity": {"units": {"USD": [
            _sec_point(None, "2024-12-31", 500, "10-K", "2025-02-20", "FY")]}},
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest": {"units": {
            "USD": [_sec_point(None, "2024-12-31", 480, "10-K/A", "2025-06-20", "FY")]}},
    }}}
    eq = [r for r in norm.standardize_company(cf) if r["field"] == "stockholders_equity"]
    assert [r["value"] for r in eq] == [480]


def test_equity_comes_from_a_balance_sheet_where_one_reports_it():
    """A de-SPAC's later 10-Q repeats the period's equity, recast to the
    merged company, in its equity roll-forward. The SPAC's own balance sheet
    for that date is the one that matches its assets."""
    cf = {"cik": 1, "facts": {"us-gaap": {
        "Assets": {"units": {"USD": [
            _sec_point(None, "2025-06-30", 236_694_681, "10-Q", "2025-08-13", "Q2")]}},
        "StockholdersEquity": {"units": {"USD": [
            _sec_point(None, "2025-06-30", -11_732_707, "10-Q", "2025-08-13", "Q2"),
            _sec_point(None, "2025-06-30", 95_310_000, "10-Q", "2026-08-14", "Q2")]}},
    }}}
    eq = [r for r in norm.standardize_company(cf) if r["field"] == "stockholders_equity"]
    assert [r["value"] for r in eq] == [-11_732_707]


def test_a_restated_balance_sheet_still_supersedes():
    cf = {"cik": 1, "facts": {"us-gaap": {
        "Assets": {"units": {"USD": [
            _sec_point(None, "2024-12-31", 1_000, "10-K", "2025-02-20", "FY"),
            _sec_point(None, "2024-12-31", 990, "10-K", "2026-02-20", "FY")]}},
        "StockholdersEquity": {"units": {"USD": [
            _sec_point(None, "2024-12-31", 500, "10-K", "2025-02-20", "FY"),
            _sec_point(None, "2024-12-31", 470, "10-K", "2026-02-20", "FY")]}},
    }}}
    eq = [r for r in norm.standardize_company(cf) if r["field"] == "stockholders_equity"]
    assert [r["value"] for r in eq] == [470]


def test_a_usd_convenience_translation_does_not_hide_later_filings_in_the_home_currency():
    """Lexin tags one year's revenue in USD as a convenience translation;
    every later 20-F reports it in RMB only. Those must not be lost."""
    from src.transform.fx import FxRates

    fx = FxRates([("USD", "2023-01-01", 1.0), ("CNY", "2023-01-01", 7.0),
                  ("USD", "2023-12-31", 1.0), ("CNY", "2023-12-31", 7.0)])
    cf = {"cik": 1708259, "facts": {"us-gaap": {"Revenues": {"units": {
        "USD": [_sec_point("2022-01-01", "2022-12-31", 1_500_000_000, "20-F", "2023-04-20", "FY")],
        "CNY": [_sec_point("2022-01-01", "2022-12-31", 10_500_000_000, "20-F", "2023-04-20", "FY"),
                _sec_point("2023-01-01", "2023-12-31", 13_057_082_000, "20-F", "2026-04-29", "FY")],
    }}}}}
    rev = {r["period_end"]: r["value"] for r in norm.standardize_company(cf, fx=fx)
           if r["field"] == "revenue" and r["period_type"] == "annual"}
    assert rev["2022-12-31"] == 1_500_000_000       # the filer's own USD figure stands
    assert abs(rev["2023-12-31"] - 13_057_082_000 / 7.0) < 1   # the later RMB year is kept


def test_a_balance_at_one_date_is_one_figure_whatever_the_period_type():
    """Banc of California's December 2022 balance: $9.2B in the 10-Q's
    comparative, $41.2B in the 10-K recast to PacWest. The later one serves both."""
    cf = {"cik": 1169770, "facts": {"us-gaap": {"Assets": {"units": {"USD": [
        _sec_point(None, "2022-12-31", 9_197_016_000, "10-Q", "2023-11-09", "Q3"),
        _sec_point(None, "2022-12-31", 41_228_936_000, "10-K", "2024-02-29", "FY"),
    ]}}}}}
    rows = [r for r in norm.standardize_company(cf) if r["field"] == "total_assets"]
    assert {r["value"] for r in rows} == {41_228_936_000}


def test_a_share_count_is_refereed_on_income_to_common_not_net_income():
    """Wheeler REIT, September 2023 after reverse splits: -$30.0M to common
    over -$11,019.82 is the 2,724 shares filed. Net income (-$14.1M, before
    preferred dividends) implied 1,276, and the stale cover count then
    "rescaled" the real 2,724 to 2.7 million."""
    rows = _share_rows(2_724, 2_700_000) + [
        {"field": "net_income", "period_end": "2026-06-30", "period_type": "quarterly",
         "value": -14_061_000, "tag": "NetIncomeLoss"},
        {"field": "net_income_to_common", "period_end": "2026-06-30", "period_type": "quarterly",
         "value": -30_018_000, "tag": "NetIncomeLossAvailableToCommonStockholdersBasic"},
        {"field": "eps_diluted", "period_end": "2026-06-30", "period_type": "quarterly",
         "value": -11_019.82, "tag": "EarningsPerShareDiluted"},
    ]
    dil = next(r for r in norm._rescale_share_counts(rows) if r["field"] == "shares_diluted")
    assert dil["value"] == 2_724


# --- primary concept: opt-in, and kept across period types ---------------------

def _dur(start, end, val, filed, fp="FY", form="10-K"):
    return {"start": start, "end": end, "val": val, "filed": filed, "fp": fp, "fy": int(end[:4]),
            "form": form}


def test_a_stale_first_ranked_tag_does_not_pin_a_field_without_primary_concept():
    """Hayward files a negative `InterestExpense` component beside its real
    `InterestExpenseDebt`; once the two disagreed in one 10-K, the first tag's
    old row pinned every year, and 2023 read -$7.1M against $73.6M."""
    cf = {"cik": 1834622, "facts": {"us-gaap": {
        "InterestExpense": {"units": {"USD": [
            _dur("2023-01-01", "2023-12-31", -7_084_000, "2024-02-29")]}},
        "InterestExpenseDebt": {"units": {"USD": [
            _dur("2023-01-01", "2023-12-31", 73_584_000, "2024-02-29"),
            _dur("2023-01-01", "2023-12-31", 73_584_000, "2026-02-25")]}},
    }}}
    row = next(r for r in norm.standardize_company(cf)
               if r["field"] == "interest_expense" and r["period_type"] == "annual")
    assert row["value"] == 73_584_000


def test_parent_equity_survives_a_later_total_equity_repeat_under_another_period_type():
    """INNOVATE's later 10-Qs repeat its 2019 equity as total equity and label
    the date fiscal-year, so it sat under the annual key, filed later than the
    quarter's own balance sheet; aligning the keys by filing date alone served
    $430.8M of total equity against $329.9M attributable to the parent."""
    end = "2019-06-30"
    inst = lambda val, filed, fp, form="10-Q": {"end": end, "val": val, "filed": filed, "fp": fp,
                                                "fy": 2019, "form": form}
    cf = {"cik": 1006837, "facts": {"us-gaap": {
        "Assets": {"units": {"USD": [inst(6_883_200_000, "2019-08-08", "Q2")]}},
        "MinorityInterest": {"units": {"USD": [inst(100_900_000, "2019-08-08", "Q2")]}},
        "StockholdersEquity": {"units": {"USD": [inst(329_900_000, "2019-08-08", "Q2")]}},
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest": {"units": {"USD": [
            inst(430_800_000, "2019-08-08", "Q2"), inst(430_800_000, "2020-11-09", "FY")]}},
    }}}
    rows = [r for r in norm.standardize_company(cf)
            if r["field"] == "stockholders_equity" and r["period_end"] == end]
    assert rows and {r["value"] for r in rows} == {329_900_000}, rows


def test_a_cash_fallback_that_names_the_same_line_is_not_overruled():
    """Only restricted-cash-inclusive cash is another concept. Bank of Marin's
    10-K tags a parent-only `Cash` of $3.8M beside $26.3M of `CashAndDueFromBanks`;
    pinning the higher-ranked tag served the $3.8M for the bank."""
    inst = lambda val, filed, form="10-K": {"end": "2015-12-31", "val": val, "filed": filed,
                                            "fp": "FY", "fy": 2015, "form": form}
    cf = {"cik": 1403475, "facts": {"us-gaap": {
        "Assets": {"units": {"USD": [inst(2_031_134_000, "2016-03-11"), inst(2_031_134_000, "2017-03-14")]}},
        "Cash": {"units": {"USD": [inst(3_800_000, "2016-03-11")]}},
        "CashAndDueFromBanks": {"units": {"USD": [inst(26_343_000, "2016-03-11"),
                                                  inst(26_343_000, "2017-03-14")]}},
    }}}
    rows = [r for r in norm.standardize_company(cf) if r["field"] == "cash_and_equivalents"]
    assert rows and {r["value"] for r in rows} == {26_343_000}


def test_a_later_total_with_restricted_cash_does_not_replace_balance_sheet_cash():
    """Astera Labs' Q3 2026 10-Q repeats its September 2025 cash-flow total with
    restricted cash ($141.5M); its Q3 2025 balance sheet said $140.4M of cash.
    0.8% apart is no proof by margin, but the total is another concept."""
    inst = lambda val, filed, fp, fy: {"end": "2025-09-30", "val": val, "filed": filed,
                                       "fp": fp, "fy": fy, "form": "10-Q"}
    cf = {"cik": 1736297, "facts": {"us-gaap": {
        "CashAndCashEquivalentsAtCarryingValue": {"units": {"USD": [inst(140_407_000, "2025-11-05", "Q3", 2025)]}},
        "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents": {"units": {"USD": [
            inst(141_482_000, "2025-11-05", "Q3", 2025), inst(141_482_000, "2026-11-04", "Q3", 2026)]}},
    }}}
    rows = [r for r in norm.standardize_company(cf)
            if r["field"] == "cash_and_equivalents" and r["period_type"] == "quarterly"]
    latest = max(rows, key=lambda r: r["filed"])
    assert latest["value"] == 140_407_000, rows


def _marvell_fy26(refiled: bool = False):
    """Marvell fiscal 2026 as filed: three 10-Q quarters and the 10-K year
    (repeated in the fiscal 2027 10-K when `refiled`)."""
    def pt(start, end, val, fp, filed):
        return {"start": start, "end": end, "val": val, "fp": fp, "fy": 2026, "filed": filed}
    spans = [("2025-02-02", "2025-05-03", "Q1", "2025-05-30"), ("2025-05-04", "2025-08-02", "Q2", "2025-08-29"),
             ("2025-08-03", "2025-11-01", "Q3", "2025-11-26"), ("2025-02-02", "2026-01-31", "FY", "2026-03-11")]
    series = {
        ("NetIncomeLoss", "USD"): (177.9e6, 194.8e6, 1901.3e6, 2670.1e6),
        ("EarningsPerShareDiluted", "USD/shares"): (0.20, 0.22, 2.20, 3.07),
        ("EarningsPerShareBasic", "USD/shares"): (0.21, 0.23, 2.22, 3.10),
        ("WeightedAverageNumberOfDilutedSharesOutstanding", "shares"): (875.6e6, 870.4e6, 863.7e6, 869.7e6),
        ("WeightedAverageNumberOfSharesOutstandingBasic", "shares"): (864.8e6, 862.6e6, 855.8e6, 861.0e6),
    }
    cf = {"cik": 1835632, "facts": {"us-gaap": {
        tag: {"units": {unit: [pt(s[0], s[1], v, s[2], s[3]) for s, v in zip(spans, vals, strict=True)]
                       + ([{**pt(*spans[3][:2], vals[3], "FY", "2027-03-10"), "fy": 2027}]
                          if refiled else [])}}
        for (tag, unit), vals in series.items()}}}
    return {(r["field"], r["period_type"]): r for r in norm.standardize_company(cf)
            if r["period_end"] == "2026-01-31"}


def test_the_fourth_quarter_is_struck_on_its_own_share_count():
    # The year's weighted count is the mean of its quarters', so the fourth
    # quarter's is 4 x 869.7M less the three filed: 869.1M, and $396.1M over
    # it is $0.46, as Marvell's release says. The year less three quarters of
    # rounded EPS gave 0.45, and the basic figure (0.44 against 0.46) was
    # refused outright.
    got = _marvell_fy26()
    assert got[("eps_diluted", "quarterly")]["value"] == 0.46
    assert got[("eps_basic", "quarterly")]["value"] == 0.46
    assert round(got[("shares_diluted", "quarterly")]["value"] / 1e6, 1) == 869.1
    assert round(got[("shares_basic", "quarterly")]["value"] / 1e6, 1) == 860.8


def test_a_basic_count_filed_in_thousands_is_put_on_the_diluted_scale():
    # Nutanix tags its weighted counts without the statement's "in thousands";
    # the diluted count is corrected from EPS, and basic follows it.
    def pt(val):
        return {"start": "2026-02-01", "end": "2026-04-30", "val": val, "fp": "Q3", "fy": 2026,
                "filed": "2026-05-28"}
    cf = {"cik": 1618732, "facts": {"us-gaap": {
        "NetIncomeLoss": {"units": {"USD": [pt(60.0e6)]}},
        "EarningsPerShareDiluted": {"units": {"USD/shares": [pt(0.21)]}},
        "WeightedAverageNumberOfDilutedSharesOutstanding": {"units": {"shares": [pt(292_183)]}},
        "WeightedAverageNumberOfSharesOutstandingBasic": {"units": {"shares": [pt(268_000)]}}}}}
    got = {r["field"]: r["value"] for r in norm.standardize_company(cf)}
    assert got["shares_diluted"] == 292_183_000
    assert got["shares_basic"] == 268_000_000


def test_a_period_keeps_the_fiscal_label_of_its_own_report():
    # A comparative carries the filing's fy/fp: Marvell's Q1 fiscal 2026 was
    # labelled fy 2027 from the next year's 10-Q, and its fiscal year-end
    # balance "Q2" from a later 10-Q.
    def pt(start, end, val, fy, fp, filed):
        return {**({"start": start} if start else {}), "end": end, "val": val, "fy": fy,
                "fp": fp, "filed": filed}
    cf = {"cik": 1835632, "facts": {"us-gaap": {
        "NetIncomeLoss": {"units": {"USD": [
            pt("2025-02-02", "2025-05-03", 177.9e6, 2026, "Q1", "2025-05-30"),
            pt("2025-02-02", "2025-05-03", 177.9e6, 2027, "Q1", "2026-05-29")]}},
        "Assets": {"units": {"USD": [
            pt(None, "2026-01-31", 27.0e9, 2026, "FY", "2026-03-11"),
            pt(None, "2026-01-31", 27.0e9, 2027, "Q2", "2026-08-28")]}}}}}
    rows = {(r["field"], r["period_type"]): r for r in norm.standardize_company(cf)}
    ni = rows[("net_income", "quarterly")]
    assert (ni["fy"], ni["fp"]) == (2026, "Q1")
    assets = [r for r in norm.standardize_company(cf) if r["field"] == "total_assets"]
    assert {(r["period_type"], r["fy"], r["fp"]) for r in assets} <= {("annual", 2026, "FY"),
                                                                     ("quarterly", 2026, "Q4")}


def test_counts_filed_in_thousands_do_not_make_a_fourth_quarter_eps():
    # Every weighted count in thousands (Nutanix-style): the share route agrees
    # with itself at ~$205 a share; the filed EPS says ~$0.20. Refused, as before.
    def pt(start, end, val, fp, filed):
        return {"start": start, "end": end, "val": val, "fp": fp, "fy": 2026, "filed": filed}
    spans = [("2025-08-01", "2025-10-31", "Q1", "2025-11-30"), ("2025-11-01", "2026-01-31", "Q2", "2026-02-28"),
             ("2026-02-01", "2026-04-30", "Q3", "2026-05-30"), ("2025-08-01", "2026-07-31", "FY", "2026-09-20")]
    series = {("NetIncomeLoss", "USD"): (60e6, 60e6, 60e6, 240e6),
              ("EarningsPerShareDiluted", "USD/shares"): (0.21, 0.21, 0.21, 0.82),
              ("WeightedAverageNumberOfDilutedSharesOutstanding", "shares"): (292_183, 292_101, 292_217, 292_167)}
    cf = {"cik": 1618732, "facts": {"us-gaap": {
        tag: {"units": {unit: [pt(s[0], s[1], v, s[2], s[3]) for s, v in zip(spans, vals, strict=True)]}}
        for (tag, unit), vals in series.items()}}}
    q4 = {r["field"]: r["value"] for r in norm.standardize_company(cf)
          if r["period_end"] == "2026-07-31" and r["period_type"] == "quarterly"}
    assert q4.get("eps_diluted") is None or q4["eps_diluted"] < 1
    assert q4.get("shares_diluted") is None or q4["shares_diluted"] > 1e6


def test_a_fourth_quarter_row_carries_its_years_label():
    got = _marvell_fy26(refiled=True)
    q4 = got[("eps_diluted", "quarterly")]
    assert (q4["fy"], q4["fp"]) == (2026, "Q4")


def test_a_banks_long_term_debt_is_mapped():
    """JPMorgan and U.S. Bancorp file their long-term debt only as
    LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities ($460.5B
    and $58.7B at June 2026). Unmapped, their total debt read as short-term
    borrowings alone, and net debt, EV and debt to EBITDA with it."""
    jpm = _fields(norm.standardize_company(_usgaap_cf({
        "ShortTermBorrowings": 72.4e9,
        "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities": 460.5e9})),
        "debt_current", "debt_noncurrent", "debt_total")
    assert jpm == {"debt_current": 72.4e9, "debt_total": 460.5e9}


def test_a_footnote_at_face_value_gives_way_to_the_balance_sheet():
    """Nebius's 20-F tags $4,836.8M as DebtInstrumentCarryingAmount beside a
    $650.4M unamortized discount: face less discount ($4,186.4M) is about its
    balance-sheet debt ($4,127.7M), so the footnote figure is face value, not
    carrying, and as the larger total it put $0.7B of debt into net debt and EV."""
    nbis = _fields(norm.standardize_company(_usgaap_cf({
        "LongTermDebtCurrent": 24.5e6, "LongTermDebtNoncurrent": 4103.2e6,
        "DebtInstrumentCarryingAmount": 4836.8e6, "DebtInstrumentUnamortizedDiscountPremiumNet": 650.4e6})),
        "debt_current", "debt_noncurrent", "debt_total")
    assert nbis == {"debt_current": 24.5e6, "debt_noncurrent": 4103.2e6}


def test_a_footnote_total_stands_where_the_discount_does_not_explain_it():
    # CoreWeave-style: lines on its own extension elements, the footnote the
    # only standard total. A discount that leaves it far above the lines, or
    # no discount at all, leaves the footnote as filed.
    far = _fields(norm.standardize_company(_usgaap_cf({
        "LongTermDebtCurrent": 1.0e9, "DebtInstrumentCarryingAmount": 35.6e9,
        "DebtInstrumentUnamortizedDiscountPremiumNet": 0.4e9})), "debt_total")
    none = _fields(norm.standardize_company(_usgaap_cf({
        "LongTermDebtCurrent": 24.5e6, "LongTermDebtNoncurrent": 4103.2e6,
        "DebtInstrumentCarryingAmount": 4836.8e6})), "debt_total")
    assert far == {"debt_total": 35.6e9}
    assert none == {"debt_total": 4836.8e6}


def test_a_total_with_current_maturities_is_never_a_long_term_line():
    """96 filers (Coca-Cola, RTX, Amphenol...) file the same total beside a
    current-maturities line; as a long-term line it would count that portion
    twice, so it is a total, compared against the lines."""
    ko = _fields(norm.standardize_company(_usgaap_cf({
        "LongTermDebtCurrent": 1.0e9, "LongTermDebtAndCapitalLeaseObligations": 9.0e9,
        "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities": 10.0e9})),
        "debt_current", "debt_noncurrent", "debt_total")
    assert ko == {"debt_current": 1.0e9, "debt_noncurrent": 9.0e9, "debt_total": 10.0e9}


def test_a_community_banks_borrowings_are_mapped():
    """Regional banks tag their term borrowings as subordinated debt, junior
    subordinated notes or long-term FHLB advances: long-term lines.
    Cullen/Frost, Trustmark and over a hundred more had no long-term debt."""
    sub = _fields(norm.standardize_company(_usgaap_cf({
        "ShortTermBorrowings": 6e6, "SubordinatedDebt": 86e6})), "debt_noncurrent")
    assert sub == {"debt_noncurrent": 86e6}
    jr = _fields(norm.standardize_company(_usgaap_cf({"JuniorSubordinatedNotes": 6e6})),
                 "debt_noncurrent")
    assert jr == {"debt_noncurrent": 6e6}
    fhlb = _fields(norm.standardize_company(_usgaap_cf({
        "ShortTermBorrowings": 29e6, "FederalHomeLoanBankAdvancesLongTerm": 27e6})),
        "debt_current", "debt_noncurrent")
    assert fhlb == {"debt_current": 29e6, "debt_noncurrent": 27e6}


def test_a_debt_component_alone_is_no_total():
    """FHLB advances, other borrowings and other long-term debt are pieces of a
    filer's debt. Mapped as a total they stood alone as one: Ameriprise's
    $200M of FHLB advances against ~$3bn of debt, Community Trust's $0.28M
    against $373M, Great Southern and AGNC at 0, with D/E near 0 to match."""
    for tag in ("AdvancesFromFederalHomeLoanBanks", "FederalHomeLoanBankAdvances",
                "OtherBorrowings", "OtherLongTermDebt"):
        for extra in ({}, {"ShortTermBorrowings": 508e6}):
            got = _fields(norm.standardize_company(_usgaap_cf({tag: 328e6, **extra})),
                          "debt_noncurrent", "debt_total")
            assert got == {}, tag


def test_a_new_debt_tag_filed_at_zero_or_below_is_not_reported():
    """A component filed at 0 (Great Southern's FHLB advances) would read as a
    complete, debt-free sheet; a negative one (Potomac Bancshares, -$1.22M)
    is no debt figure at all."""
    for tag in ("SubordinatedDebt", "JuniorSubordinatedNotes", "FederalHomeLoanBankAdvancesLongTerm",
                "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities"):
        for v in (0.0, -1.22e6):
            got = _fields(norm.standardize_company(_usgaap_cf({"ShortTermBorrowings": 5e6, tag: v})),
                          "debt_noncurrent", "debt_total")
            assert got == {}, (tag, v)


def _periods_cf(periods: dict[tuple[str, str, str], dict[str, float]]) -> dict:
    """{(end, fp, form): {tag: value}} as companyfacts."""
    facts: dict = {}
    for (end, fp, form), tags in periods.items():
        for t, v in tags.items():
            facts.setdefault(t, {"units": {"USD": []}})["units"]["USD"].append(
                {"end": end, "val": v, "fy": int(end[:4]), "fp": fp, "form": form,
                 # Forty days after a quarter: a filing never precedes its period.
                 "filed": (date.fromisoformat(end) + timedelta(days=40)).isoformat()
                 if fp != "FY" else f"{int(end[:4]) + 1}-02-20"})
    return {"cik": 1, "facts": {"us-gaap": facts}}


#: A regional bank: its 10-K tags long-term debt, its 10-Qs only the
#: subordinated notes that are part of it.
_SUB_ONLY_QUARTERS = _periods_cf({
    ("2025-12-31", "FY", "10-K"): {"ShortTermBorrowings": 40e6, "LongTermDebt": 500e6,
                                   "SubordinatedDebt": 100e6},
    ("2026-03-31", "Q1", "10-Q"): {"ShortTermBorrowings": 45e6, "SubordinatedDebt": 100e6},
    ("2026-06-30", "Q2", "10-Q"): {"ShortTermBorrowings": 50e6, "SubordinatedDebt": 100e6},
})


def test_a_quarters_subordinated_notes_leave_the_year_end_debt_to_be_carried():
    """A 10-Q's subordinated notes beside a 10-K's larger long-term debt are a
    part of it, not the whole: kept, they would stop the engine carrying the
    year-end figure into the quarter (_carried_debt_sql), and $500M of debt
    would read as $100M."""
    rows = norm.standardize_company(_SUB_ONLY_QUARTERS)
    nc = {(r["period_end"], r["period_type"]): r["value"] for r in rows if r["field"] == "debt_noncurrent"}
    assert nc == {("2025-12-31", "annual"): 500e6}
    # A bank whose 10-K has only the notes too keeps them every quarter.
    only = _periods_cf({k: {t: v for t, v in tags.items() if t != "LongTermDebt"}
                        for k, tags in {
                            ("2025-12-31", "FY", "10-K"): {"ShortTermBorrowings": 40e6, "SubordinatedDebt": 100e6},
                            ("2026-03-31", "Q1", "10-Q"): {"ShortTermBorrowings": 45e6, "SubordinatedDebt": 100e6},
                        }.items()})
    nc = {r["period_end"] for r in norm.standardize_company(only) if r["field"] == "debt_noncurrent"}
    assert nc == {"2025-12-31", "2026-03-31"}


def _engine_noncurrent(cf: dict, period_type: str = "quarterly") -> list[str]:
    """Each period's long-term debt as the metric engine reads it: the filed
    row, else the real `_carried_debt_sql`, over `cf` normalized into chDB."""
    pytest.importorskip("chdb")
    import chdb.session as chs

    from src.load import compute, migrate

    sess = chs.Session()
    sess.query("DROP DATABASE IF EXISTS carryq")
    sess.query("CREATE DATABASE carryq ENGINE = Atomic")
    sess.query("USE carryq")
    ddl = os.path.join(os.path.dirname(migrate.__file__), "..", "db", "clickhouse", "ddl")
    for f in ("002_gold.sql", "004_lineage.sql", "020_financials_first_filed.sql"):
        for stmt in migrate.statements(os.path.join(ddl, f)):
            if "financials_std " in stmt or "financials_std\n" in stmt or "financials_std(" in stmt:
                sess.query(stmt)
    cols = [c for c in str(sess.query("SELECT name FROM system.columns WHERE database = 'carryq' "
                                      "AND table = 'financials_std'", "CSV")).split()]
    cols = [c.strip('"') for c in cols if c.strip('"') != "ingested_at"]
    vals = []
    for r in norm.standardize_company(cf):
        r = {**r, "symbol": "BANK"}
        vals.append("(" + ",".join("NULL" if r.get(c) is None else
                                   (repr(r[c]) if isinstance(r[c], (int, float)) and not isinstance(r[c], bool)
                                    else ("1" if r[c] is True else "0" if r[c] is False else "'" + str(r[c]) + "'"))
                                   for c in cols) + ")")
    sess.query(f"INSERT INTO financials_std ({', '.join(cols)}) VALUES " + ",".join(vals))
    return str(sess.query(
        "SELECT period_end, argMax(value, prio) FROM ("
        "  SELECT period_end, value, 2 AS prio FROM financials_std "
        f"  WHERE field = 'debt_noncurrent' AND period_type = '{period_type}' "
        "  UNION ALL SELECT period_end, value, 0 AS prio FROM ("
        f"  {compute._carried_debt_sql(['BANK'], period_type)}) WHERE period_type = '{period_type}') "
        "GROUP BY period_end ORDER BY period_end", "CSV")).split()


def test_the_engine_carries_the_year_end_debt_past_a_quarters_subordinated_notes():
    """Through the metric engine: the quarter's long-term debt is the 10-K's
    $500M rolled forward, not the 10-Q's $100M of notes."""
    assert _engine_noncurrent(_SUB_ONLY_QUARTERS) == ['"2026-03-31",500000000', '"2026-06-30",500000000']


def test_a_years_notes_leave_the_prior_years_debt_to_be_carried():
    """FS Bancorp's 2023 10-K files short-term borrowings and $50M of
    subordinated notes, no long-term total; its 2022 total ($186.5M) was
    carried into 2023 before the notes were mapped, and kept, they stopped
    it: 2023's debt read $144M instead of $280M. Annual periods carry too."""
    cf = _facts([
        ("LongTermDebt", "2022-12-31", 186.5e6, "FY", "10-K", "2023-03-15"),
        ("ShortTermBorrowings", "2022-12-31", 20e6, "FY", "10-K", "2023-03-15"),
        ("ShortTermBorrowings", "2023-12-31", 93.746e6, "FY", "10-K", "2024-03-15"),
        ("SubordinatedDebt", "2023-12-31", 50e6, "FY", "10-K", "2024-03-15"),
    ])
    assert _engine_noncurrent(cf, "annual") == ['"2022-12-31",186500000', '"2023-12-31",186500000']


def test_a_component_kept_where_nothing_is_carried_is_never_a_carry_source():
    """Kustom Entertainment: a quarter with notes and no current debt keeps
    them (nothing would be carried there), but a later period's carry must
    still roll the year-end total forward, not those notes."""
    cf = _facts([
        ("LongTermDebt", "2016-12-31", 4e6, "FY", "10-K", "2017-03-15"),
        ("SecuredDebtCurrent", "2016-12-31", 1e6, "FY", "10-K", "2017-03-15"),
        ("SubordinatedDebt", "2017-09-30", 0.6e6, "Q3", "10-Q", "2017-11-14"),
        ("SecuredDebtCurrent", "2017-12-31", 3.26e6, "FY", "10-K", "2018-03-29"),
    ])
    assert _engine_noncurrent(cf, "annual") == ['"2016-12-31",4000000', '"2017-12-31",4000000']


def test_the_engine_and_normalize_agree_on_the_components():
    from src.load import compute
    assert set(compute.DEBT_COMPONENT_TAGS) == norm._DEBT_COMPONENTS


def test_a_component_filed_as_the_same_figure_as_current_debt_is_not_added_to_it():
    """Hanover Bancorp tags its FHLB advances ($59.81M) both as short-term
    borrowings and as long-term FHLB advances; as two lines its debt doubled.
    The same figure, exactly, under both is one borrowing: the long-term
    component gives way. Different figures both stay."""
    same = _fields(norm.standardize_company(_usgaap_cf({
        "ShortTermBorrowings": 59.81e6, "FederalHomeLoanBankAdvancesLongTerm": 59.81e6})),
        "debt_current", "debt_noncurrent")
    assert same == {"debt_current": 59.81e6}
    near = _fields(norm.standardize_company(_usgaap_cf({
        "ShortTermBorrowings": 33.276e6, "SubordinatedDebt": 33.303e6})),
        "debt_current", "debt_noncurrent")
    assert near == {"debt_current": 33.276e6, "debt_noncurrent": 33.303e6}


def test_the_total_with_current_maturities_only_fills_in_for_a_missing_total():
    """Ball files its debt footnote's carrying amount ($7,052M) in the 10-K and
    the total with current maturities ($6,993M) again in a later filing. The
    later filing won, and 11 filers' total debt fell by up to 2%. The bank
    tag fills in only where the filer files no other total for the period."""
    cf = {"cik": 1, "facts": {"us-gaap": {
        "DebtCurrent": {"units": {"USD": [
            {"end": "2025-12-31", "val": 21e6, "fy": 2025, "fp": "FY", "form": "10-K", "filed": "2026-02-20"}]}},
        "DebtInstrumentCarryingAmount": {"units": {"USD": [
            {"end": "2025-12-31", "val": 7052e6, "fy": 2025, "fp": "FY", "form": "10-K", "filed": "2026-02-20"}]}},
        "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities": {"units": {"USD": [
            {"end": "2025-12-31", "val": 6993e6, "fy": 2026, "fp": "Q1", "form": "10-Q", "filed": "2026-05-01"}]}},
    }}}
    rows = norm.standardize_company(cf)
    tot = [r for r in rows if r["field"] == "debt_total" and r["period_type"] == "annual"]
    assert [(r["tag"], r["value"]) for r in tot] == [("DebtInstrumentCarryingAmount", 7052e6)]


def _facts(points: list[tuple[str, str, float, str, str, str]]) -> dict:
    """[(tag, end, value, fp, form, filed)] as companyfacts."""
    facts: dict = {}
    for tag, end, val, fp, form, filed in points:
        facts.setdefault(tag, {"units": {"USD": []}})["units"]["USD"].append(
            {"end": end, "val": val, "fy": int(filed[:4]), "fp": fp, "form": form, "filed": filed})
    return {"cik": 1, "facts": {"us-gaap": facts}}


def _noncurrent(rows, field="debt_noncurrent"):
    return {(r["period_end"], r["period_type"]): (r["tag"], r["value"]) for r in rows if r["field"] == field}


def test_a_filings_own_long_term_debt_wins_over_an_equal_component():
    """First Bancorp's June 2026 10-Q files LongTermDebt and long-term FHLB
    advances, both $200M, after a 10-K with $290M. The tie went to the
    component, which then gave way to the year-end figure, and with no
    current-debt line to carry into, the quarter's debt went from $200M to
    none. The filing's own total is its long-term debt."""
    cf = _facts([
        ("LongTermDebt", "2025-12-31", 290e6, "FY", "10-K", "2026-02-27"),
        ("LongTermDebt", "2026-06-30", 200e6, "Q2", "10-Q", "2026-08-07"),
        ("FederalHomeLoanBankAdvancesLongTerm", "2026-06-30", 200e6, "Q2", "10-Q", "2026-08-07"),
    ])
    nc = _noncurrent(norm.standardize_company(cf))
    assert nc[("2026-06-30", "quarterly")] == ("LongTermDebt", 200e6)


def test_a_later_component_only_comparative_does_not_replace_long_term_debt():
    """Unity Bancorp's 2024 10-K files LongTermDebt of $230.8M; its 2025 10-K
    repeats only $10.3M of subordinated debt for that date. The later filing
    won, and 2024's debt read $10.3M; every year 2018-2024 the same."""
    cf = _facts([
        ("LongTermDebt", "2024-12-31", 230.814e6, "FY", "10-K", "2025-03-07"),
        ("SubordinatedDebt", "2024-12-31", 10.31e6, "FY", "10-K", "2025-03-07"),
        ("SubordinatedDebt", "2024-12-31", 10.31e6, "FY", "10-K", "2026-03-04"),
        ("SubordinatedDebt", "2025-12-31", 10.31e6, "FY", "10-K", "2026-03-04"),
    ])
    nc = _noncurrent(norm.standardize_company(cf))
    assert nc[("2024-12-31", "annual")] == ("LongTermDebt", 230.814e6)
    assert nc[("2025-12-31", "annual")] == ("SubordinatedDebt", 10.31e6)   # nothing fuller


def test_a_component_gives_way_only_where_the_engine_will_carry():
    """A quarter's component yields to the year-end figure only when the
    quarter has a current-debt line (the engine carries only into those);
    without one, dropping it left the quarter with no debt at all (First
    Guaranty, $14.2M to none)."""
    year = [("LongTermDebt", "2025-12-31", 500e6, "FY", "10-K", "2026-02-27")]
    no_current = _noncurrent(norm.standardize_company(_facts(year + [
        ("SubordinatedDebt", "2026-03-31", 100e6, "Q1", "10-Q", "2026-05-08")])))
    assert no_current[("2026-03-31", "quarterly")] == ("SubordinatedDebt", 100e6)
    with_current = _noncurrent(norm.standardize_company(_facts(year + [
        ("SubordinatedDebt", "2026-03-31", 100e6, "Q1", "10-Q", "2026-05-08"),
        ("ShortTermBorrowings", "2026-03-31", 40e6, "Q1", "10-Q", "2026-05-08")])))
    assert ("2026-03-31", "quarterly") not in with_current


def _cumulative(tag: str, points: list[tuple[str, str, float, str, str]]) -> dict:
    """[(start, end, value, fp, filed)] of one tag, as companyfacts."""
    return {"cik": 1, "facts": {"us-gaap": {tag: {"units": {"USD": [
        {"start": s, "end": e, "val": v, "fy": 2026, "fp": fp, "form": "10-Q", "filed": f}
        for s, e, v, fp, f in points]}}}}}


def _quarters(rows, field):
    return {r["period_end"]: r["value"] for r in rows
            if r["field"] == field and r["period_type"] == "quarterly"}


def test_a_cumulative_outflow_that_does_not_difference_yields_no_quarter():
    """Buybacks are `sign: abs`. Taking the absolute value after differencing
    turned a six-month figure below the first quarter's ($250M against $300M)
    into a $50M second quarter, past the guard that drops a negative quarter of
    a field that cannot be negative."""
    rows = norm.standardize_company(_cumulative("PaymentsForRepurchaseOfCommonStock", [
        ("2026-01-01", "2026-03-31", 300e6, "Q1", "2026-05-01"),
        ("2026-01-01", "2026-06-30", 250e6, "Q2", "2026-08-01"),
    ]))
    assert _quarters(rows, "buybacks") == {"2026-03-31": 300e6}


def test_outflows_filed_as_negatives_still_difference_into_quarters():
    """A filer that tags its outflows negative ($-80M, then $-200M for the half)
    bought back $120M in the second quarter, not nothing."""
    rows = norm.standardize_company(_cumulative("PaymentsForRepurchaseOfCommonStock", [
        ("2026-01-01", "2026-03-31", -80e6, "Q1", "2026-05-01"),
        ("2026-01-01", "2026-06-30", -200e6, "Q2", "2026-08-01"),
    ]))
    assert _quarters(rows, "buybacks") == {"2026-03-31": 80e6, "2026-06-30": 120e6}


def test_every_absolute_value_field_is_guarded_as_non_negative():
    """A field stored as an absolute value cannot have a negative quarter, so a
    derived one below zero is a series that does not difference."""
    absolute = {f["field"] for f in norm.load_map() if f.get("sign") == "abs"}
    assert absolute <= norm._NON_NEGATIVE, absolute - norm._NON_NEGATIVE


def test_a_quarter_after_a_genuinely_negative_one_is_differenced_as_filed():
    """Hasbro's stock compensation was -$5.0M in the first quarter of 2024
    (forfeitures reversed it) and $14.8M for the half: the second quarter was
    $19.8M. Making each cumulative figure positive first gave $9.8M."""
    rows = norm.standardize_company(_cumulative("ShareBasedCompensation", [
        ("2024-01-01", "2024-03-31", -5.0e6, "Q1", "2024-05-01"),
        ("2024-01-01", "2024-06-30", 14.8e6, "Q2", "2024-07-31"),
    ]))
    assert _quarters(rows, "sbc")["2024-06-30"] == 19.8e6


def test_a_negative_filer_whose_series_does_not_difference_yields_no_quarter():
    """The mirror of the positive case: $-300M for the quarter, then $-250M
    for the half, read in the filer's own sign, is a quarter of buybacks
    below zero."""
    rows = norm.standardize_company(_cumulative("PaymentsForRepurchaseOfCommonStock", [
        ("2026-01-01", "2026-03-31", -300e6, "Q1", "2026-05-01"),
        ("2026-01-01", "2026-06-30", -250e6, "Q2", "2026-08-01"),
    ]))
    assert _quarters(rows, "buybacks") == {"2026-03-31": 300e6}


def _bal(tags: dict[str, float], end: str = "2026-06-30") -> dict:
    def pt(v):
        return {"end": end, "val": v, "fy": 2026, "fp": "Q2", "form": "10-Q", "filed": "2026-08-10"}
    return {"cik": 1819994, "facts": {"us-gaap": {t: {"units": {"USD": [pt(v)]}} for t, v in tags.items()}}}


def test_long_term_debt_counts_as_a_total_beside_a_smaller_noncurrent_line():
    """Rocket Lab files its convertible notes only as LongTermDebt ($13.1M; $152M
    a year earlier) beside a $1.7M LongTermDebtNoncurrent loan, which the
    non-current line prefers: its debt read $1.7M."""
    got = {r["field"]: r["value"] for r in norm.standardize_company(_bal(
        {"LongTermDebt": 13.129e6, "LongTermDebtNoncurrent": 1.716e6, "Liabilities": 790e6}))}
    assert got["debt_total"] == 13.129e6
    assert got["debt_noncurrent"] == 1.716e6


def test_a_debt_figure_larger_than_all_liabilities_is_a_scale_error():
    """AXIM Biotechnologies tagged LongTermDebt at $4.0 trillion beside $6M of
    liabilities, and Contango a thousand times its debt: no debt line can
    exceed the liabilities it is part of."""
    got = {r["field"]: r["value"] for r in norm.standardize_company(_bal(
        {"LongTermDebt": 4.035e12, "LongTermDebtNoncurrent": 4.04e6, "Liabilities": 6.1e6}))}
    assert "debt_total" not in got


def test_debt_a_utility_shows_under_capitalization_is_kept():
    """Tucson Electric's Liabilities leave out the $2.5bn of long-term debt it
    shows under capitalization: debt above liabilities, but no scale error."""
    got = {r["field"]: r["value"] for r in norm.standardize_company(_bal(
        {"LongTermDebt": 2.525e9, "Liabilities": 1.9e9}))}
    assert got["debt_total"] == 2.525e9


def test_a_quarter_spans_a_tag_switch_when_both_tags_carry_the_same_figures():
    """Alphabet moved its dividends from PaymentsOfDividends to
    PaymentsOfOrdinaryDividends in its 2026 second-quarter 10-Q. The first
    quarter ($2,542M) is only under the old tag and the half year ($5,231M)
    only under the new one, so neither tag's series held Q2 and the quarter
    went missing. Both tags give $4,977M and $7,513M for 2025's half and nine
    months: they are the same line, and Q2 is $2,689M."""
    def pt(start, end, val, fp, filed):
        return {"start": start, "end": end, "val": val, "fp": fp, "fy": 2026,
                "form": "10-Q", "filed": filed, "accn": filed}
    cf = {"cik": 1652044, "facts": {"us-gaap": {
        "PaymentsOfDividends": {"units": {"USD": [
            pt("2025-01-01", "2025-06-30", 4_977e6, "Q2", "2025-07-24"),
            pt("2025-01-01", "2025-09-30", 7_513e6, "Q3", "2025-10-30"),
            pt("2026-01-01", "2026-03-31", 2_542e6, "Q1", "2026-04-30")]}},
        "PaymentsOfOrdinaryDividends": {"units": {"USD": [
            pt("2025-01-01", "2025-06-30", 4_977e6, "Q2", "2026-07-23"),
            pt("2025-01-01", "2025-09-30", 7_513e6, "Q3", "2026-10-29"),
            pt("2026-01-01", "2026-06-30", 5_231e6, "Q2", "2026-07-23"),
            pt("2026-01-01", "2026-09-30", 8_167e6, "Q3", "2026-10-29")]}}}}}
    q = {r["period_end"]: r for r in norm.standardize_company(cf)
         if r["field"] == "dividends_paid" and r["period_type"] == "quarterly"}
    assert q["2026-06-30"]["value"] == 2_689e6
    assert q["2026-06-30"]["first_filed"] == "2026-07-23"
    assert q["2026-09-30"]["value"] == 2_936e6


def test_a_quarter_never_spans_two_tags_that_disagree():
    """Two tags of one field can be different lines (all dividends against
    common only); differencing one's half year against the other's quarter
    would be neither."""
    def pt(start, end, val, fp):
        return {"start": start, "end": end, "val": val, "fp": fp, "fy": 2026,
                "form": "10-Q", "filed": "2026-07-23", "accn": "a"}
    cf = {"cik": 1, "facts": {"us-gaap": {
        "PaymentsOfDividends": {"units": {"USD": [
            pt("2025-01-01", "2025-06-30", 5_100e6, "Q2"),
            pt("2026-01-01", "2026-03-31", 2_600e6, "Q1")]}},
        "PaymentsOfOrdinaryDividends": {"units": {"USD": [
            pt("2025-01-01", "2025-06-30", 4_977e6, "Q2"),
            pt("2026-01-01", "2026-06-30", 5_231e6, "Q2")]}}}}}
    q = {r["period_end"] for r in norm.standardize_company(cf)
         if r["field"] == "dividends_paid" and r["period_type"] == "quarterly"}
    assert "2026-06-30" not in q



def test_a_quarter_spans_a_switch_to_the_continuing_operations_twin():
    """Keel (Bitfarms) tags its financing cash flow as continuing operations
    in its first-quarter 10-Qs and its 10-K, and as the plain total in the
    others, never both in one filing. No span is shared to prove them one
    line, and Q2 2025 ($70.55M half year less $23.57M first quarter), Q4 and
    Q2 2026 went missing. A tag and its continuing-operations twin are one
    line less discontinued operations."""
    def pt(start, end, val, fp, form, filed):
        return {"start": start, "end": end, "val": val, "fp": fp, "fy": 2026,
                "form": form, "filed": filed, "accn": filed}
    cont = "NetCashProvidedByUsedInFinancingActivitiesContinuingOperations"
    cf = {"cik": 1812477, "facts": {"us-gaap": {
        cont: {"units": {"USD": [
            pt("2025-01-01", "2025-03-31", 23_568e3, "Q1", "10-Q", "2026-05-11"),
            pt("2025-01-01", "2025-12-31", 694_278e3, "FY", "10-K", "2026-03-31"),
            pt("2026-01-01", "2026-03-31", -113_126e3, "Q1", "10-Q", "2026-05-11")]}},
        "NetCashProvidedByUsedInFinancingActivities": {"units": {"USD": [
            pt("2025-01-01", "2025-06-30", 70_552e3, "Q2", "10-Q", "2026-08-10"),
            pt("2025-01-01", "2025-09-30", 86_058e3, "Q3", "10-Q", "2026-11-05"),
            pt("2026-01-01", "2026-06-30", 296_384e3, "Q2", "10-Q", "2026-08-10")]}}}}}
    q = {r["period_end"]: r["value"] for r in norm.standardize_company(cf)
         if r["field"] == "financing_cash_flow" and r["period_type"] == "quarterly"}
    assert q["2025-06-30"] == 46_984e3
    assert q["2025-12-31"] == 608_220e3
    assert q["2026-06-30"] == 409_510e3


def test_continuing_operations_twins_that_disagree_lend_nothing():
    """Where both are filed for one span and differ, discontinued operations
    are material: the twins are two lines."""
    def pt(start, end, val, fp):
        return {"start": start, "end": end, "val": val, "fp": fp, "fy": 2026,
                "form": "10-Q", "filed": "2026-07-23", "accn": "a"}
    cont = "NetCashProvidedByUsedInFinancingActivitiesContinuingOperations"
    cf = {"cik": 1, "facts": {"us-gaap": {
        cont: {"units": {"USD": [pt("2025-01-01", "2025-06-30", 50e6, "Q2"),
                                 pt("2026-01-01", "2026-03-31", 20e6, "Q1")]}},
        "NetCashProvidedByUsedInFinancingActivities": {"units": {"USD": [
            pt("2025-01-01", "2025-06-30", 80e6, "Q2"),
            pt("2026-01-01", "2026-06-30", 70e6, "Q2")]}}}}}
    q = {r["period_end"] for r in norm.standardize_company(cf)
         if r["field"] == "financing_cash_flow" and r["period_type"] == "quarterly"}
    assert "2026-06-30" not in q


def _da(tags: dict) -> dict:
    def pt(start, end, val, filed):
        return {"start": start, "end": end, "val": val, "fp": "Q1", "fy": 2027,
                "form": "10-Q", "filed": filed, "accn": filed}
    return {"cik": 820318, "facts": {"us-gaap": {
        t: {"units": {"USD": [pt(*p) for p in pts]}} for t, pts in tags.items()}}}


def test_a_component_moved_to_another_tag_still_counts_where_the_filer_proves_it():
    """Coherent moved its intangibles amortization to
    OtherAmortizationOfDeferredCharges in its September 2026 10-Q, restating
    the year-ago quarter there at the same $69,446K: its D&A read as
    depreciation alone, $77.7M for $147.1M."""
    cf = _da({
        "Depreciation": [("2025-07-01", "2025-09-30", 52_983e3, "2025-11-05"),
                         ("2026-07-01", "2026-09-30", 77_665e3, "2026-11-04")],
        "AmortizationOfIntangibleAssets": [("2025-07-01", "2025-09-30", 69_446e3, "2025-11-05")],
        "OtherAmortizationOfDeferredCharges": [("2025-07-01", "2025-09-30", 69_446e3, "2026-11-04"),
                                               ("2026-07-01", "2026-09-30", 69_451e3, "2026-11-04")]})
    q = {r["period_end"]: r["value"] for r in norm.standardize_company(cf)
         if r["field"] == "depreciation_amortization" and r["period_type"] == "quarterly"}
    assert q["2026-09-30"] == 77_665e3 + 69_451e3


def test_another_tag_is_no_component_without_proof():
    """Deferred-charge amortization is usually its own line (debt costs,
    contract costs): with no span where it equals the intangibles
    amortization, it is not added to D&A."""
    cf = _da({
        "Depreciation": [("2026-07-01", "2026-09-30", 77_665e3, "2026-11-04")],
        "AmortizationOfIntangibleAssets": [("2025-07-01", "2025-09-30", 69_446e3, "2025-11-05")],
        "OtherAmortizationOfDeferredCharges": [("2025-07-01", "2025-09-30", 3_000e3, "2026-11-04"),
                                               ("2026-07-01", "2026-09-30", 2_458e3, "2026-11-04")]})
    q = {r["period_end"]: r["value"] for r in norm.standardize_company(cf)
         if r["field"] == "depreciation_amortization" and r["period_type"] == "quarterly"}
    assert q["2026-09-30"] == 77_665e3

def _tmdx(extra: dict | None = None) -> dict:
    """TransMedics' 30 June 2026 balance sheet, as its Q2 10-Q tags it."""
    def inst(val, end="2026-06-30"):
        return {"end": end, "val": val, "fp": "Q2", "fy": 2026, "form": "10-Q",
                "filed": "2026-07-30", "accn": "a"}
    tags = {"Cash": 472_675e3, "RestrictedCash": 18_438e3, "RestrictedCashNoncurrent": 18_438e3,
            "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents": 491_113e3,
            "ConvertibleDebtNoncurrent": 454_260e3, "OtherLongTermDebtNoncurrent": 39_743e3,
            "LongTermDebtCurrent": 20_000e3, **(extra or {})}
    return {"cik": 1756262, "facts": {"us-gaap": {
        t: {"units": {"USD": [inst(v)]}} for t, v in tags.items()}}}


def _june(cf: dict, field: str) -> float | None:
    return next((r["value"] for r in norm.standardize_company(cf)
                 if r["field"] == field and r["period_end"] == "2026-06-30"
                 and r["period_type"] == "quarterly"), None)


def test_cash_is_the_balance_sheet_line_not_the_total_with_restricted_cash():
    """TransMedics files its balance-sheet `Cash` ($472.7M) and the cash-flow
    statement's total with restricted cash ($491.1M), but no cash-and-
    equivalents line, so the total stood in for cash. Its own restricted cash
    ($18.4M) is the whole difference: the line is `Cash`."""
    assert _june(_tmdx(), "cash_and_equivalents") == 472_675e3


def test_cash_keeps_the_total_where_restricted_cash_does_not_explain_it():
    """A `Cash` line that is only part of cash and equivalents (cash beside
    money-market funds) is not the balance-sheet line."""
    cf = _tmdx({"Cash": 300_000e3})
    assert _june(cf, "cash_and_equivalents") == 491_113e3


def test_other_long_term_debt_adds_to_a_named_instrument_beside_it():
    """TransMedics' balance sheet: convertible senior notes $454.3M and a term
    loan as "long-term debt, net" $39.7M (OtherLongTermDebtNoncurrent), with no
    total. By value the notes alone were its long-term debt."""
    assert _june(_tmdx(), "debt_noncurrent") == 454_260e3 + 39_743e3


def test_other_long_term_debt_never_adds_to_a_total():
    cf = _tmdx({"LongTermDebtNoncurrent": 494_003e3})
    assert _june(cf, "debt_noncurrent") == 494_003e3


def test_no_fourth_quarter_eps_where_the_share_count_moved_within_the_year():
    """Lumentum fiscal 2026: -$92.96 for the year, $0.06 + $1.10 + $1.99 in the
    10-Qs, so the year less three quarters gave -$96.11. Its release printed
    -$84.65: converts equitized in the fourth quarter took the count from 71.5M
    to 84.6M, and EPS struck over different counts does not add up to the
    year's. With the count moved that far, no figure is better than that one."""
    def pt(start, end, val, fp, filed):
        return {"start": start, "end": end, "val": val, "fp": fp, "fy": 2026, "filed": filed}
    # (start, end, fp, filed, basic EPS, net income, basic shares)
    quarters = [("2025-06-29", "2025-09-27", "Q1", "2025-11-05", 0.06, 4.2e6, 70.3e6),
                ("2025-09-28", "2025-12-27", "Q2", "2026-02-04", 1.10, 78.2e6, 71.1e6),
                ("2025-12-28", "2026-03-28", "Q3", "2026-05-06", 1.99, 144.2e6, 71.5e6)]
    fy = ("2025-06-29", "2026-06-27", "FY", "2026-08-17")

    def series(i, year):
        return [pt(q[0], q[1], q[i], q[2], q[3]) for q in quarters] + [pt(*fy[:2], year, *fy[2:])]

    cf = {"cik": 1633978, "facts": {"us-gaap": {
        "EarningsPerShareBasic": {"units": {"USD/shares": series(4, -92.96)}},
        "NetIncomeLoss": {"units": {"USD": series(5, -6_935.1e6)}},
        "WeightedAverageNumberOfSharesOutstandingBasic": {"units": {"shares": series(6, 74.6e6)}}}}}
    got = {(r["field"], r["period_end"], r["period_type"]) for r in norm.standardize_company(cf)}
    assert ("eps_basic", "2026-06-27", "quarterly") not in got


def _lite_receivables(contract_assets: dict[str, float]) -> dict:
    """Lumentum's balance sheets and its cash flow's change in receivables."""
    ends = ["2024-06-29", "2024-09-28", "2024-12-28", "2025-03-29", "2025-06-28", "2025-09-27"]
    ytd = {("2024-06-30", "2024-09-28"): 3.8e6, ("2024-06-30", "2024-12-28"): 32.2e6,
           ("2024-06-30", "2025-03-29"): 64.4e6, ("2024-06-30", "2025-06-28"): 58.7e6,
           ("2025-06-29", "2025-09-27"): 56.9e6}

    def inst(end, val):
        return {"end": end, "val": val, "fp": "Q1", "fy": 2026, "form": "10-Q",
                "filed": "2025-11-05", "accn": end}
    return {"cik": 1633978, "facts": {"us-gaap": {
        "ContractWithCustomerAssetNet": {"units": {"USD": [
            inst(e, contract_assets[e]) for e in ends]}},
        "Assets": {"units": {"USD": [inst(e, 5e9) for e in ends]}},
        "IncreaseDecreaseInAccountsReceivable": {"units": {"USD": [
            {"start": a, "end": b, "val": v, "fp": "Q1", "fy": 2026, "form": "10-Q",
             "filed": "2025-11-05", "accn": b} for (a, b), v in ytd.items()]}}}}}


_LITE_CA = {"2024-06-29": 194.7e6, "2024-09-28": 198.5e6, "2024-12-28": 226.9e6,
            "2025-03-29": 255.7e6, "2025-06-28": 250.0e6, "2025-09-27": 307.0e6}


def test_receivables_tagged_as_contract_assets_are_proven_by_the_cash_flow():
    """Lumentum tags its trade receivables ContractWithCustomerAssetNet
    ($625.7M at September 2026) and had no receivables at all, so DSO was
    served from 2018. The line's quarterly change is its cash flow's change in
    receivables ($3.8M, $28.4M, ... $56.9M) in 4 of 5 quarters: it is them."""
    got = {r["period_end"]: r["value"] for r in norm.standardize_company(_lite_receivables(_LITE_CA))
           if r["field"] == "receivables"}
    assert got["2025-09-27"] == 307.0e6 and got["2024-06-29"] == 194.7e6


def test_contract_assets_are_not_receivables_without_that_proof():
    unrelated = {e: v * (1 + 0.3 * i) for i, (e, v) in enumerate(_LITE_CA.items())}
    got = [r for r in norm.standardize_company(_lite_receivables(unrelated))
           if r["field"] == "receivables"]
    assert got == []


def test_cost_of_revenue_is_revenue_less_gross_profit_where_untagged():
    """Lumentum tags cost of sales in two parts, ex-amortization ($599.5M) and
    amortization ($19.1M), and no total: it had no cost of revenue, so days of
    inventory and payables dated from 2020. Revenue $1,262.6M less gross
    profit $644.0M is the $618.6M of its income statement."""
    def pt(val):
        return {"start": "2026-06-28", "end": "2026-09-26", "val": val, "fp": "Q1", "fy": 2027,
                "form": "10-Q", "filed": "2026-11-03", "accn": "a"}
    cf = {"cik": 1633978, "facts": {"us-gaap": {
        "RevenueFromContractWithCustomerExcludingAssessedTax": {"units": {"USD": [pt(1_262.6e6)]}},
        "GrossProfit": {"units": {"USD": [pt(644.0e6)]}}}}}
    got = {r["field"]: r for r in norm.standardize_company(cf) if r["period_type"] == "quarterly"}
    assert round(got["cost_of_revenue"]["value"] / 1e6, 1) == 618.6
    assert got["cost_of_revenue"]["first_filed"] == "2026-11-03"

    cf["facts"]["us-gaap"]["CostOfRevenue"] = {"units": {"USD": [pt(600e6)]}}
    got = {r["field"]: r for r in norm.standardize_company(cf) if r["period_type"] == "quarterly"}
    assert got["cost_of_revenue"]["value"] == 600e6, "a tagged cost stands"


def test_a_filing_after_a_split_still_on_the_old_basis_is_put_on_the_new_one():
    """CrowdStrike split 4-for-1 on 3 June 2026 and filed its first-quarter
    10-Q the next day with every count still pre-split: 257.9M diluted shares,
    its comparative quarter the 248.4M first filed a year before. Everything
    downstream reads a count filed after a split as on the new basis, so its
    July market cap came out at $47bn for ~$190bn."""
    def pt(start, end, val, filed, form="10-Q"):
        return {"start": start, "end": end, "val": val, "fp": "Q1", "fy": 2027,
                "form": form, "filed": filed, "accn": filed}
    diluted = [pt("2025-02-01", "2025-04-30", 248_432_000, "2025-06-04"),
               pt("2025-05-01", "2025-07-31", 249_909_000, "2025-08-28"),
               pt("2025-08-01", "2025-10-31", 251_326_000, "2025-12-03"),
               pt("2025-02-01", "2025-04-30", 248_432_000, "2026-06-04"),
               pt("2026-02-01", "2026-04-30", 257_881_000, "2026-06-04"),
               pt("2025-05-01", "2025-07-31", 999_634_000, "2026-08-27"),
               pt("2026-05-01", "2026-07-31", 1_044_469_000, "2026-08-27")]
    eps = [pt("2026-02-01", "2026-04-30", 0.11, "2026-06-04"),
           pt("2026-05-01", "2026-07-31", 0.01, "2026-08-27")]
    cf = {"cik": 1535527, "facts": {
        "us-gaap": {
            "WeightedAverageNumberOfDilutedSharesOutstanding": {"units": {"shares": diluted}},
            "EarningsPerShareDiluted": {"units": {"USD/shares": eps}},
            "StockholdersEquityNoteStockSplitConversionRatio1": {"units": {"pure": [
                {"end": "2026-06-03", "val": 4, "form": "10-Q", "filed": "2026-08-27",
                 "fy": 2027, "fp": "Q2", "accn": "x"}]}}},
        "dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
            {"end": "2026-05-28", "val": 254_564_820, "form": "10-Q", "filed": "2026-06-04",
             "fy": 2027, "fp": "Q1", "accn": "y"}]}}}}}
    got = {(r["field"], r["period_end"]): r["value"] for r in norm.standardize_company(cf)
           if r["period_type"] == "quarterly"}
    assert got[("shares_diluted", "2026-04-30")] == 4 * 257_881_000
    assert got[("eps_diluted", "2026-04-30")] == 0.11 / 4
    assert got[("shares_diluted", "2025-10-31")] == 251_326_000, "filed before the split"
    assert got[("shares_diluted", "2026-07-31")] == 1_044_469_000


def test_one_quarter_dated_two_ways_is_one_quarter():
    """Aehr's first quarter of fiscal 2024 ended 31 August 2023 in its 10-Q and
    30 August in the next year's comparative, once it moved to a 52/53-week
    calendar: two quarters of $20.6M a day apart, and every trailing-year sum
    over them counted the quarter twice. Within a field, ends under a week
    apart are one period, dated as the latest filing dates it."""
    def pt(start, end, val, filed):
        return {"start": start, "end": end, "val": val, "fp": "Q1", "fy": 2024,
                "form": "10-Q", "filed": filed, "accn": filed}
    cf = {"cik": 1040470, "facts": {"us-gaap": {
        "RevenueFromContractWithCustomerExcludingAssessedTax": {"units": {"USD": [
            pt("2023-06-01", "2023-08-31", 20_624e3, "2023-10-12"),
            pt("2023-06-01", "2023-08-30", 20_624e3, "2024-10-11"),
            pt("2023-09-01", "2023-11-30", 21_431e3, "2024-01-12")]}},
        "NetIncomeLoss": {"units": {"USD": [
            pt("2023-06-01", "2023-08-31", 5_100e3, "2023-10-12")]}}}}}
    rows = [r for r in norm.standardize_company(cf) if r["period_type"] == "quarterly"]
    got = sorted((r["field"], r["period_end"]) for r in rows)
    assert got == [("net_income", "2023-08-31"), ("revenue", "2023-08-30"), ("revenue", "2023-11-30")]
    rev = next(r for r in rows if r["field"] == "revenue" and r["period_end"] == "2023-08-30")
    assert rev["first_filed"] == "2023-10-12"


def _aehr_receivables(extra: dict | None = None) -> dict:
    def inst(end, val, filed):
        k = end == "2026-05-29"
        return {"end": end, "val": val, "fp": "FY" if k else "Q1", "fy": 2026,
                "form": "10-K" if k else "10-Q", "filed": filed, "accn": filed}
    tags = {"AccountsReceivableNetCurrent": {"units": {"USD": [
                inst("2022-08-31", 5_116_000, "2022-10-14")]}},
            "AccountsReceivableNet": {"units": {"USD": [
                inst("2025-08-29", 13_055_000, "2025-10-08"),
                inst("2026-05-29", 17_473_000, "2026-07-27")]}},
            "Assets": {"units": {"USD": [inst(e, 1e8, "2026-07-27")
                                         for e in ("2022-08-31", "2025-08-29", "2026-05-29")]}}}
    tags.update(extra or {})
    return {"cik": 1040470, "facts": {"us-gaap": tags}}


def test_receivables_filed_without_the_current_qualifier_are_read():
    """Aehr Test Systems tagged its receivables AccountsReceivableNetCurrent
    until August 2022 and AccountsReceivableNet since ($17.5M at May 2026), so
    its DSO was served from 2022."""
    got = {r["period_end"]: r["value"] for r in norm.standardize_company(_aehr_receivables())
           if r["field"] == "receivables"}
    assert got == {"2022-08-31": 5_116_000, "2025-08-29": 13_055_000, "2026-05-29": 17_473_000}


def test_the_current_receivables_line_outranks_the_unqualified_one():
    current = {"AccountsReceivableNetCurrent": {"units": {"USD": [
        {"end": "2026-05-29", "val": 15_000_000, "fp": "FY", "fy": 2026, "form": "10-K",
         "filed": "2026-07-27", "accn": "k"}]}}}
    got = {r["period_end"]: r["value"] for r in norm.standardize_company(_aehr_receivables(current))
           if r["field"] == "receivables"}
    assert got["2026-05-29"] == 15_000_000


def test_an_unqualified_receivable_never_replaces_a_dated_current_one():
    """A later filing's AccountsReceivableNet for a date the current line
    already has is another figure (a footnote part, $1.0M), not the balance
    ($55.3M): the fallback fills only dates with no current receivable."""
    def inst(tag_val, fp, filed):
        return {"end": "2022-03-31", "val": tag_val, "fp": fp, "fy": 2022, "form": "10-Q",
                "filed": filed, "accn": filed}
    cf = {"cik": 1083446, "facts": {"us-gaap": {
        "AccountsReceivableNetCurrent": {"units": {"USD": [inst(55_280_000, "Q1", "2022-05-10")]}},
        "AccountsReceivableNet": {"units": {"USD": [inst(1_007_000, "Q2", "2022-08-09")]}},
        "Assets": {"units": {"USD": [inst(1e9, "Q1", "2022-05-10")]}}}}}
    got = [r["value"] for r in norm.standardize_company(cf) if r["field"] == "receivables"]
    assert got and set(got) == {55_280_000}


def test_an_unqualified_receivable_dated_a_day_off_does_not_move_the_period():
    """Rockwell Medical's later 10-Ks file AccountsReceivableNet at 2022-01-01
    beside AccountsReceivableNetCurrent at 2021-12-31: the same year-end, and
    the fallback must not pull the balance (or its shares) onto the new date."""
    def inst(tag_val, end, filed, fp="FY", form="10-K"):
        return {"end": end, "val": tag_val, "fp": fp, "fy": 2021, "form": form,
                "filed": filed, "accn": filed}
    cf = {"cik": 1041024, "facts": {
        "us-gaap": {
            "AccountsReceivableNetCurrent": {"units": {"USD": [
                inst(5_913_000, "2021-12-31", "2022-04-08")]}},
            "AccountsReceivableNet": {"units": {"USD": [
                inst(5_913_000, "2022-01-01", "2024-03-21")]}},
            "Assets": {"units": {"USD": [inst(1e8, "2021-12-31", "2022-04-08")]}}},
        "dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
            inst(93_986_470, "2021-12-31", "2022-04-08")]}}}}}
    got = {(r["field"], r["period_end"]) for r in norm.standardize_company(cf)
           if r["field"] in ("receivables", "total_assets")}
    assert got == {("receivables", "2021-12-31"), ("total_assets", "2021-12-31")}


def test_redeemable_noncontrolling_interest_is_mapped():
    """Applied Digital's 10-Q for 31 August 2026 (0001144879-26-000059) carries
    $2,010.9M of subsidiary preferred as redeemable noncontrolling interest,
    in temporary equity; enterprise value needs it."""
    cf = {"cik": 1144879, "facts": {"us-gaap": {
        "RedeemableNoncontrollingInterestEquityCarryingAmount": {"units": {"USD": [
            _sec_point(None, "2026-08-31", 2_010_900_000, "10-Q", "2026-10-07", "Q1")]}},
    }}}
    rows = [r for r in norm.standardize_company(cf)
            if r["field"] == "redeemable_noncontrolling_interest"]
    assert [r["value"] for r in rows] == [2_010_900_000]


def _iren(fy: int) -> dict:
    """IREN's fiscal 2025 or 2026 as its 10-Qs and 10-K filed them: three
    quarters and the year of EPS, net income and weighted counts."""
    def pt(start, end, val, fp, filed):
        return {"start": start, "end": end, "val": val, "fp": fp, "fy": fy, "filed": filed}
    y0 = fy - 1
    spans = [(f"{y0}-07-01", f"{y0}-09-30", "Q1", f"{y0}-11-06"),
             (f"{y0}-10-01", f"{y0}-12-31", "Q2", f"{fy}-02-05"),
             (f"{fy}-01-01", f"{fy}-03-31", "Q3", f"{fy}-05-08"),
             (f"{y0}-07-01", f"{fy}-06-30", "FY", f"{fy}-08-27")]
    if fy == 2026:
        series = {"EarningsPerShareBasic": (1.42, -0.52, -0.74, -2.22),
                  "EarningsPerShareDiluted": (1.08, -0.52, -0.74, -2.22),
                  "NetIncomeLoss": (384_611e3, -155_407e3, -247_827e3, -702_621e3),
                  "WeightedAverageNumberOfSharesOutstandingBasic":
                      (270_696_733, 298_027_356, 333_734_176, 316_123_145),
                  "WeightedAverageNumberOfDilutedSharesOutstanding":
                      (361_680_593, 298_027_356, 333_734_176, 316_123_145)}
    else:
        series = {"EarningsPerShareBasic": (-0.27, -0.10, -0.07, 0.41),
                  "EarningsPerShareDiluted": (-0.27, -0.10, -0.07, 0.39),
                  "NetIncomeLoss": (-51_703e3, -21_888e3, -16_144e3, 86_941e3),
                  "WeightedAverageNumberOfSharesOutstandingBasic":
                      (189_262_447, 210_470_186, 218_659_835, 214_586_767),
                  "WeightedAverageNumberOfDilutedSharesOutstanding":
                      (189_262_447, 210_470_186, 218_659_835, 223_245_651)}
    # The next year's first quarter, whose count the fourth's must lead to.
    nxt = {2026: (398_557_846, 398_557_846), 2025: (270_696_733, 361_680_593)}[fy]
    unit = {"NetIncomeLoss": "USD"}
    cf = {"cik": 1878848, "facts": {"us-gaap": {
        tag: {"units": {unit.get(tag, "shares" if tag.startswith("Weighted") else "USD/shares"):
                        [pt(*s[:2], v, *s[2:]) for s, v in zip(spans, vals, strict=True)]}}
        for tag, vals in series.items()}}}
    for tag, v in zip(("WeightedAverageNumberOfSharesOutstandingBasic",
                       "WeightedAverageNumberOfDilutedSharesOutstanding"), nxt, strict=True):
        cf["facts"]["us-gaap"][tag]["units"]["shares"].append(
            {"start": f"{fy}-07-01", "end": f"{fy}-09-30", "val": v, "fp": "Q1", "fy": fy + 1,
             "filed": f"{fy}-11-06"})
    return cf


def _q4(cf: dict, end: str) -> dict:
    return {r["field"]: r["value"] for r in norm.standardize_company(cf)
            if r["period_end"] == end and r["period_type"] == "quarterly"}


def test_a_fourth_quarter_eps_is_struck_over_its_own_count_when_the_count_grew():
    """IREN fiscal 2026: the year's -$2.22 less 1.42 - 0.52 - 0.74 put the June
    quarter at -$2.38 basic and -$2.04 diluted, but EPS struck over a count
    that grew from 271M to 362M does not add up to the year's. The quarter's
    -$684.0M over its own weighted count (4 x 316.1M less the three quarters'
    = 362.0M) is -$1.89, and a loss quarter's diluted EPS is its basic one."""
    q4 = _q4(_iren(2026), "2026-06-30")
    assert q4["net_income"] == pytest.approx(-684.0e6, rel=1e-5)
    assert q4["eps_basic"] == -1.89
    assert q4["eps_diluted"] == -1.89
    assert q4["shares_basic"] == pytest.approx(362_034_315, abs=1)
    assert q4["shares_diluted"] == pytest.approx(362_034_315, abs=1)


def test_a_profitable_fourth_quarter_after_loss_quarters_is_diluted_below_basic():
    """IREN fiscal 2025: three loss quarters and a profitable year. The year
    less three quarters gave $0.83 diluted, above the quarter's basic $0.74
    ($176.7M over 240.0M shares). Over its own diluted count (4 x 223.2M less
    the three loss quarters' basic counts = 274.6M) it is $0.64."""
    q4 = _q4(_iren(2025), "2025-06-30")
    assert q4["eps_basic"] == 0.74
    assert q4["eps_diluted"] == 0.64
    assert q4["eps_diluted"] <= q4["eps_basic"]


def test_a_period_ending_after_its_filing_is_a_schedule_not_a_result():
    """CleanSpark's fiscal 2023 10-K tagged its future amortization of
    intangibles as AmortizationOfIntangibleAssets for the years to September
    2028. Summed into D&A it made a -$1.8M "quarter" ending September 2026,
    three years before it, and a trailing D&A of $331M for $442M filed."""
    def pt(start, end, val, filed, fp="FY"):
        return {"start": start, "end": end, "val": val, "fp": fp, "fy": 2023, "filed": filed}
    cf = {"cik": 827876, "facts": {"us-gaap": {
        "AmortizationOfIntangibleAssets": {"units": {"USD": [
            pt("2022-10-01", "2023-09-30", 2_017e3, "2023-12-01"),
            pt("2025-10-01", "2026-09-30", 415e3, "2023-12-01"),
            pt("2026-10-01", "2027-09-30", 78e3, "2023-12-01")]}},
        "DepreciationAndAmortization": {"units": {"USD": [
            pt("2025-10-01", "2026-06-30", 333_229e3, "2026-08-06", "Q3")]}}}}}
    got = {(r["period_end"], r["period_type"]) for r in norm.standardize_company(cf)
           if r["field"] == "depreciation_amortization"}
    assert ("2023-09-30", "annual") in got
    assert not any(pe > "2026-08-06" for pe, _ in got)


def test_a_ten_q_never_restates_the_quarter_before_its_own_share_count():
    """CleanSpark's June 2026 10-Q dated its quarter's weighted counts
    (268,426,611) January-March. As the newer filing they replaced the
    267,827,913 the March 10-Q filed for that quarter."""
    def pt(start, end, val, fp, filed, accn):
        return {"start": start, "end": end, "val": val, "fp": fp, "fy": 2026, "form": "10-Q",
                "filed": filed, "accn": accn}
    may, aug = "0001193125-26-200000", "0001193125-26-338382"
    cf = {"cik": 827876, "facts": {"us-gaap": {
        "WeightedAverageNumberOfSharesOutstandingBasic": {"units": {"shares": [
            pt("2026-01-01", "2026-03-31", 267_827_913, "Q2", "2026-05-11", may),
            pt("2026-01-01", "2026-03-31", 268_426_611, "Q3", "2026-08-06", aug)]}},
        "NetIncomeLoss": {"units": {"USD": [
            pt("2026-01-01", "2026-03-31", -378_343e3, "Q2", "2026-05-11", may),
            pt("2026-04-01", "2026-06-30", -239_842e3, "Q3", "2026-08-06", aug)]}}}}}
    got = {(r["field"], r["period_end"]): r["value"] for r in norm.standardize_company(cf)
           if r["period_type"] == "quarterly"}
    assert got[("shares_basic", "2026-03-31")] == 267_827_913
    # The count is June's, the quarter its 10-Q reports, which had none.
    assert got[("shares_basic", "2026-06-30")] == 268_426_611


def test_a_flow_tagged_at_an_instant_is_no_period():
    """IREN's fiscal 2025 10-K tagged $411.4M of equipment purchases at the
    instant 2 January 2025, which became an "annual" capex row of its own."""
    cf = {"cik": 1878848, "facts": {"us-gaap": {
        "PaymentsToAcquirePropertyPlantAndEquipment": {"units": {"USD": [
            {"start": "2024-07-01", "end": "2025-06-30", "val": 1_000e6, "fp": "FY", "fy": 2025,
             "form": "10-K", "filed": "2025-08-28"},
            {"end": "2025-01-02", "val": 411.35e6, "fp": "FY", "fy": 2025, "form": "10-K",
             "filed": "2025-08-28"}]}}}}}
    got = {r["period_end"] for r in norm.standardize_company(cf) if r["field"] == "capex"}
    assert got == {"2025-06-30"}


def test_no_fourth_quarter_over_a_count_the_year_restated_and_the_quarters_did_not():
    """Hawthorn Bancshares pays stock dividends and restates its counts each
    year: its 2020 year as last filed (7.00M shares, $2.04) sits beside
    quarters one restatement older (6.51M-6.74M). Four times the one less the
    others is 8.03M, beyond both the third quarter's 6.74M and the next first
    quarter's 6.62M, so the quarter is not struck over it."""
    def pt(start, end, val, fp, filed):
        return {"start": start, "end": end, "val": val, "fp": fp, "fy": 2020, "filed": filed}
    spans = [("2020-01-01", "2020-03-31", "Q1", "2021-05-10"),
             ("2020-04-01", "2020-06-30", "Q2", "2021-08-06"),
             ("2020-07-01", "2020-09-30", "Q3", "2021-11-04"),
             ("2020-01-01", "2020-12-31", "FY", "2023-03-29")]
    series = {"EarningsPerShareBasic": (0.13, 0.49, 0.74, 2.04),
              "NetIncomeLoss": (868e3, 3_282e3, 4_960e3, 14_293e3),
              "WeightedAverageNumberOfSharesOutstandingBasic":
                  (6_510_189, 6_740_147, 6_737_928, 7_004_629)}
    cf = {"cik": 893847, "facts": {"us-gaap": {
        tag: {"units": {"USD" if tag == "NetIncomeLoss" else
                        ("shares" if tag.startswith("Weighted") else "USD/shares"):
                        [pt(*s[:2], v, *s[2:]) for s, v in zip(spans, vals, strict=True)]}}
        for tag, vals in series.items()}}}
    cf["facts"]["us-gaap"]["WeightedAverageNumberOfSharesOutstandingBasic"]["units"]["shares"].append(
        pt("2021-01-01", "2021-03-31", 6_617_368, "Q1", "2022-05-10"))
    q4 = {r["field"]: r for r in norm.standardize_company(cf)
          if r["period_end"] == "2020-12-31" and r["period_type"] == "quarterly"}
    assert "shares_basic" not in q4
    assert not (q4.get("eps_basic") or {}).get("tag", "").startswith("net_income/")


def test_a_ten_q_that_files_its_own_quarter_may_restate_the_one_before():
    """inTest's September 2026 10-Q files its quarter's EPS ($0.15) and a
    January-March figure ($0.01) beside it that differs from its March 10-Q's
    $0.06. With its own quarter there, the earlier one is a restatement, and
    the newer filing's figure stands, as everywhere else."""
    def pt(start, end, val, filed, accn):
        return {"start": start, "end": end, "val": val, "fp": "Q3", "fy": 2026, "form": "10-Q",
                "filed": filed, "accn": accn}
    may, nov = "0001036262-26-000032", "0001036262-26-000067"
    cf = {"cik": 1036262, "facts": {"us-gaap": {
        "EarningsPerShareDiluted": {"units": {"USD/shares": [
            pt("2026-01-01", "2026-03-31", 0.06, "2026-05-11", may),
            pt("2026-01-01", "2026-03-31", 0.01, "2026-11-06", nov),
            pt("2026-07-01", "2026-09-30", 0.15, "2026-11-06", nov)]}}}}}
    got = {r["period_end"]: r["value"] for r in norm.standardize_company(cf)
           if r["field"] == "eps_diluted" and r["period_type"] == "quarterly"}
    assert got["2026-03-31"] == 0.01


def _wulf_debt_cf(with_q3: bool = True) -> dict:
    """TeraWulf's debt lines as filed (companyfacts, plus the per-type sums the
    ingest reads from the September 2026 10-Q's instance)."""
    k10 = ("0001083301-26-000031", "2026-02-27", "10-K", "FY", 2025)
    q1 = ("0001083301-26-000092", "2026-05-08", "10-Q", "Q1", 2026)
    q3 = ("0001628280-26-071671", "2026-11-06", "10-Q", "Q3", 2026)

    def pt(end, val, f, **extra):
        return {"end": end, "val": val, "accn": f[0], "filed": f[1], "form": f[2],
                "fp": f[3], "fy": f[4], **extra}
    facts = {
        "Assets": [pt("2025-12-31", 6558182000, k10), pt("2026-03-31", 7000000000, q1),
                   pt("2026-09-30", 8150702000, q3)],
        "LongTermDebtCurrent": [pt("2025-12-31", 46316000, k10), pt("2025-12-31", 46316000, q1),
                                pt("2026-03-31", 43564000, q1)],
        "LongTermDebtNoncurrent": [pt("2025-12-31", 3052240000, k10), pt("2025-12-31", 3052240000, q1),
                                   pt("2026-03-31", 3060194000, q1)],
        "LongTermDebt": [pt("2025-12-31", 3098556000, k10), pt("2025-12-31", 3098556000, q1),
                         pt("2026-03-31", 3103758000, q1)],
        "ConvertibleDebtCurrent": [pt("2025-12-31", 489767000, k10), pt("2026-03-31", 490354000, q1)],
        "ConvertibleDebtNoncurrent": [pt("2025-12-31", 1582788000, k10), pt("2026-03-31", 1597266000, q1)],
        "ConvertibleDebt": [pt("2025-12-31", 1582788000, k10), pt("2026-03-31", 1597266000, q1),
                            pt("2025-12-31", 1582788000, q3), pt("2026-09-30", 1627342000, q3)],
    }
    if with_q3:
        facts["LongTermDebtCurrent"] += [pt("2025-12-31", 536083000, q3, by_type=True),
                                         pt("2026-09-30", 572874000, q3, by_type=True)]
        facts["LongTermDebtNoncurrent"] += [pt("2025-12-31", 4635028000, q3, by_type=True),
                                            pt("2026-09-30", 4659436000, q3, by_type=True)]
    return {"cik": 1083301, "facts": {"us-gaap": {
        t: {"units": {"USD": pts}} for t, pts in facts.items()}}}


def _debt_by_date(rows) -> dict:
    out: dict = {}
    for r in rows:
        if r["field"] in ("debt_current", "debt_noncurrent", "debt_total"):
            out.setdefault((r["period_end"], r["period_type"]), {})[r["field"]] = r["value"]
    return out


def test_debt_stated_per_kind_is_the_balance_sheet_debt():
    """TeraWulf's September 2026 10-Q states its debt only per kind of debt:
    senior notes $81.3M + $3,032.1M and convertibles $491.5M + $1,627.3M,
    $5,232.3M in all. Read as the convertibles alone it was $1,627.3M."""
    got = _debt_by_date(norm.standardize_company(_wulf_debt_cf()))
    assert got[("2026-09-30", "quarterly")] == {"debt_current": 572874000,
                                                "debt_noncurrent": 4659436000}


def test_instruments_beside_long_term_debt_are_added_once_the_filer_shows_it():
    """TeraWulf's 10-K and March 10-Q put the senior notes under LongTermDebt*
    and the convertibles on their own lines beside them; LongTermDebt is the
    notes alone ($3,103.8M against $5,191.4M of the two kinds). Its September
    10-Q restates December per kind, which shows the two lines are separate:
    $3,052.2M + $1,582.8M = $4,635.0M. So March adds them too, and the notes'
    LongTermDebt is no total."""
    got = _debt_by_date(norm.standardize_company(_wulf_debt_cf()))
    assert got[("2026-03-31", "quarterly")] == {"debt_current": 43564000 + 490354000,
                                                "debt_noncurrent": 3060194000 + 1597266000}
    for pt in ("annual", "quarterly"):
        assert got[("2025-12-31", pt)] == {"debt_current": 536083000,
                                           "debt_noncurrent": 4635028000}


def test_instruments_beside_long_term_debt_stay_apart_without_the_proof():
    # Without a per-kind statement nothing shows whether the convertibles sit
    # inside LongTermDebtNoncurrent (most filers) or beside it: as before.
    got = _debt_by_date(norm.standardize_company(_wulf_debt_cf(with_q3=False)))
    assert got[("2026-03-31", "quarterly")] == {"debt_current": 43564000,
                                                "debt_noncurrent": 3060194000,
                                                "debt_total": 3103758000}


def _wulf_income_cf(gp_q3: float = 11587000, proofs: bool = True) -> dict:
    """TeraWulf's September 2026 quarter as filed (0001628280-26-071671). Its
    statement of operations is single-step (total costs and expenses, no gross
    profit line); GrossProfit is the segment note's "segment profit", revenue
    less cost of revenue less operating expenses. In its first two 2023
    quarters GrossProfit was exactly revenue less CostOfGoodsAndServicesSold."""
    def pt(start, end, v, fp, fy, filed):
        return {"start": start, "end": end, "val": v, "fp": fp, "fy": fy, "form": "10-Q",
                "filed": filed}
    q3 = ("2026-07-01", "2026-09-30", "Q3", 2026, "2026-11-06")
    q1_23 = ("2023-01-01", "2023-03-31", "Q1", 2023, "2023-05-15")
    q2_23 = ("2023-04-01", "2023-06-30", "Q2", 2023, "2023-08-14")
    series = {"Revenues": [(q3, 76230000)], "CostOfGoodsAndServicesSold": [(q3, 25188000)],
              "GrossProfit": [(q3, gp_q3)], "CostsAndExpenses": [(q3, 164455000)],
              "OperatingIncomeLoss": [(q3, -88225000)]}
    if proofs:
        series["Revenues"] += [(q1_23, 11533000), (q2_23, 15456000)]
        series["CostOfGoodsAndServicesSold"] += [(q1_23, 5002000), (q2_23, 5113000)]
        series["GrossProfit"] += [(q1_23, 6531000), (q2_23, 10343000)]
    return {"cik": 1083301, "facts": {"us-gaap": {
        tag: {"units": {"USD": [pt(s[0], s[1], v, s[2], s[3], s[4]) for s, v in pts]}}
        for tag, pts in series.items()}}}


def _q3_2026(rows, *names):
    return {r["field"]: r["value"] for r in rows if r["field"] in names
            and r["period_end"] == "2026-09-30" and r["period_type"] == "quarterly"}


def test_a_segment_profit_tagged_gross_profit_gives_way_to_revenue_less_cost():
    """Read as gross profit, TeraWulf's segment profit ($11.6M) put its gross
    margin at 15.2% against 67.0% from its own revenue ($76.2M) and cost of
    revenue ($25.2M)."""
    got = _q3_2026(norm.standardize_company(_wulf_income_cf()), "gross_profit", "cost_of_revenue")
    assert got == {"gross_profit": 76230000 - 25188000, "cost_of_revenue": 25188000}


def test_a_gross_profit_that_is_revenue_less_cost_stands():
    got = _q3_2026(norm.standardize_company(_wulf_income_cf(gp_q3=76230000 - 25188000)),
                   "gross_profit")
    assert got == {"gross_profit": 51042000}


def test_gross_profit_stands_where_the_cost_tag_never_made_it():
    """Centene's single-step statement tags $2.7B of cost of services beside
    $180B of medical costs: revenue less that tag is no gross profit. Only a
    cost tag the filer's own GrossProfit has matched is trusted."""
    got = _q3_2026(norm.standardize_company(_wulf_income_cf(proofs=False)), "gross_profit")
    assert got == {"gross_profit": 11587000}


def test_a_multi_step_statements_gross_profit_stands():
    # Without a total of costs that takes revenue to operating income, the
    # gross profit line may be the face's own (cost of revenue less D&A).
    cf = _wulf_income_cf()
    del cf["facts"]["us-gaap"]["CostsAndExpenses"]
    assert _q3_2026(norm.standardize_company(cf), "gross_profit") == {"gross_profit": 11587000}


def _crwv_interest_cf(net: float = -640000000) -> dict:
    """CoreWeave's June 2026 quarter (0001769628-26-000366): the income
    statement's "Interest expense, net" is InterestIncomeExpenseNonoperatingNet;
    InterestExpenseDebt is the debt note's figure, without finance-lease and
    financing-obligation interest."""
    def q(v):
        return {"units": {"USD": [{"start": "2026-04-01", "end": "2026-06-30", "val": v, "fp": "Q2",
                                   "fy": 2026, "form": "10-Q", "filed": "2026-08-12"}]}}
    return {"cik": 1769628, "facts": {"us-gaap": {
        "InterestExpenseDebt": q(558000000), "InterestIncomeExpenseNonoperatingNet": q(net)}}}


def test_the_income_statements_net_interest_outranks_the_debt_notes_figure():
    """CoreWeave's interest expense read $558M from its debt note against the
    $640M on its income statement: TTM interest was 13.6% short."""
    got = _fields(norm.standardize_company(_crwv_interest_cf()), "interest_expense")
    assert got == {"interest_expense": 640000000}


def test_net_interest_never_replaces_a_larger_gross_figure_or_stands_as_income():
    # Net of interest income it is a floor: below the gross figure it is not
    # the expense, as net interest income it is no expense at all, and far
    # above the note's figure it holds more than interest.
    for net in (-500000000, 30000000, -1.6 * 558000000):
        got = _fields(norm.standardize_company(_crwv_interest_cf(net)), "interest_expense")
        assert got == {"interest_expense": 558000000}
    alone = _crwv_interest_cf()
    del alone["facts"]["us-gaap"]["InterestExpenseDebt"]
    # A half-year beside it, so a quarter is also differenced out of the net tag.
    alone["facts"]["us-gaap"]["InterestIncomeExpenseNonoperatingNet"]["units"]["USD"].append(
        {"start": "2026-01-01", "end": "2026-06-30", "val": -1176000000, "fp": "Q2", "fy": 2026,
         "form": "10-Q", "filed": "2026-08-12"})
    assert [r for r in norm.standardize_company(alone) if r["field"] == "interest_expense"] == []


def test_a_face_value_footnote_gives_way_where_issuance_costs_explain_it():
    """CoreWeave's March 2026 10-Q: DebtInstrumentCarryingAmount $25,149M is
    principal; less $290M of discount and issuance costs it is exactly the
    balance sheet's $7,547M + $17,312M. IREN's September 2026 10-Q: $10,041M
    less $144M of deferred financing costs is its $950M + $8,947M. The cost
    tags were not read, so face value stood as total debt (+1.2%, +1.5%)."""
    crwv = _fields(norm.standardize_company(_usgaap_cf({
        "LongTermDebtCurrent": 7547e6, "LongTermDebtNoncurrent": 17312e6, "LongTermDebt": 24859e6,
        "DebtInstrumentCarryingAmount": 25149e6,
        "DebtInstrumentUnamortizedDiscountPremiumAndDebtIssuanceCostsNet": 290e6})),
        "debt_current", "debt_noncurrent", "debt_total")
    assert crwv == {"debt_current": 7547e6, "debt_noncurrent": 17312e6, "debt_total": 24859e6}
    iren = _fields(norm.standardize_company(_usgaap_cf({
        "LongTermDebtCurrent": 950e6, "LongTermDebtNoncurrent": 8947e6, "LongTermDebt": 9897e6,
        "DebtInstrumentCarryingAmount": 10041e6, "DeferredFinanceCostsNet": 144e6}, end="2026-09-30", filed="2026-11-05")),
        "debt_total")
    assert iren == {"debt_total": 9897e6}


def _closing_and_opening(cik, tag, field, year_end, closing, opening, filings):
    """A year-end closing balance and the adoption-day opening balance the
    next day, both filed by the next year's 10-Qs and 10-Ks. `filings` is
    (filed, fy, fp, form); the first is the year's own 10-K, which files the
    closing balance only, beside the year's income statement."""
    y = int(year_end[:4])
    day_after = f"{y + 1}-01-01"
    pts = []
    for i, (filed, fy, fp, form) in enumerate(filings):
        pts.append({"end": year_end, "val": closing, "fy": fy, "fp": fp, "form": form,
                    "filed": filed, "accn": filed})
        if i:
            pts.append({"end": day_after, "val": opening, "fy": fy, "fp": fp, "form": form,
                        "filed": filed, "accn": filed})
    k = filings[0]
    ni = {"start": f"{y}-01-01", "end": year_end, "val": 1e6, "fy": k[1], "fp": "FY",
          "form": "10-K", "filed": k[0], "accn": k[0]}
    return {"cik": cik, "facts": {"us-gaap": {tag: {"units": {"USD": pts}},
                                              "NetIncomeLoss": {"units": {"USD": [ni]}}}}}


@pytest.mark.parametrize("cik,tag,field,year_end,closing,opening,filings", [
    # Thermo Fisher: retained earnings 15,914M at 31 Dec 2017, 16,032M at
    # 1 Jan 2018 after adopting ASC 606.
    (97745, "RetainedEarningsAccumulatedDeficit", "retained_earnings", "2017-12-31",
     15_914e6, 16_032e6, [("2018-02-28", 2017, "FY", "10-K"), ("2018-05-04", 2018, "Q1", "10-Q"),
                          ("2018-11-02", 2018, "Q3", "10-Q"), ("2019-02-27", 2018, "FY", "10-K"),
                          ("2020-02-26", 2019, "FY", "10-K")]),
    # Wayfair: net PP&E 607M at 31 Dec 2018, 379M at 1 Jan 2019 (ASC 842).
    (1616707, "PropertyPlantAndEquipmentNet", "ppe_net", "2018-12-31",
     606_977e3, 379_268e3, [("2019-02-25", 2018, "FY", "10-K"),
                            ("2019-05-02", 2019, "Q1", "10-Q"),
                            ("2019-10-31", 2019, "Q3", "10-Q"),
                            ("2020-02-28", 2019, "FY", "10-K")]),
    # OPKO: goodwill 680.6M at 31 Dec 2020, 718.6M at 1 Jan 2021.
    (944809, "Goodwill", "goodwill", "2020-12-31",
     680_602e3, 718_625e3, [("2021-02-18", 2020, "FY", "10-K"), ("2021-04-28", 2021, "Q1", "10-Q"),
                            ("2021-10-28", 2021, "Q3", "10-Q"), ("2022-03-01", 2021, "FY", "10-K"),
                            ("2023-02-27", 2022, "FY", "10-K")]),
])
def test_a_year_end_balance_is_not_replaced_by_the_next_days_opening_balance(
        cik, tag, field, year_end, closing, opening, filings):
    """A filer adopting ASC 606/842/326 files its year-end closing balance and,
    the next day, the opening balance after adoption: two figures, one a
    period end the filer reports its year to, the other no period's end. The
    one-date-per-period merge took them for one period dated two ways and the
    later date won, so the year end lost its balance and a 1 January balance
    appeared. The period end keeps its own figure; the opening balance is
    dropped."""
    rows = [r for r in norm.standardize_company(_closing_and_opening(
        cik, tag, field, year_end, closing, opening, filings)) if r["field"] == field]
    got = {(r["period_type"], r["period_end"]): r for r in rows}
    assert sorted(got) == [("annual", year_end), ("quarterly", year_end)], sorted(got)
    for r in got.values():
        assert r["value"] == closing
    assert got[("annual", year_end)]["first_filed"] == filings[0][0]


def test_a_year_end_balance_dated_two_ways_at_one_figure_keeps_the_period_end():
    """The same figure on the year end and the day after (a line the adoption
    left alone) is one balance, dated at the period end the filer reports
    to, not at the opening-balance date."""
    rows = [r for r in norm.standardize_company(_closing_and_opening(
        97745, "RetainedEarningsAccumulatedDeficit", "retained_earnings", "2017-12-31",
        15_914e6, 15_914e6, [("2018-02-28", 2017, "FY", "10-K"), ("2018-05-04", 2018, "Q1", "10-Q"),
                             ("2019-02-27", 2018, "FY", "10-K")]))
            if r["field"] == "retained_earnings"]
    assert sorted({r["period_end"] for r in rows}) == ["2017-12-31"]
    assert next(r for r in rows if r["period_type"] == "annual")["first_filed"] == "2018-02-28"


def test_only_a_date_after_the_period_end_gives_way_to_it():
    """The opening-balance date follows the period end. A balance dated a
    day BEFORE a 52/53-week period end (31 December beside a year ending
    1 January) is not an opening balance; there the latest filing's date
    still stands, as before."""
    def inst(end, val, filed, fp="FY"):
        return {"end": end, "val": val, "fy": 2010, "fp": fp, "form": "10-K",
                "filed": filed, "accn": filed}
    cf = {"cik": 18169, "facts": {"us-gaap": {
        "StockholdersEquity": {"units": {"USD": [
            inst("2011-01-01", 792_169e3, "2011-03-01"),
            inst("2010-12-31", 816_784e3, "2012-03-01")]}},
        "NetIncomeLoss": {"units": {"USD": [
            {"start": "2010-01-03", "end": "2011-01-01", "val": 1e6, "fy": 2010, "fp": "FY",
             "form": "10-K", "filed": "2011-03-01", "accn": "2011-03-01"}]}}}}}
    rows = [r for r in norm.standardize_company(cf)
            if r["field"] == "stockholders_equity" and r["period_type"] == "annual"]
    assert [(r["period_end"], r["value"]) for r in rows] == [("2010-12-31", 816_784e3)]


def _sharonai(extra: dict | None = None) -> dict:
    """SharonAI's 30 June 2026 10-Q: its convertibles as the total, the current
    part and the long-term part, and December's comparative total alone."""
    def inst(val, end):
        return {"end": end, "val": val, "fp": "Q2", "fy": 2026, "form": "10-Q",
                "filed": "2026-08-06", "accn": "a"}
    tags = {"ConvertibleNotesPayable": [(129_017_286, "2025-12-31"), (1_006_535_059, "2026-06-30")],
            "ConvertibleNotesPayableCurrent": [(129_017_286, "2025-12-31"), (20_059, "2026-06-30")],
            "ConvertibleLongTermNotesPayable": [(1_006_515_000, "2026-06-30")], **(extra or {})}
    return {"cik": 2068385, "facts": {"us-gaap": {
        t: {"units": {"USD": [inst(v, e) for v, e in pts]}} for t, pts in tags.items()}}}


def _at(cf: dict, field: str, end: str) -> float | None:
    return next((r["value"] for r in norm.standardize_company(cf)
                 if r["field"] == field and r["period_end"] == end), None)


def test_convertible_notes_payable_beside_its_parts_is_their_total():
    """SharonAI's `ConvertibleNotesPayable` is current plus long-term
    ($20K + $1,006.5M). Read as long-term debt it counted December's $129.0M of
    notes, all current, twice."""
    cf = _sharonai()
    assert _at(cf, "debt_noncurrent", "2025-12-31") is None
    assert _at(cf, "debt_current", "2025-12-31") == 129_017_286
    assert _at(cf, "debt_noncurrent", "2026-06-30") == 1_006_515_000


def test_convertible_notes_payable_alone_is_long_term_debt():
    """Without a current part the total proves nothing: most filers using the
    tag mean their long-term line."""
    cf = _sharonai({"ConvertibleNotesPayableCurrent": [], "ConvertibleLongTermNotesPayable": []})
    assert _at(cf, "debt_noncurrent", "2026-06-30") == 1_006_535_059


def test_convertible_notes_payable_beside_an_unrelated_current_part_stays():
    cf = _sharonai({"ConvertibleNotesPayableCurrent": [(5_000_000, "2026-06-30")],
                    "ConvertibleLongTermNotesPayable": []})
    assert _at(cf, "debt_noncurrent", "2026-06-30") == 1_006_535_059


_EBIT_NAMED = ("IncomeLossFromContinuingOperationsBeforeInterestExpenseInterestIncome"
               "IncomeTaxesExtraordinaryItemsNoncontrollingInterestsNet")


def _quarter_facts(tags: dict[str, float]) -> dict:
    def q(val):
        return {"start": "2026-07-01", "end": "2026-09-30", "val": val, "fp": "Q3",
                "fy": 2026, "form": "10-Q", "filed": "2026-11-05", "accn": "a"}
    return {"cik": 1, "facts": {"us-gaap": {t: {"units": {"USD": [q(v)]}} for t, v in tags.items()}}}


def _q3(cf: dict, field: str) -> float | None:
    return next((r["value"] for r in norm.standardize_company(cf)
                 if r["field"] == field and r["period_end"] == "2026-09-30"
                 and r["period_type"] == "quarterly"), None)


def test_pretax_filed_under_the_ebit_name_where_net_income_and_tax_prove_it():
    """HIVE's third quarter of 2026: income before taxes -$78.534M under the
    EBIT-named tag, tax $0.167M, net loss $78.701M. No other pretax tag."""
    cf = _quarter_facts({_EBIT_NAMED: -78_534e3, "IncomeTaxExpenseBenefit": 167e3,
                         "NetIncomeLoss": -78_701e3})
    assert _q3(cf, "pretax_income") == -78_534e3


def test_pretax_filed_under_the_ebit_name_where_its_own_lines_add_up_to_it():
    """RIOT's third quarter: no total tax line, but operating income ($1.224M)
    plus other income ($2.883M) is the $4.107M filed under the EBIT name."""
    cf = _quarter_facts({_EBIT_NAMED: 4_107e3, "OperatingIncomeLoss": 1_224e3,
                         "NonoperatingIncomeExpense": 2_883e3, "NetIncomeLoss": 4_030e3})
    assert _q3(cf, "pretax_income") == 4_107e3


def test_ebit_is_not_pretax_where_interest_comes_after_it():
    """Earnings before interest less interest is pretax: EBIT itself is not."""
    cf = _quarter_facts({_EBIT_NAMED: 100e6, "IncomeTaxExpenseBenefit": 20e6,
                         "NetIncomeLoss": 60e6, "OperatingIncomeLoss": 100e6,
                         "NonoperatingIncomeExpense": -20e6})
    assert _q3(cf, "pretax_income") is None


def test_the_pretax_tag_wins_over_the_ebit_name():
    cf = _quarter_facts({_EBIT_NAMED: 100e6, "IncomeTaxExpenseBenefit": 20e6, "NetIncomeLoss": 60e6,
                         "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItems"
                         "NoncontrollingInterest": 80e6})
    assert _q3(cf, "pretax_income") == 80e6


def test_an_unproven_ebit_quarter_does_not_refuse_net_income_plus_tax():
    """A filer's true EBIT in one quarter must not discard the identity that
    recovers its pretax income in another."""
    def q(start, end, val, filed):
        return {"start": start, "end": end, "val": val, "fp": "Q3", "fy": 2026,
                "form": "10-Q", "filed": filed, "accn": filed}
    cf = {"cik": 1, "facts": {"us-gaap": {
        _EBIT_NAMED: {"units": {"USD": [q("2026-07-01", "2026-09-30", 100e6, "2026-11-05")]}},
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest":
            {"units": {"USD": [q("2026-01-01", "2026-03-31", 50e6, "2026-05-05")]}},
        "NetIncomeLoss": {"units": {"USD": [q("2026-01-01", "2026-03-31", 40e6, "2026-05-05"),
                                            q("2026-04-01", "2026-06-30", 48e6, "2026-08-05"),
                                            q("2026-07-01", "2026-09-30", 60e6, "2026-11-05")]}},
        "IncomeTaxExpenseBenefit": {"units": {"USD": [q("2026-01-01", "2026-03-31", 10e6, "2026-05-05"),
                                                      q("2026-04-01", "2026-06-30", 12e6, "2026-08-05"),
                                                      q("2026-07-01", "2026-09-30", 20e6, "2026-11-05")]}}}}}
    rows = {(r["field"], r["period_end"]): r["value"] for r in norm.standardize_company(cf)
            if r["period_type"] == "quarterly"}
    assert rows[("pretax_income", "2026-06-30")] == 60e6
    assert rows[("pretax_income", "2026-09-30")] == 80e6


def _cleanspark_december(extra: dict | None = None) -> dict:
    """CleanSpark's December 2025 10-Q: net loss under the pretax tag, the
    pretax loss under the EBIT name, a tax benefit tagged as expense."""
    return _quarter_facts({
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest": -378_711e3,
        _EBIT_NAMED: -410_126e3, "NetIncomeLoss": -378_711e3, "IncomeTaxExpenseBenefit": 31_415e3,
        **(extra or {})})


def test_pretax_that_is_net_income_is_the_ebit_named_line_where_the_tax_is_between_them():
    assert _q3(_cleanspark_december(), "pretax_income") == -410_126e3


def test_a_tax_takes_the_sign_its_own_statement_gives_it():
    assert _q3(_cleanspark_december(), "income_tax_expense") == -31_415e3


def test_pretax_equal_to_net_income_with_nothing_to_prove_which_is_wrong_stands():
    cf = _quarter_facts({
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest": 364_464e3,
        "NetIncomeLoss": 364_464e3, "IncomeTaxExpenseBenefit": 39_111e3})
    assert _q3(cf, "pretax_income") == 364_464e3
    assert _q3(cf, "income_tax_expense") == 39_111e3


def test_a_small_tax_keeps_its_sign_where_pretax_rounding_could_take_either():
    """$14.352M pretax, $14.283M net, $10K of tax: neither sign of the tax is
    the difference, and the 0.5% pretax rounding admits one of them."""
    cf = _quarter_facts({
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest": -14_352e3,
        "NetIncomeLoss": -14_283e3, "IncomeTaxExpenseBenefit": 10e3})
    assert _q3(cf, "income_tax_expense") == 10e3


def test_pretax_equal_to_net_income_without_tax_stands():
    cf = _quarter_facts({
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest": -5e6,
        "NetIncomeLoss": -5e6, "IncomeTaxExpenseBenefit": 0})
    assert _q3(cf, "pretax_income") == -5e6


def _eps_cf(eps_points, ni=-14_632_000.0, shares=227_957_000.0, cover=229_000_000.0,
            start="2024-07-01", end="2024-09-30", cover_end="2024-10-25",
            history=(-56_000_000.0, -61_000_000.0)):
    """One quarter of a filer: net income, a diluted count, a cover count and
    each (EPS, filed) pair given, every one a separate filing of the quarter.
    `history` is the net income of the two quarters before it, which vouches
    for the scale of the quarter's own."""
    def q(val, filed, s=start, e=end):
        return {"start": s, "end": e, "val": val, "fy": 2024, "fp": "Q3",
                "form": "10-Q", "filed": filed}
    y, m = int(start[:4]), int(start[5:7])
    earlier = []
    for i, v in enumerate(history, 1):
        mm, yy = m - 3 * i, y
        while mm < 1:
            mm, yy = mm + 12, yy - 1
        s0 = f"{yy}-{mm:02d}-01"
        e0 = (date(yy + (mm + 2) // 12, (mm + 2) % 12 + 1, 1) - timedelta(days=1)).isoformat()
        earlier.append(q(v, eps_points[0][1], s0, e0))
    us = {
        "NetIncomeLoss": {"units": {"USD": [q(ni, eps_points[0][1])] + earlier}},
        "WeightedAverageNumberOfDilutedSharesOutstanding": {
            "units": {"shares": [q(shares, eps_points[0][1])]}},
        "EarningsPerShareDiluted": {"units": {"USD/shares": [q(v, f) for v, f in eps_points]}},
    }
    dei = {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
        {"end": cover_end, "val": cover, "fy": 2024, "fp": "Q3", "form": "10-Q",
         "filed": eps_points[0][1]},
    ]}}} if cover else {}
    return {"cik": 1664703, "facts": {"us-gaap": us, "dei": dei}}


def _eps(cf):
    rows = [r for r in norm.standardize_company(cf)
            if r["field"] == "eps_diluted" and r["period_type"] == "quarterly"]
    return rows[0] if rows else None


def test_a_comparative_eps_off_by_a_thousand_keeps_the_original_filing():
    """Bloom Energy's Q3 2025 10-Q re-tagged its Q3 2024 comparative EPS as -60
    (the original 10-Q: -0.06) beside a -$14.6M loss on 228M shares. The later
    filing usually wins; one that contradicts the quarter's own income by a
    thousand times does not, and the forecast built on it expected $20 a share."""
    r = _eps(_eps_cf([(-0.06, "2024-11-07"), (-60.0, "2025-10-28")]))
    assert r["value"] == -0.06
    assert "earlier filing" in r["tag"]
    # Keyed like the stored -60 row, so loading it replaces that row.
    assert r["filed"] == "2025-10-28"
    assert r["first_filed"] == "2024-11-07"


def test_an_eps_off_by_a_thousand_with_no_other_filing_is_rescaled():
    """LYCA's only Q3 2026 filing: -3,740 against -$215.8M over 57.7M shares."""
    r = _eps(_eps_cf([(-3740.0, "2026-11-10")], ni=-215_800_000.0, shares=57_703_731.0,
                     cover=57_703_731.0, start="2026-07-01", end="2026-09-30",
                     cover_end="2026-11-05"))
    assert r["value"] == pytest.approx(-3.74)
    assert "rescaled /1000" in r["tag"]


def test_an_eps_its_income_contradicts_beyond_any_rescale_is_dropped():
    """A positive $4,106 a share beside a loss: no power of a thousand repairs
    a sign, and no number is better than that one."""
    assert _eps(_eps_cf([(4106.0, "2025-03-01")])) is None


def test_an_eps_beside_a_count_filed_in_thousands_is_left_for_the_count_fix():
    """Nutanix's count is the one off (292,183 against a 270.6M cover). The EPS
    is right; the count rescale (which trusts the EPS) repairs the shares."""
    r = _eps(_eps_cf([(0.20, "2026-08-01")], ni=58_436_600.0, shares=292_183.0,
                     cover=270_570_179.0, start="2026-04-01", end="2026-06-30",
                     cover_end="2026-08-03"))
    assert r["value"] == 0.20


def test_a_consistent_restatement_still_wins():
    """A later filing that restates the EPS within reason is the company's
    current statement of the quarter, as everywhere else."""
    assert _eps(_eps_cf([(-0.06, "2024-11-07"), (-0.07, "2025-10-28")]))["value"] == -0.07


def _sbc_cf(**tags):
    def q(val):
        return {"start": "2026-07-01", "end": "2026-09-30", "val": val, "fy": 2026, "fp": "Q3",
                "form": "10-Q", "filed": "2026-10-22"}
    us = {t: {"units": {"USD": [q(v)]}} for t, v in tags.items()}
    return {"cik": 1664703, "facts": {"us-gaap": us}}


def _sbc(cf):
    rows = [r for r in norm.standardize_company(cf)
            if r["field"] == "sbc" and r["period_type"] == "quarterly"]
    return rows[0] if rows else None


def test_stock_pay_tagged_only_in_the_equity_statement_is_read():
    """Bloom Energy tags its stock-based pay only as the APIC adjustment
    ($56.3M in Q3 2026); with neither cash-flow tag read, the DCF subtracted
    nothing and its base cash flow ran 83% high. 68 filers tag it this way."""
    stock_options = ("AdjustmentsToAdditionalPaidInCapitalShareBased"
                     "CompensationStockOptionsRequisiteServicePeriodRecognition")
    requisite = ("AdjustmentsToAdditionalPaidInCapitalSharebased"
                 "CompensationRequisiteServicePeriodRecognitionValue")
    r = _sbc(_sbc_cf(**{stock_options: 56_300_000}))
    assert r["value"] == 56_300_000
    r = _sbc(_sbc_cf(**{requisite: 12_000_000}))
    assert r["value"] == 12_000_000


def test_the_cash_flow_line_still_beats_the_equity_statement():
    requisite = ("AdjustmentsToAdditionalPaidInCapitalSharebased"
                 "CompensationRequisiteServicePeriodRecognitionValue")
    r = _sbc(_sbc_cf(**{"ShareBasedCompensation": 50_000_000, requisite: 52_000_000}))
    assert r["value"] == 50_000_000


def test_an_eps_beside_an_immaterial_income_is_left_as_filed():
    """CIK 1755672 tags its EPS, 0.78, as net income too: income over shares
    reads 0.000. It is the income that is broken, so the EPS stays."""
    r = _eps(_eps_cf([(0.78, "2022-05-01")], ni=0.78, shares=730_900_000.0, cover=730_000_000.0,
                     start="2022-01-01", end="2022-03-31", cover_end="2022-04-25"))
    assert r["value"] == 0.78



def test_an_eps_beside_an_income_filed_in_thousands_is_left_alone():
    """Landmark Bancorp's 2025 10-K: $18.8M of net income tagged 18,775 beside
    a correct EPS of 3.07 on 6.1M shares. Income over shares says 0.003, but it
    is the income that slipped: its other quarters run ~$4-5M."""
    r = _eps(_eps_cf([(3.07, "2026-02-27")], ni=18_775.0, shares=6_100_000.0,
                     cover=5_500_000.0, start="2025-10-01", end="2025-12-31",
                     cover_end="2026-02-20", history=(4_600_000.0, 4_900_000.0)))
    assert r["value"] == 3.07


def test_without_other_periods_to_vouch_for_the_income_the_eps_stands():
    r = _eps(_eps_cf([(-60.0, "2025-10-28")], history=()))
    assert r["value"] == -60.0


def test_the_cash_flow_quarter_beats_an_equity_statement_quarter():
    """A filer tagging ShareBasedCompensation only year-to-date has Q2 from the
    difference; the equity statement's discrete Q2 must not replace it."""
    requisite = ("AdjustmentsToAdditionalPaidInCapitalSharebased"
                 "CompensationRequisiteServicePeriodRecognitionValue")

    def p(s, e, v, fp):
        return {"start": s, "end": e, "val": v, "fy": 2026, "fp": fp, "form": "10-Q",
                "filed": "2026-08-01" if fp == "Q2" else "2026-05-01"}
    cf = {"cik": 1, "facts": {"us-gaap": {
        "ShareBasedCompensation": {"units": {"USD": [
            p("2026-01-01", "2026-03-31", 40_000_000, "Q1"),
            p("2026-01-01", "2026-06-30", 90_000_000, "Q2")]}},
        requisite: {"units": {"USD": [p("2026-04-01", "2026-06-30", 44_000_000, "Q2")]}},
    }}}
    q2 = [r for r in norm.standardize_company(cf)
          if r["field"] == "sbc" and r["period_type"] == "quarterly"
          and r["period_end"] == "2026-06-30"]
    assert q2 and q2[0]["value"] == 50_000_000


def _filing_cf(q2_scale: float = 1.0) -> dict:
    """A 10-K and two 10-Qs; the Q2 10-Q's money facts optionally scaled."""
    def pt(end, val, accn, form, filed, fp, start=None):
        return {**({"start": start} if start else {}), "end": end, "val": val, "accn": accn,
                "form": form, "filed": filed, "fp": fp, "fy": 2025}
    k, q2, q3 = ("a-10k", "10-K", "2025-03-01", "FY"), ("a-q2", "10-Q", "2025-08-14", "Q2"), \
        ("a-q3", "10-Q", "2025-11-14", "Q3")
    assets = [pt("2024-12-31", 74_700_000, *k), pt("2023-12-31", 70_000_000, *k),
              pt("2024-12-31", 74_700_000 * q2_scale, *q2),
              pt("2025-06-30", 81_176_000 * q2_scale, *q2),
              pt("2024-12-31", 74_700_000, *q3), pt("2025-09-30", 85_400_000, *q3)]
    liab = [pt("2024-12-31", 30_000_000, *k), pt("2023-12-31", 28_000_000, *k),
            pt("2024-12-31", 30_000_000 * q2_scale, *q2),
            pt("2025-06-30", 31_000_000 * q2_scale, *q2),
            pt("2024-12-31", 30_000_000, *q3), pt("2025-09-30", 32_000_000, *q3)]
    cash = [pt("2024-12-31", 9_000_000, *k), pt("2023-12-31", 8_000_000, *k),
            pt("2024-12-31", 9_000_000 * q2_scale, *q2),
            pt("2025-06-30", 9_500_000 * q2_scale, *q2),
            pt("2024-12-31", 9_000_000, *q3), pt("2025-09-30", 9_900_000, *q3)]
    rev = [pt("2024-06-30", 5_000_000 * q2_scale, *q2, start="2024-04-01"),
           pt("2025-06-30", 6_000_000 * q2_scale, *q2, start="2025-04-01"),
           pt("2024-06-30", 5_000_000, "a-q2-26", "10-Q", "2026-08-14", "Q2", start="2024-04-01")]
    eq = [pt(p["end"], a["val"] - p["val"], p["accn"], p["form"], p["filed"], p["fp"])
          for a, p in zip(assets, liab)]
    tags = {"Assets": assets, "Liabilities": liab, "CashAndCashEquivalentsAtCarryingValue": cash,
            "Revenues": rev, "StockholdersEquity": eq}
    return {"cik": 924719,
            "facts": {"us-gaap": {t: {"units": {"USD": v}} for t, v in tags.items()}}}


def test_a_filing_tagged_a_thousand_times_small_is_put_back_on_scale():
    """SMID's Q2 2025 10-Q tags every figure without the statement's "in
    thousands": total assets of 81,176 between quarters of $74.7M and $85.4M,
    and its own comparative December balance at 74,700 where the 10-K has
    $74.7M. 92 of the 128 facts it shares with other filings sit a thousand
    times below them; the filing is rescaled whole."""
    rows = norm.standardize_company(_filing_cf(q2_scale=1e-3))
    got = {(r["field"], r["period_end"]): r for r in rows if r["period_type"] == "quarterly"}
    assert got[("total_assets", "2025-06-30")]["value"] == 81_176_000
    assert "(filing rescaled x1000)" in got[("total_assets", "2025-06-30")]["tag"]
    assert got[("total_assets", "2025-09-30")]["value"] == 85_400_000
    assert got[("revenue", "2025-06-30")]["value"] == 6_000_000


def test_filings_on_one_scale_are_left_alone():
    rows = norm.standardize_company(_filing_cf())
    assert not [r for r in rows if "rescaled" in (r.get("tag") or "")]
    assert norm._misscaled_filings(_filing_cf()["facts"]) == {}
    assert norm._misscaled_filings(_filing_cf(q2_scale=1e-3)["facts"]) == {"a-q2": 1e-3}


def test_income_to_common_a_thousand_times_net_income_is_rescaled():
    """First Northwest's 2017 10-K comparative: $8,961K of net income and
    8,960,766,000 to common. KFFB's fiscal 2026 quarters the same way."""
    best = _best(("net_income", "2017-12-31", 8_961_000),
                 ("net_income_to_common", "2017-12-31", 8_960_766_000),
                 pt="annual")
    norm._income_to_common_on_scale(best)
    row = best[("net_income_to_common", "2017-12-31", "annual")]
    assert row["value"] == 8_960_766 and "(rescaled /1000)" in row["tag"]


def test_income_to_common_no_preferred_dividend_explains_is_dropped():
    """Ascent Solar's Q1 2026: a $2.5M loss and +$13.8 billion to common, on
    total assets of $10M. Net income stands in for it."""
    best = _best(("net_income", "2026-03-31", -2_456_000),
                 ("net_income_to_common", "2026-03-31", 13_834_612_000),
                 ("total_assets", "2026-03-31", 10_000_000))
    norm._income_to_common_on_scale(best)
    assert ("net_income_to_common", "2026-03-31", "quarterly") not in best


def test_income_to_common_after_a_large_preferred_dividend_stands():
    """A $50K profit and a $10M deemed dividend: -$9.95M to common is real."""
    best = _best(("net_income", "2026-03-31", 50_000),
                 ("net_income_to_common", "2026-03-31", -9_950_000),
                 ("total_assets", "2026-03-31", 400_000_000))
    norm._income_to_common_on_scale(best)
    assert best[("net_income_to_common", "2026-03-31", "quarterly")]["value"] == -9_950_000


def _pt2(start, end, val, accn, filed, fp="Q1", form="10-Q", fy=2025):
    return {**({"start": start} if start else {}), "end": end, "val": val, "accn": accn,
            "form": form, "filed": filed, "fp": fp, "fy": fy}


def test_a_fact_a_later_filing_slips_a_thousand_times_keeps_its_scale():
    """Ultragenyx's 2026 Q1 10-Q repeats Q1 2025 stock pay as 40,000; the 2025
    10-Q filed $39.9M. The later filing wins a period by default, and the
    quarter between $40.1M and $39.0M ones read $40K. The value in line with
    the tag's other periods stands."""
    sbc = [_pt2("2024-01-01", "2024-03-31", 40_134_000, "q1-24", "2024-05-07", fy=2024),
           _pt2("2025-01-01", "2025-03-31", 39_910_000, "q1-25", "2025-05-07"),
           _pt2("2025-01-01", "2025-03-31", 40_000, "q1-26", "2026-05-06", fy=2026),
           _pt2("2026-01-01", "2026-03-31", 37_000_000, "q1-26", "2026-05-06", fy=2026)]
    cf = {"cik": 1515673, "facts": {"us-gaap": {"ShareBasedCompensation": {"units": {"USD": sbc}}}}}
    got = {r["period_end"]: r for r in norm.standardize_company(cf)
           if r["field"] == "sbc" and r["period_type"] == "quarterly"}
    assert got["2025-03-31"]["value"] == 40_000_000
    assert "rescaled x1000" in got["2025-03-31"]["tag"]
    assert got["2026-03-31"]["value"] == 37_000_000



def _nine_and_year(nine, year):
    """The fourth quarter `_ytd_to_quarters` gives for versions [(filed, $M)]."""
    pts = ([_pt("2025-01-01", "2025-09-30", v, "Q3", filed=f) for f, v in nine]
           + [_pt("2025-01-01", "2025-12-31", v, "FY", filed=f) for f, v in year])
    out = norm._ytd_to_quarters(pts, norm._recast_one_sided(pts))
    return next(r["val"] for r in out if r["end"] == "2025-12-31")


def test_a_year_is_not_differenced_against_nine_months_recast_after_it():
    """IFF sold a business in 2026: its Q3 10-Q recast 2025's nine months from
    $8,301M to $5,838M, and the $10,890M year became a $5,052M quarter."""
    assert _nine_and_year([("2025-11-04", 8301), ("2026-11-03", 5838)], [("2026-02-27", 10890)]) == 2589


def test_a_recast_year_is_differenced_against_nine_months_recast_too():
    nine = [("2025-11-04", 8301), ("2026-11-03", 5838)]
    assert _nine_and_year(nine, [("2026-02-27", 10890), ("2027-02-26", 7700)]) == 1862


def test_a_recast_year_is_not_differenced_against_the_nine_months_as_first_filed():
    """Occidental's 2024 year was recast without its chemicals business, its
    nine months never were: 22,019 - 19,965 gave a $2,054M quarter."""
    assert _nine_and_year([("2024-11-12", 19965)], [("2025-02-18", 26725), ("2026-02-18", 22019)]) == 6760


def test_a_year_already_on_the_new_accounting_keeps_the_nine_months_recast_to_it():
    """Bank of America adopted an accounting change in its 2025 10-K; the nine
    months followed in the 10-Q of a year later, and make a quarter in line."""
    assert _nine_and_year([("2025-10-31", 75000), ("2026-10-30", 84000)], [("2026-02-25", 112000)]) == 28000


def test_a_recast_in_revenue_carries_the_income_statement_but_not_cash_flow():
    """Revenue shows the sale; operating income is recast with it. A cash flow
    line restated on its own is a reclassification: its latest quarters add up
    to its latest year."""
    def pts(nine, recast, year):
        return {"units": {"USD": [_q("2025-01-01", "2025-09-30", nine * 1e6, "Q3", "2025-11-04"),
                                  _q("2025-01-01", "2025-09-30", recast * 1e6, "Q3", "2026-11-03"),
                                  _q("2025-01-01", "2025-12-31", year * 1e6, "FY", "2026-02-27")]}}

    def fourth(revenue):
        cf = {"cik": 51253, "facts": {"us-gaap": {
            "Revenues": revenue, "OperatingIncomeLoss": pts(900, 300, 1200),
            "NetCashProvidedByUsedInOperatingActivities": pts(600, 200, 800)}}}
        return {r["field"]: r["value"] / 1e6 for r in norm.standardize_company(cf)
                if r["period_end"] == "2025-12-31" and r["period_type"] == "quarterly"}
    sold = fourth(pts(8301, 5838, 10890))
    assert (sold["revenue"], sold["operating_income"], sold["operating_cash_flow"]) == (2589, 300, 600)
    kept = fourth(pts(8301, 8301, 10890))
    assert (kept["revenue"], kept["operating_income"]) == (2589, 900)


def test_a_year_corrected_by_a_little_still_corrects_its_fourth_quarter():
    assert _nine_and_year([("2025-11-04", 750)], [("2026-02-27", 1000), ("2027-02-26", 1005)]) == 255


def test_a_year_tagged_as_its_fourth_quarter_gives_way_to_the_year_less_three():
    """Tractor Supply's 10-K dates the year's $1,096M of net income to the
    fourth quarter: P/E read 10 instead of 19."""
    def run(q4):
        pts = [_q("2024-12-29", "2025-03-29", 179e6, "Q1", "2025-05-08"),
               _q("2025-03-30", "2025-06-28", 430e6, "Q2", "2025-08-07"),
               _q("2025-06-29", "2025-09-27", 259e6, "Q3", "2025-11-06"),
               _q("2025-09-28", "2025-12-27", q4, "FY", "2026-02-19"),
               _q("2024-12-29", "2025-12-27", 1096e6, "FY", "2026-02-19")]
        cf = {"cik": 916365, "facts": {"us-gaap": {"NetIncomeLoss": {"units": {"USD": pts}}}}}
        return {(r["period_end"], r["period_type"]): r["value"] for r in norm.standardize_company(cf)
                if r["field"] == "net_income"}[("2025-12-27", "quarterly")]
    assert run(1096e6) == 228e6
    assert run(231e6) == 231e6, "a reported quarter that is not the year stands"


def test_a_partial_revenue_line_is_not_the_fourth_quarter():
    """Teva tags a $1,500M item `Revenues` for the fourth quarter beside a
    $17,258M year whose other quarters were about $4,200M each."""
    def run(q4, year=17258e6):
        return _revenue_rows([
            _q("2025-01-01", "2025-03-31", 3891e6, "Q1", "2025-05-07"),
            _q("2025-04-01", "2025-06-30", 4176e6, "Q2", "2025-07-30"),
            _q("2025-07-01", "2025-09-30", 4480e6, "Q3", "2025-11-05"),
            _q("2025-10-01", "2025-12-31", q4, "FY", "2026-02-03"),
            _q("2025-01-01", "2025-12-31", year, "FY", "2026-02-03")])[("2025-12-31", "quarterly")]["value"]
    assert run(1500e6) == 4711e6
    assert run(4500e6) == 4500e6, "in line with the others: the filer's own figure"
    # The year does not cover the quarters either: nothing better to offer.
    assert run(1500e6, year=13000e6) == 1500e6


def test_no_derived_quarter_of_revenue_is_negative():
    """AppLovin's fourth quarter of 2023 was summed from parts to -$488M."""
    row = {"field": "revenue", "value": -488e6, "tag": "x", "filed": "2024-02-26"}
    assert not norm._possible(row) and norm._possible({**row, "field": "net_income"})


def test_a_balance_that_is_the_same_for_the_year_and_its_last_quarter_stands():
    best = {("total_assets", e, t): {"field": "total_assets", "statement": "balance", "value": v, "tag": "Assets"}
            for e, t, v in [("2025-03-31", "quarterly", 9.0), ("2025-06-30", "quarterly", 9.5),
                            ("2025-09-30", "quarterly", 9.7), ("2025-12-31", "quarterly", 10.0),
                            ("2025-12-31", "annual", 10.0)]}
    norm._year_or_part_tagged_as_the_fourth_quarter(best)
    assert best[("total_assets", "2025-12-31", "quarterly")]["value"] == 10.0


def test_a_quarter_labelled_a_year_does_not_cost_the_quarter():
    """Air Industries' March 2026 quarter ($11.6M) is also there as a year. The
    quarter is like the three before it, so it is the year that is wrong, for
    every line of that date."""
    def best(rows):
        return {(f, e, t): {"field": f, "statement": "income", "value": v, "tag": "T"} for f, e, t, v in rows}
    ends = ["2025-06-30", "2025-09-30", "2025-12-31", "2026-03-31"]
    b = best([("revenue", e, "quarterly", v) for e, v in zip(ends, [12.7, 10.3, 12.8, 11.6], strict=True)]
             + [("net_income", e, "quarterly", v) for e, v in zip(ends, [0.4, 0.3, 0.5, 0.2], strict=True)]
             + [("revenue", "2026-03-31", "annual", 11.6), ("net_income", "2026-03-31", "annual", 0.2)])
    before = {k: r["value"] for k, r in b.items()}
    norm._year_or_part_tagged_as_the_fourth_quarter(b)
    assert {k: r["value"] for k, r in b.items()} == before


def test_a_year_tagged_only_as_its_fourth_quarter_is_both():
    """L3Harris's 10-K gives 2025's $21,865M of revenue the fourth quarter's
    dates and tags no year."""
    def run(q4, year_income=True):
        def pts(vals):
            return [_q(a, b, v * 1e6, fp, f) for (a, b, fp, f), v in zip([
                ("2025-01-04", "2025-03-28", "Q1", "2025-04-24"), ("2025-03-29", "2025-06-27", "Q2", "2025-07-24"),
                ("2025-06-28", "2025-10-03", "Q3", "2025-10-30"), ("2025-10-04", "2026-01-02", "FY", "2026-02-12")],
                vals, strict=True)]
        income = pts([386, 458, 462, 300])
        if year_income:
            income.append(_q("2025-01-04", "2026-01-02", 1606e6, "FY", "2026-02-12"))
        cf = {"cik": 202058, "facts": {"us-gaap": {
            "Revenues": {"units": {"USD": pts([5132, 5426, 5659, q4])}},
            "NetIncomeLoss": {"units": {"USD": income}}}}}
        return {r["period_type"]: r["value"] / 1e6 for r in norm.standardize_company(cf)
                if r["field"] == "revenue" and r["period_end"] == "2026-01-02"}
    assert run(21865) == {"quarterly": 5648, "annual": 21865}
    assert run(5700) == {"quarterly": 5700}
    assert run(21865, year_income=False) == {"quarterly": 21865}, "no year ends there"


def test_an_earlier_filings_eps_takes_the_later_filings_split_basis():
    """Intercontinental Exchange split 5-for-1 in November 2016. Its 10-K of
    February 2017 garbled 2015's quarterly EPS, the 10-Q's 2.76 was kept under
    the 10-K's date, and read as already split: $2.76 beside $0.57."""
    def fact(val, filed, **k):
        return {"start": "2015-07-01", "end": "2015-09-30", "val": val, "filed": filed, "fy": 2016, "fp": "Q3",
                "form": "10-Q", **k}
    cf = {"facts": {"us-gaap": {
        "StockholdersEquityNoteStockSplitConversionRatio1": {"units": {"pure": [
            {"end": "2016-11-02", "val": 5, "filed": "2017-02-07"}]}},
        "WeightedAverageNumberOfDilutedSharesOutstanding": {"units": {"shares": [
            fact(111_000_000, "2016-11-01"), fact(555_000_000, "2017-02-07")]}}}}}
    raw = [{"field": "eps_diluted", "period_end": "2015-09-30", "period_type": "quarterly", "value": v, "filed": f,
            "tag": "EarningsPerShareDiluted"} for v, f in ((2.76, "2016-11-01"), (620_000.0, "2017-02-07"))]
    def row(field, value, filed):
        return {"field": field, "period_end": "2015-09-30", "period_type": "quarterly", "value": value,
                "filed": filed, "tag": field}
    best = {(r["field"], r["period_end"], r["period_type"]): r for r in (
        raw[1], row("net_income", 344e6, "2017-02-07"), row("shares_diluted", 111e6, "2016-11-01"),
        row("shares_outstanding", 110e6, "2016-11-01"))}
    # Neighbouring quarters vouch for the income's scale.
    for end in ("2014-12-31", "2015-03-31", "2015-06-30", "2015-12-31"):
        best["net_income", end, "quarterly"] = {**row("net_income", 350e6, "2017-02-07"), "period_end": end}
    norm._eps_against_its_own_income(best, raw, cf=cf)
    assert best["eps_diluted", "2015-09-30", "quarterly"]["value"] == pytest.approx(0.552)


def test_two_broken_covers_side_by_side_do_not_vouch_for_each_other():
    """JBS's June and September 2026 covers are both a thousand times over, and
    each was the other's nearest neighbour: it was valued at $14.8 trillion, and
    the correct December cover was one agreeing neighbour from being scaled up.
    Each period's own net income over EPS settles it."""
    ni = [_fact("net_income", "2025-12-31", 2_024_333_000, "annual"),
          _fact("eps_diluted", "2025-12-31", 1.89, "annual"),
          _fact("net_income", "2026-06-30", -102_109_000), _fact("eps_diluted", "2026-06-30", -0.09),
          _fact("net_income", "2026-09-30", 164_431_000), _fact("eps_diluted", "2026-09-30", 0.15)]
    covers = [_cover("2025-12-31", 1_068_508_877), _cover("2026-06-30", 1_070_929_187_000),
              _cover("2026-09-30", 1_071_859_412_000)]
    want = [1_068_508_877, 1_070_929_187, 1_071_859_412]
    assert [r["value"] for r in norm._rescale_cover_counts(covers + ni)[:3]] == want
    assert [r["value"] for r in norm._rescale_cover_counts(covers[1:] + ni)[:2]] == want[1:]


def test_net_income_in_the_wrong_unit_does_not_scale_a_cover_its_diluted_count_confirms():
    rows = [_cover("2026-06-30", 50_000_000), _cover("2026-09-30", 50_500_000),
            _fact("net_income", "2026-06-30", 25_000), _fact("eps_diluted", "2026-06-30", 0.5),
            _fact("net_income", "2026-09-30", 25_250), _fact("eps_diluted", "2026-09-30", 0.5),
            _fact("shares_diluted", "2026-06-30", 51_000_000), _fact("shares_diluted", "2026-09-30", 51_000_000)]
    assert [r["value"] for r in norm._rescale_cover_counts(rows)[:2]] == [50_000_000, 50_500_000]


def test_an_eps_restated_for_reverse_splits_does_not_shrink_the_cover():
    """Ascent Solar: 36,928,917 shares in 2022, and an EPS since restated for
    reverse splits that implies a thousandth of them."""
    for count in (36_928_917, 36_000_000):
        rows = [_cover("2022-12-31", count), _fact("net_income", "2022-12-31", -19_755_000, "annual"),
                _fact("eps_diluted", "2022-12-31", -19_755_000 / (count / 1000), "annual")]
        assert norm._rescale_cover_counts(rows)[0]["value"] == count


def test_a_cover_is_judged_by_the_quarter_its_report_covers():
    """Chesapeake's August 2024 cover is dated 5 August, on the June 10-Q, and
    22,449,929 shares were filed a thousand times over; so were its neighbours'."""
    rows = [_cover("2024-05-06", 22_270_177_000), _cover("2024-08-05", 22_449_929_000), _cover("2024-11-04", 22_780_819_000)]
    for end, ni, eps, diluted in (("2024-03-31", 46_200_000, 2.07, 22_306_000), ("2024-06-30", 18_200_000, 0.82, 22_335_000),
                                  ("2024-09-30", 17_500_000, 0.78, 22_564_000)):
        rows += [_fact("net_income", end, ni), _fact("eps_diluted", end, eps), _fact("shares_diluted", end, diluted)]
    assert [r["value"] for r in norm._rescale_cover_counts(rows)[:3]] == [22_270_177, 22_449_929, 22_780_819]
    # A cover long after the last period known says nothing about it.
    late = [_cover("2025-08-04", 23_544_479_000), *rows[3:]]
    assert norm._rescale_cover_counts(late)[0]["value"] == 23_544_479_000
