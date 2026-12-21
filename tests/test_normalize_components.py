"""Component-derived fields: they fill gaps, and only where the filer proves them.

The identity `CostsAndExpenses + OperatingIncomeLoss = revenue` recovers ten
quarters for CleanSpark and would produce gross profit for Marvell. Both
behaviours are pinned here, because the failure mode is silent: a wrong revenue
looks exactly like a right one downstream.
"""
from __future__ import annotations

from src.transform.normalize import standardize_company


def _facts(tags: dict) -> dict:
    return {"cik": 1, "facts": {"us-gaap": tags, "dei": {}}}


def _usd(points: list[dict]) -> dict:
    return {"units": {"USD": points}}


def _q(start, end, val, fy=2026, fp="Q1", filed="2026-05-01"):
    return {"start": start, "end": end, "val": val, "fy": fy, "fp": fp, "filed": filed}


def test_a_gap_is_filled_when_the_identity_checks_out():
    """One quarter reported, one missing; the identity agrees on the reported one."""
    cf = _facts({
        "Revenues": _usd([_q("2026-01-01", "2026-03-31", 100)]),
        "CostsAndExpenses": _usd([
            _q("2026-01-01", "2026-03-31", 130),
            _q("2026-04-01", "2026-06-30", 140, fp="Q2", filed="2026-08-01"),
        ]),
        "OperatingIncomeLoss": _usd([
            _q("2026-01-01", "2026-03-31", -30),
            _q("2026-04-01", "2026-06-30", -20, fp="Q2", filed="2026-08-01"),
        ]),
    })
    rev = {r["period_end"]: r for r in standardize_company(cf) if r["field"] == "revenue"}
    assert rev["2026-03-31"]["value"] == 100, "the reported value must be kept as filed"
    assert "2026-06-30" in rev, "the missing quarter should be recovered"
    assert rev["2026-06-30"]["value"] == 120  # 140 + (-20)


def test_nothing_is_derived_when_the_identity_disagrees():
    """Marvell's shape: CostsAndExpenses excludes cost of revenue.

    The identity yields roughly half the true figure, so it must be rejected
    for this filer rather than used on the periods it cannot be checked against.
    """
    cf = _facts({
        "Revenues": _usd([_q("2026-01-01", "2026-03-31", 100)]),
        "CostsAndExpenses": _usd([
            _q("2026-01-01", "2026-03-31", 60),   # 60 + (-10) = 50, not 100
            _q("2026-04-01", "2026-06-30", 70, fp="Q2", filed="2026-08-01"),
        ]),
        "OperatingIncomeLoss": _usd([
            _q("2026-01-01", "2026-03-31", -10),
            _q("2026-04-01", "2026-06-30", -5, fp="Q2", filed="2026-08-01"),
        ]),
    })
    rev = {r["period_end"]: r for r in standardize_company(cf) if r["field"] == "revenue"}
    assert rev["2026-03-31"]["value"] == 100
    assert "2026-06-30" not in rev, "an identity this filer contradicts must not be used"


def test_an_unverifiable_identity_is_not_used():
    """No reported period means no way to check — so the assumption is not made."""
    cf = _facts({
        "CostsAndExpenses": _usd([_q("2026-04-01", "2026-06-30", 140)]),
        "OperatingIncomeLoss": _usd([_q("2026-04-01", "2026-06-30", -20)]),
    })
    assert [r for r in standardize_company(cf) if r["field"] == "revenue"] == []


def test_a_reported_value_is_never_replaced_by_a_derived_one():
    """Even when the derived value arrives in a later filing.

    A reported number is the company's own statement; an identity is our
    inference, and inference must not overwrite testimony.
    """
    cf = _facts({
        "Revenues": _usd([_q("2026-01-01", "2026-03-31", 100, filed="2026-05-01")]),
        "CostsAndExpenses": _usd([_q("2026-01-01", "2026-03-31", 130, filed="2026-09-01")]),
        "OperatingIncomeLoss": _usd([_q("2026-01-01", "2026-03-31", -30, filed="2026-09-01")]),
    })
    rev = [r for r in standardize_company(cf) if r["field"] == "revenue"]
    assert len(rev) == 1
    assert rev[0]["value"] == 100
    assert "+" not in rev[0]["tag"], "the reported tag must remain the source"


def test_a_year_to_date_component_pair_never_becomes_a_quarter():
    """companyfacts carries a 3-month AND a YTD figure against the same fp.

    Keying components on (end, fp) alone paired a nine-month cost with a
    nine-month operating income and labelled the result a quarter: CleanSpark's
    Q3 FY2026 came back as $455.6M instead of $138.0M.
    """
    cf = _facts({
        "Revenues": _usd([_q("2026-01-01", "2026-03-31", 100)]),
        "CostsAndExpenses": _usd([
            _q("2026-01-01", "2026-03-31", 130),
            _q("2026-04-01", "2026-06-30", 140, fp="Q2", filed="2026-08-01"),
            _q("2025-10-01", "2026-06-30", 400, fp="Q2", filed="2026-08-01"),  # YTD
        ]),
        "OperatingIncomeLoss": _usd([
            _q("2026-01-01", "2026-03-31", -30),
            _q("2026-04-01", "2026-06-30", -20, fp="Q2", filed="2026-08-01"),
            _q("2025-10-01", "2026-06-30", -60, fp="Q2", filed="2026-08-01"),  # YTD
        ]),
    })
    rev = {r["period_end"]: r["value"] for r in standardize_company(cf)
           if r["field"] == "revenue" and r["period_type"] == "quarterly"}
    assert rev["2026-06-30"] == 120, "the quarter, not the 340 year-to-date figure"


def test_a_cover_page_date_does_not_become_a_period():
    """`dei:EntityCommonStockSharesOutstanding` is dated when the filing was
    signed, not when the period ended.

    Lumentum gained quarters at 2025-10-28, 2026-01-27 and 2026-04-30 holding
    one field each; platform-wide 35.7% of all periods were these.
    """
    cf = {
        "cik": 1,
        "facts": {
            "us-gaap": {
                "Revenues": _usd([_q("2026-01-01", "2026-03-28", 100, filed="2026-04-30")]),
            },
            "dei": {
                "EntityCommonStockSharesOutstanding": {
                    "units": {"shares": [
                        # The real period end, alongside the income statement.
                        {"end": "2026-03-28", "val": 96_200_000, "fy": 2026, "fp": "Q1",
                         "filed": "2026-04-30"},
                        # The cover-page date: no statement lines anywhere near it.
                        {"end": "2026-04-30", "val": 96_500_000, "fy": 2026, "fp": "Q1",
                         "filed": "2026-04-30"},
                    ]}
                }
            },
        },
    }
    rows = standardize_company(cf)
    periods = {r["period_end"] for r in rows}
    assert "2026-03-28" in periods, "the real quarter must survive"
    assert "2026-04-30" not in periods, "a cover-page date is not a fiscal period"
    # The share count on the real period end is still wanted.
    assert any(r["field"] == "shares_outstanding" and r["period_end"] == "2026-03-28"
               for r in rows)


def _cover_only(cover_end, val=35_717_516):
    return {
        "cik": 1,
        "facts": {
            "us-gaap": {
                "Revenues": _usd([_q("2026-06-27", "2026-09-25", 1_474, filed="2026-11-03")]),
            },
            "dei": {
                "EntityCommonStockSharesOutstanding": {
                    "units": {"shares": [
                        {"end": cover_end, "val": val, "fy": 2027, "fp": "Q1",
                         "filed": "2026-11-03"},
                    ]}
                }
            },
        },
    }


def test_a_cover_count_dated_after_its_quarter_lands_on_that_quarter():
    """companyfacts dates the cover count only on the cover date. Dropping
    that period dropped the count with it: Fabrinet's 10-Q of 3 November 2026
    counts 35,717,516 shares on 23 October, and findata still served the
    August cover, as for 1,085 of the 1,290 companies that had filed since
    mid-October."""
    rows = standardize_company(_cover_only("2026-10-23"))
    assert "2026-10-23" not in {r["period_end"] for r in rows}
    shares = [r for r in rows if r["field"] == "shares_outstanding"]
    assert [(r["period_end"], r["period_type"], r["value"]) for r in shares] == [
        ("2026-09-25", "quarterly", 35_717_516)]
    assert shares[0]["first_filed"] == "2026-11-03"


def test_a_cover_count_with_no_quarter_before_it_is_still_dropped():
    rows = standardize_company(_cover_only("2027-03-01"))
    assert not [r for r in rows if r["field"] == "shares_outstanding"]


def _pretax(cf):
    return {(r["period_end"], r["period_type"]): r["value"] for r in standardize_company(cf)
            if r["field"] == "pretax_income"}


def _year(val, tag_end="2026-01-31"):
    return {"start": "2025-02-02", "end": tag_end, "val": val, "fy": 2026, "fp": "FY",
            "form": "10-K", "filed": "2026-03-11"}


def test_quarterly_pretax_is_net_income_plus_tax_where_the_years_confirm_it():
    # Marvell tags pretax only in its 10-Ks; its 10-Qs carry net income and tax
    # (Q2 FY27: 308.0 + 70.3 = 378.3), so quarterly EBIT, interest coverage and
    # the trailing pretax figure were missing.
    q2 = dict(start="2026-05-03", end="2026-08-01", fy=2027, fp="Q2", filed="2026-08-28")
    cf = _facts({
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest":
            _usd([_year(3046.6)]),
        "NetIncomeLoss": _usd([_year(2670.1), _q(val=308.0, **q2)]),
        "IncomeTaxExpenseBenefit": _usd([_year(376.5), _q(val=70.3, **q2)]),
    })
    got = _pretax(cf)
    assert got[("2026-01-31", "annual")] == 3046.6
    assert round(got[("2026-08-01", "quarterly")], 1) == 378.3


def test_no_pretax_is_derived_where_the_years_disagree():
    # Discontinued operations or minority interests break the identity.
    q2 = dict(start="2026-05-03", end="2026-08-01", fy=2027, fp="Q2", filed="2026-08-28")
    cf = _facts({
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest":
            _usd([_year(3046.6)]),
        "NetIncomeLoss": _usd([_year(3500.0), _q(val=308.0, **q2)]),
        "IncomeTaxExpenseBenefit": _usd([_year(376.5), _q(val=70.3, **q2)]),
    })
    assert ("2026-08-01", "quarterly") not in _pretax(cf)


def _cash_flow(field, tags):
    cf = _facts({t: _usd(pts) for t, pts in tags.items()})
    return {r["period_end"]: r["value"] for r in standardize_company(cf)
            if r["field"] == field and r["period_type"] == "quarterly"}


def test_generic_debt_proceeds_fill_only_where_no_long_term_tag_is_filed():
    # Marvell files its notes as ProceedsFromIssuanceOfDebt (998.9 in Q1 FY27),
    # so debt_issued was missing. A filer that tags long-term debt keeps it:
    # the generic tag can include revolver draws.
    q1 = dict(start="2026-02-01", end="2026-05-02", fy=2027, fp="Q1", filed="2026-05-29")
    q2 = dict(start="2026-05-03", end="2026-08-01", fy=2027, fp="Q2", filed="2026-08-28")
    got = _cash_flow("debt_issued", {
        "ProceedsFromIssuanceOfDebt": [_q(val=998.9e6, **q1), _q(val=1500e6, **q2)],
        "ProceedsFromIssuanceOfLongTermDebt": [_q(val=500e6, **q2)]})
    assert got == {"2026-05-02": 998.9e6, "2026-08-01": 500e6}


def test_preferred_stock_proceeds_have_a_field():
    # Marvell's $2.0bn convertible preferred, Q1 FY27.
    q1 = dict(start="2026-02-01", end="2026-05-02", fy=2027, fp="Q1", filed="2026-05-29")
    got = _cash_flow("preferred_issued", {
        "ProceedsFromIssuanceOfPreferredStockAndPreferenceStock": [_q(val=2000e6, **q1)]})
    assert got == {"2026-05-02": 2000e6}


def _clsk_fy2026(cost_of_revenue: int | None) -> dict:
    """CleanSpark's FY2026 10-K: `Revenues` tagged 0 for the year beside
    $1,460.0M of costs and a $883.5M operating loss; the statement itself
    reads "Bitcoin mining revenue, net $576,534" (thousands). The prior year
    was tagged as filed, so the identity has its proof there."""
    year = {"fy": 2026, "fp": "FY", "form": "10-K", "filed": "2026-11-24"}
    prior = {"fy": 2025, "fp": "FY", "form": "10-K", "filed": "2025-11-25"}
    tags = {
        "Revenues": _usd([{"start": "2024-10-01", "end": "2025-09-30", "val": 766_314, **prior},
                          {"start": "2025-10-01", "end": "2026-09-30", "val": 0, **year}]),
        "CostsAndExpenses": _usd([
            {"start": "2024-10-01", "end": "2025-09-30", "val": 447_365, **prior},
            {"start": "2025-10-01", "end": "2026-09-30", "val": 1_460_015, **year}]),
        "OperatingIncomeLoss": _usd([
            {"start": "2024-10-01", "end": "2025-09-30", "val": 318_949, **prior},
            {"start": "2025-10-01", "end": "2026-09-30", "val": -883_481, **year}]),
    }
    if cost_of_revenue is not None:
        tags["CostOfRevenue"] = _usd([
            {"start": "2024-10-01", "end": "2025-09-30", "val": 343_101, **prior},
            {"start": "2025-10-01", "end": "2026-09-30", "val": cost_of_revenue, **year}])
    return _facts(tags)


def test_a_zero_revenue_beside_a_cost_of_revenue_gives_way_to_the_identity():
    """A company with a cost of revenue had revenue: the tagged zero is not the
    figure, and it must not disprove the identity for every other period."""
    rev = {(r["period_end"], r["period_type"]): r["value"]
           for r in standardize_company(_clsk_fy2026(342_307)) if r["field"] == "revenue"}
    assert rev[("2026-09-30", "annual")] == 576_534
    assert rev[("2025-09-30", "annual")] == 766_314


def test_a_zero_revenue_with_no_cost_of_revenue_stands():
    """Without a cost of revenue there is no proof the company sold anything:
    a pre-revenue company's operating loss can differ from its costs (grants,
    gains), and its zero is its figure."""
    rev = {(r["period_end"], r["period_type"]): r["value"]
           for r in standardize_company(_clsk_fy2026(None)) if r["field"] == "revenue"}
    assert rev[("2026-09-30", "annual")] == 0


def test_a_zero_revenue_its_gross_loss_confirms_stands():
    """Gross profit equal to minus the cost of revenue is the filer saying it
    sold nothing (Clearone-style quarters: $27K of cost, a $27K gross loss)."""
    cf = _clsk_fy2026(342_307)
    year = {"fy": 2026, "fp": "FY", "form": "10-K", "filed": "2026-11-24"}
    cf["facts"]["us-gaap"]["GrossProfit"] = _usd(
        [{"start": "2025-10-01", "end": "2026-09-30", "val": -342_307, **year}])
    rev = {(r["period_end"], r["period_type"]): r["value"]
           for r in standardize_company(cf) if r["field"] == "revenue"}
    assert rev[("2026-09-30", "annual")] == 0


def test_a_segment_total_tagged_as_the_year_gives_way_to_the_years_own_total():
    """NetApp's FY2026 10-K tags its Hybrid Cloud segment's $6,237M as
    `Revenues` (the segment note: "Net revenues 6,237 / 688 / 6,925") beside
    the statement's $6,925M under the ASC 606 tag. `Revenues` ranks first, so
    the segment was served as the year, $688M short of its own four quarters."""
    def p(start, end, val, fp, form="10-Q", filed="2026-06-05"):
        return {"start": start, "end": end, "val": val, "fy": 2026, "fp": fp, "form": form,
                "filed": filed}
    k = {"form": "10-K", "filed": "2026-06-05"}
    cf = _facts({
        "Revenues": _usd([p("2025-04-26", "2026-04-24", 6_237, "FY", **k)]),
        "RevenueFromContractWithCustomerExcludingAssessedTax": _usd([
            p("2025-04-26", "2025-07-25", 1_559, "Q1", filed="2025-09-02"),
            p("2025-07-26", "2025-10-24", 1_705, "Q2", filed="2025-12-01"),
            p("2025-04-26", "2025-10-24", 3_264, "Q2", filed="2025-12-01"),
            p("2025-10-25", "2026-01-23", 1_713, "Q3", filed="2026-02-26"),
            p("2025-04-26", "2026-01-23", 4_977, "Q3", filed="2026-02-26"),
            p("2025-04-26", "2026-04-24", 6_925, "FY", **k)]),
    })
    rev = {(r["period_end"], r["period_type"]): r["value"]
           for r in standardize_company(cf) if r["field"] == "revenue"}
    assert rev[("2026-04-24", "quarterly")] == 1_948
    assert rev[("2026-04-24", "annual")] == 6_925


def test_the_increase_in_contract_liabilities_is_a_cash_flow_field():
    """IREN's FY2026: $1,842M of customer prepayments in operating cash flow,
    the fair value's DCF has to be able to set aside (2 December 2026)."""
    year = {"fy": 2026, "fp": "FY", "form": "10-K", "filed": "2026-08-27"}
    cf = _facts({
        "IncreaseDecreaseInContractWithCustomerLiability": _usd(
            [{"start": "2025-07-01", "end": "2026-06-30", "val": 1_842_000_000, **year}]),
        "NetCashProvidedByUsedInOperatingActivities": _usd(
            [{"start": "2025-07-01", "end": "2026-06-30", "val": 2_100_000_000, **year}]),
    })
    got = {(r["field"], r["period_type"]): r["value"] for r in standardize_company(cf)}
    assert got[("contract_liability_change", "annual")] == 1_842_000_000


def test_the_trailing_year_carries_the_contract_liability_change():
    from src.api import ttm

    assert "contract_liability_change" in ttm.FLOWS


def test_the_shares_convertible_notes_add_to_the_diluted_count_are_a_field():
    """American Airlines' 2024 10-K: 61.7M of its 721.3M diluted shares were
    its convertible notes as if converted. The fair value's DCF keeps the
    notes in net debt, so it needs these to take them out of the count."""
    year = {"fy": 2024, "fp": "FY", "form": "10-K", "filed": "2025-02-19"}
    span = {"start": "2024-01-01", "end": "2024-12-31", **year}
    cf = _facts({
        "IncrementalCommonSharesAttributableToConversionOfDebtSecurities":
            {"units": {"shares": [{**span, "val": 61_728_000}]}},
        "WeightedAverageNumberOfDilutedSharesOutstanding":
            {"units": {"shares": [{**span, "val": 721_300_000}]}},
    })
    got = {(r["field"], r["period_type"]): r["value"] for r in standardize_company(cf)}
    assert got[("shares_convertible", "annual")] == 61_728_000
    assert got[("shares_diluted", "annual")] == 721_300_000


def test_the_trailing_year_carries_the_counts_the_fair_value_nets_convertibles_with():
    from src.api import ttm

    assert {"shares_basic", "shares_convertible"} <= set(ttm.SHARES)


def _three_years(conv, diluted, basic):
    def pts(vals):
        return {"units": {"shares": [
            {"start": f"{y}-01-01", "end": f"{y}-12-31", "fy": y, "fp": "FY", "form": "10-K",
             "filed": f"{y + 1}-02-27", "val": v} for y, v in zip((2023, 2024, 2025), vals)]}}
    return {
        "IncrementalCommonSharesAttributableToConversionOfDebtSecurities": pts(conv),
        "WeightedAverageNumberOfDilutedSharesOutstanding": pts(diluted),
        "WeightedAverageNumberOfSharesOutstandingBasic": pts(basic),
    }


def test_options_filed_under_the_convertible_tag_are_not_convertible_shares():
    """Monster files no convertible instrument, yet its "convertible" shares
    are the whole of its dilution in every period: its options under the
    wrong tag. Taken as convertibles, the fair value dropped its dilution."""
    cf = _facts(_three_years([8_000_000, 8_541_000, 8_564_000],
                             [1_052_000_000, 1_013_107_000, 984_451_000],
                             [1_044_000_000, 1_004_566_000, 975_887_000]))
    assert not [r for r in standardize_company(cf) if r["field"] == "shares_convertible"]


def test_a_filer_with_a_convertible_instrument_keeps_its_convertible_shares():
    facts = _three_years([8_000_000, 8_541_000, 8_564_000],
                         [1_052_000_000, 1_013_107_000, 984_451_000],
                         [1_044_000_000, 1_004_566_000, 975_887_000])
    facts["ConvertibleNotesPayable"] = {"units": {"USD": [
        {"end": "2025-12-31", "fy": 2025, "fp": "FY", "form": "10-K", "filed": "2026-02-27",
         "val": 500_000_000}]}}
    assert [r for r in standardize_company(_facts(facts)) if r["field"] == "shares_convertible"]


def test_convertibles_that_are_part_of_the_dilution_are_kept():
    # WEC Energy: convertibles beside options, no plain convertible tag.
    cf = _facts(_three_years([2_000_000, 3_000_000, 4_000_000],
                             [320_000_000, 321_000_000, 322_000_000],
                             [315_000_000, 315_500_000, 316_000_000]))
    assert [r for r in standardize_company(cf) if r["field"] == "shares_convertible"]


def _per_share(points):
    return {"units": {"USD/shares": points}}


_Q = {"start": "2026-07-01", "end": "2026-09-30", "fy": 2026, "fp": "Q3",
      "form": "10-Q", "filed": "2026-11-06"}


def test_eps_filed_only_as_continuing_operations_is_the_eps():
    """CleanSpark files its EPS only as IncomeLossFromContinuingOperationsPer
    BasicShare, with no discontinued operations: its earnings stopped in 2022."""
    cf = _facts({
        "IncomeLossFromContinuingOperationsPerBasicShare": _per_share([{**_Q, "val": -0.89}]),
        "IncomeLossFromContinuingOperationsPerDilutedShare": _per_share([{**_Q, "val": -0.89}]),
    })
    got = {(r["field"], r["period_end"]): r["value"] for r in standardize_company(cf)}
    assert got[("eps_basic", "2026-09-30")] == -0.89
    assert got[("eps_diluted", "2026-09-30")] == -0.89


def test_continuing_eps_is_not_the_eps_beside_discontinued_operations():
    cf = _facts({
        "IncomeLossFromContinuingOperationsPerBasicShare": _per_share([{**_Q, "val": -0.89}]),
        "IncomeLossFromDiscontinuedOperationsNetOfTax": _usd([{**_Q, "val": 50_000_000}]),
    })
    assert not [r for r in standardize_company(cf) if r["field"] == "eps_basic"]


def test_the_total_eps_wins_over_the_continuing_one():
    cf = _facts({
        "EarningsPerShareBasic": _per_share([{**_Q, "val": 1.10}]),
        "IncomeLossFromContinuingOperationsPerBasicShare": _per_share([{**_Q, "val": 0.95}]),
    })
    got = {(r["field"], r["period_end"]): r["value"] for r in standardize_company(cf)}
    assert got[("eps_basic", "2026-09-30")] == 1.10
