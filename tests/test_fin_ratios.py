"""Ratios computed from filed statements at read time. NVIDIA's quarters, $bn."""
import pytest

from src.api import fin_ratios as fr

Q = {
    "2025-04-27": dict(revenue=44.06, gross_profit=26.67, operating_income=21.64, net_income=18.77,
                       operating_cash_flow=27.41, capex=1.23, pretax_income=21.90,
                       income_tax_expense=3.13, shares_diluted=24.61),
    "2025-07-27": dict(revenue=46.74, gross_profit=33.85, operating_income=28.44, net_income=26.42,
                       operating_cash_flow=15.37, capex=1.90, pretax_income=31.20,
                       income_tax_expense=4.78, shares_diluted=24.53),
    "2025-10-26": dict(revenue=57.01, gross_profit=41.85, operating_income=36.01, net_income=31.91,
                       operating_cash_flow=23.75, capex=1.64, pretax_income=37.94,
                       income_tax_expense=6.03, shares_diluted=24.48),
    "2026-01-25": dict(revenue=68.13, gross_profit=51.09, operating_income=44.30, net_income=42.96,
                       operating_cash_flow=36.19, capex=1.28, pretax_income=50.40,
                       income_tax_expense=7.44),
    "2026-04-26": dict(revenue=81.61, gross_profit=61.16, operating_income=53.54, net_income=58.32,
                       operating_cash_flow=50.34, capex=1.76, pretax_income=69.90,
                       income_tax_expense=11.58, shares_diluted=24.39),
    "2026-07-26": dict(revenue=96.22, gross_profit=72.14, operating_income=63.73, net_income=59.69,
                       operating_cash_flow=24.08, capex=2.68, pretax_income=71.51,
                       income_tax_expense=11.82, shares_diluted=24.29, total_assets=320.27,
                       stockholders_equity=228.98, cash_and_equivalents=22.44,
                       short_term_investments=34.14, debt_current=1.0, debt_noncurrent=33.37,
                       current_assets=197.41, current_liabilities=43.02, inventory=31.57,
                       shares_outstanding=24.3),
}


def latest(rows):
    return rows[0]


def test_a_quarter_carries_its_margins_growth_and_trailing_returns():
    r = latest(fr.compute(Q, quarterly=True))
    assert r["period_end"] == "2026-07-26"
    assert r["gross_margin"] == pytest.approx(74.97, abs=0.01)
    assert r["revenue_growth_yoy"] == pytest.approx(105.86, abs=0.01)
    assert r["share_count_growth_yoy"] == pytest.approx(-0.98, abs=0.01)
    assert r["free_cash_flow"] == pytest.approx(21.40)
    # Returns over the trailing four quarters against the period-end balance.
    assert r["ttm_quarters"] == ["2025-10-26", "2026-01-25", "2026-04-26", "2026-07-26"]
    assert r["roe"] == pytest.approx(192.88 / 228.98 * 100, abs=0.01)
    assert r["net_cash"] == pytest.approx(56.58 - 34.37)
    assert r["current_ratio"] == pytest.approx(4.59, abs=0.01)


def test_absent_inputs_are_absent_not_zero():
    r = latest(fr.compute(Q, quarterly=True))
    assert r["interest_coverage"] is None      # no interest expense filed
    assert r["rd_pct_revenue"] is None
    older = [x for x in fr.compute(Q, quarterly=True) if x["period_end"] == "2025-04-27"][0]
    assert older["roe"] is None                # no balance sheet, no four quarters
    assert older["net_cash"] is None


def test_no_debt_line_on_a_filed_balance_sheet_gives_no_debt_to_equity():
    """A company with no borrowings and a bank whose borrowings sit on tags
    the pipeline does not map read the same; 0.00x would be confidently
    wrong for the second. Net cash still reads the sheet as debt-free."""
    q = {k: dict(v) for k, v in Q.items()}
    for k in ("debt_current", "debt_noncurrent"):
        q["2026-07-26"].pop(k)
    r = latest(fr.compute(q, quarterly=True))
    assert r["debt"] is None and r["net_cash"] == pytest.approx(56.58)
    assert r["debt_to_equity"] is None


def _with_debt(**lines):
    q = {k: dict(v) for k, v in Q.items()}
    for k in ("debt_current", "debt_noncurrent", "debt_total"):
        q["2026-07-26"].pop(k, None)
    q["2026-07-26"].update(lines)
    return latest(fr.compute(q, quarterly=True))


def test_a_current_debt_line_alone_is_a_half_mapped_sheet_not_a_debt_figure():
    """JPMorgan: $72bn of current debt mapped, ~$400bn of long-term debt not,
    no footnote total; the sum read 0.19x on Compare, the screener and the
    statements page."""
    r = _with_debt(debt_current=72.43, stockholders_equity=374.6)
    assert r["debt_to_equity"] is None
    assert r["debt_to_ebitda"] is None


def test_a_same_period_footnote_total_completes_a_half_mapped_sheet():
    r = _with_debt(debt_current=50.0, debt_total=114.49)
    assert r["debt_to_equity"] == pytest.approx(114.49 / 228.98, abs=0.01)


def test_long_term_debt_alone_is_a_complete_figure():
    """No current-debt line is no current debt: CleanSpark's notes are all
    long-term."""
    r = _with_debt(debt_noncurrent=34.37)
    assert r["debt_to_equity"] == pytest.approx(34.37 / 228.98, abs=0.01)


def test_debt_lines_filed_at_zero_are_no_debt():
    r = _with_debt(debt_current=0.0, debt_noncurrent=0.0)
    assert r["debt_to_equity"] == 0


def test_trailing_twelve_months_and_valuation_at_the_latest_close():
    t = fr.ttm(Q)
    assert t["revenue"] == pytest.approx(302.97)
    assert t["free_cash_flow"] == pytest.approx(127.0)
    assert t["gross_margin"] == pytest.approx(226.24 / 302.97 * 100, abs=0.01)
    # Share counts in millions (the placeholder floor reads real counts) and
    # the price in $ thousands keep market value in the fixture's $bn.
    v = fr.valuation(0.23, "2026-09-29", "yahoo", _in_millions(Q["2026-07-26"]), t)
    assert v["market_cap"] == pytest.approx(230.0 * 24.3)
    assert v["enterprise_value"] == pytest.approx(230.0 * 24.3 + 34.37 - 56.58)
    assert v["pe"] == pytest.approx(230.0 * 24.3 / 192.88, abs=0.05)
    assert v["ev_ebitda"] is None          # no D&A in the fixture
    q = {k: dict(x, depreciation_amortization=1.0) for k, x in Q.items()}
    assert fr.valuation(0.23, "2026-09-29", "yahoo", _in_millions(q["2026-07-26"]),
                        fr.ttm(q))["ev_ebitda"] > 0


def _in_millions(v: dict) -> dict:
    return {k: x * 1000 if k in ("shares_outstanding", "shares_diluted") else x for k, x in v.items()}


# TSMC, $m: the 20-F cover counts ordinary shares, the ADS is five of them.
_TSM = dict(shares_outstanding=25_932_524_521, shares_diluted=25_932_000_000,
            stockholders_equity=150_000e6, cash_and_equivalents=0)


def test_an_ads_is_valued_per_depositary_share():
    v = fr.valuation(300.0, "2026-10-30", "iex", _TSM, {"net_income": 50_000e6}, adr_ratio=5)
    assert v["market_cap"] == pytest.approx(300.0 * 25_932_524_521 / 5)
    assert v["pe"] == pytest.approx(300.0 * 25_932_524_521 / 5 / 50_000e6, abs=0.05)
    assert v["shares"] == pytest.approx(25_932_524_521 / 5)


def test_no_ads_ratio_is_ratio_one():
    v = fr.valuation(300.0, "2026-10-30", "iex", _TSM, {})
    assert v["market_cap"] == pytest.approx(300.0 * 25_932_524_521)


def test_a_cover_listing_one_class_of_several_does_not_shrink_market_value():
    # Mastercard's cover lists Class A only; the diluted count covers all classes.
    latest = dict(shares_outstanding=300e6, shares_diluted=920e6)
    assert fr.valuation(500.0, "2026-10-30", "iex", latest, {})["shares"] == 920e6


def test_a_cover_above_the_diluted_average_is_the_current_count():
    # Issuance after the quarter: the cover is newer than the weighted average.
    latest = dict(shares_outstanding=18.3e6, shares_diluted=8.7e6)
    assert fr.valuation(5.0, "2026-10-30", "iex", latest, {})["shares"] == 18.3e6


def test_a_placeholder_cover_count_is_no_share_count():
    # FOX's one share, a new holding company's hundred: never the shares in issue.
    assert fr.valuation(30.0, "2026-10-30", "iex", dict(shares_outstanding=1), {}) is None
    assert fr.MIN_LISTED_SHARES == __import__("executors").MIN_LISTED_SHARES


def test_four_quarters_must_be_consecutive():
    q = {k: v for k, v in Q.items() if k != "2026-01-25"}
    assert fr.trailing(q, "2026-07-26") is None


def test_roic_is_not_measured_against_capital_that_cash_has_all_but_cancelled():
    """NetApp, July 2026: equity $1.5bn, debt $2.5bn, cash and investments
    $3.6bn. Net of cash that leaves $0.4bn and a 352% return."""
    q = {k: dict(v) for k, v in Q.items()}
    q["2026-07-26"].update(stockholders_equity=1.495, debt_current=0.0, debt_noncurrent=2.488,
                           cash_and_equivalents=3.576, short_term_investments=0.0)
    r = fr.compute(q, quarterly=True)[0]
    assert r["roic_basis"] == "equity plus debt"
    assert r["roic"] < 5000       # on 3.983, not 0.407


def test_free_cash_flow_subtracts_capitalised_software_and_needs_one_spend_line():
    d = fr._with_derived({"operating_cash_flow": 100.0, "capitalized_software": 9.0})
    assert d["free_cash_flow"] == 91.0                # no PP&E line: software alone
    d = fr._with_derived({"operating_cash_flow": 100.0, "capex": 1.0, "capitalized_software": 9.0})
    assert d["free_cash_flow"] == 90.0
    assert fr._with_derived({"operating_cash_flow": 100.0})["free_cash_flow"] is None


def test_a_convertible_in_the_diluted_count_is_not_priced_into_market_value():
    # TMDX: 34.7M shares outstanding, 40.7M diluted. The engine values the
    # cover count unless it is under PARTIAL_COVER of the diluted count.
    latest = dict(shares_outstanding=34.7e6, shares_diluted=40.7e6)
    assert fr.valuation(100.0, "2026-10-30", "iex", latest, {})["shares"] == 34.7e6
    assert fr.PARTIAL_COVER == __import__("executors").PARTIAL_COVER


def test_a_convertible_issuers_cover_is_tested_against_its_basic_count():
    # CORZ Q3 2026: cover 322.2M, basic 327.7M, diluted 469.0M (if-converted notes).
    latest = dict(shares_outstanding=322.2362e6, shares_basic=327.7e6, shares_diluted=469.006e6)
    assert fr.valuation(12.72, "2026-11-09", "iex", latest, {})["shares"] == 322.2362e6
    # A one-class cover stays partial against basic: the diluted count.
    latest = dict(shares_outstanding=50e6, shares_basic=99e6, shares_diluted=100e6)
    assert fr.valuation(10.0, "2026-11-09", "iex", latest, {})["shares"] == 100e6


def test_enterprise_value_adds_redeemable_noncontrolling_interest():
    # APLD 31 Aug 2026: 302.39M shares at $16.705, debt 6,376.6M, cash 2,949.9M,
    # redeemable NCI (subsidiary preferred) 2,010.9M.
    latest = dict(shares_outstanding=302.38714e6, debt_current=112.645e6,
                  debt_noncurrent=6263.947e6, cash_and_equivalents=2949.909e6,
                  redeemable_noncontrolling_interest=2010.9e6, stockholders_equity=1602.472e6)
    v = fr.valuation(16.705, "2026-11-09", "iex", latest, {})
    base = 16.705 * 302.38714e6 + 6376.592e6 - 2949.909e6
    assert v["enterprise_value"] == pytest.approx(base + 2010.9e6)
    # An Up-C's redeemable units are its Class B shares, already on the cover.
    assert fr.valuation(16.705, "2026-11-09", "iex", latest, {},
                        multi_class=True)["enterprise_value"] == pytest.approx(base)
    # A currency trust's redeemable shares are its equity, not a claim beside it.
    del latest["stockholders_equity"]
    v = fr.valuation(16.705, "2026-11-09", "iex", latest, {})
    assert v["enterprise_value"] == pytest.approx(base)


def test_share_count_growth_is_on_basic_counts_where_both_years_file_them():
    """IREN: September 2025 was a profit quarter (361.7M diluted with its
    convertible notes, 270.7M basic), September 2026 a loss (398.6M both)."""
    q = {"2025-09-30": dict(revenue=240.3, net_income=385.0, shares_basic=270.70,
                            shares_diluted=361.68, _cover=283.47),
         "2025-12-31": dict(revenue=184.7), "2026-03-31": dict(revenue=137.2),
         "2026-06-30": dict(revenue=137.2),
         "2026-09-30": dict(revenue=228.0, net_income=-263.0, shares_basic=398.56,
                            shares_diluted=398.56, shares_outstanding=424.36)}
    r = latest(fr.compute(q, quarterly=True))
    assert r["share_count_growth_yoy"] == pytest.approx(47.23, abs=0.01)


def test_share_count_growth_stays_diluted_where_the_dilution_ratio_holds():
    q = {"2025-09-30": dict(revenue=1.0, shares_basic=50.0, shares_diluted=100.0),
         "2026-09-30": dict(revenue=1.0, shares_basic=51.0, shares_diluted=101.0)}
    r = latest(fr.compute(q, quarterly=True))
    assert r["share_count_growth_yoy"] == pytest.approx(1.0)


def test_an_up_c_keeps_diluted_share_growth_through_a_flip():
    q = {"2025-09-30": dict(revenue=1.0, net_income=5.0, shares_basic=30.0, shares_diluted=86.0),
         "2026-09-30": dict(revenue=1.0, net_income=-2.0, shares_basic=84.0, shares_diluted=84.0)}
    r = latest(fr.compute(q, quarterly=True, minority_class=True))
    assert r["share_count_growth_yoy"] == pytest.approx(-2.33, abs=0.01)


class _Client:
    """Answers the /ratios route's queries: an Up-C's income statements and its
    class_shares row."""

    def __init__(self, minority: bool):
        self.minority = minority

    def query(self, sql, parameters=None):
        class R:
            result_rows: list = []
        r = R()
        if "class_shares" in sql:
            r.result_rows = [(self.minority,)]
        elif parameters and parameters.get("statement") == "dei" \
                and parameters.get("ptype") == "quarterly":
            # Cover counts, dated a month after each quarter.
            r.result_rows = [("2025-10-31", "shares_outstanding", 30.5, "2025-11-05"),
                             ("2026-10-31", "shares_outstanding", 84.5, "2026-11-05")]
        elif parameters and parameters.get("statement") == "income" \
                and parameters.get("ptype") == "quarterly":
            r.result_rows = [(pe, f, v, pe) for pe, vals in (
                ("2025-09-30", {"revenue": 1.0, "net_income": 5.0, "shares_basic": 30.0,
                                "shares_diluted": 86.0}),
                ("2026-09-30", {"revenue": 1.0, "net_income": -2.0, "shares_basic": 84.0,
                                "shares_diluted": 84.0}))
                for f, v in vals.items()]
        return r


@pytest.mark.parametrize("minority, growth", [(True, -2.33), (False, 180.0)])
def test_the_ratios_route_reads_whether_the_listed_class_is_a_minority(minority, growth):
    from src.api import auth
    from src.api.routes import data
    out = data.ratios("UPC", "quarterly", plan=auth.Plan("t", 1, None, internal=True),
                      client=_Client(minority))
    assert out["periods"][0]["share_count_growth_yoy"] == pytest.approx(growth, abs=0.01)


def test_share_count_growth_stays_diluted_without_a_profit_loss_swing():
    """OpFi: profitable at both ends while its units were exchanged into
    Class A (28.2M -> 85.1M basic, 88.2M -> 85.6M diluted)."""
    q = {"2025-09-30": dict(revenue=1.0, net_income=41.6, shares_basic=28.16, shares_diluted=88.24,
                            shares_outstanding=87.31),
         "2026-09-30": dict(revenue=1.0, net_income=34.5, shares_basic=85.07, shares_diluted=85.57,
                            shares_outstanding=84.73)}
    r = latest(fr.compute(q, quarterly=True))
    assert r["share_count_growth_yoy"] == pytest.approx(-3.02, abs=0.01)


def test_share_count_growth_stays_diluted_without_cover_counts():
    q = {"2025-09-30": dict(revenue=240.3, net_income=385.0, shares_basic=270.70,
                            shares_diluted=361.68),
         "2026-09-30": dict(revenue=228.0, net_income=-263.0, shares_basic=398.56,
                            shares_diluted=398.56)}
    r = latest(fr.compute(q, quarterly=True))
    assert r["share_count_growth_yoy"] == pytest.approx(10.2, abs=0.01)


def test_a_cover_two_quarters_older_than_the_counts_gives_way_to_a_higher_basic_count():
    # NBIS: the 10-K cover (253.0M) lands on FY2025; the Q2 2026 6-K counts
    # 280.4M basic. 181 days apart: the basic count. After Q1 (90 days): the cover.
    latest = dict(shares_outstanding=253016971, shares_basic=280381615, shares_diluted=280381615,
                  _cover_end="2025-12-31", _count_end="2026-06-30")
    assert fr.valuation(141.415, "2026-11-09", "iex", latest, {})["shares"] == 280381615
    latest.update(_count_end="2026-03-31", shares_basic=258298911)
    assert fr.valuation(141.415, "2026-11-09", "iex", latest, {})["shares"] == 253016971
    # No basic count: a diluted one (OP units, convertibles) never replaces it.
    latest.update(shares_basic=None, shares_diluted=300e6)
    assert fr.valuation(141.415, "2026-11-09", "iex", latest, {})["shares"] == 253016971
    # A stale cover above the basic count (buybacks; a one-class basic) stands.
    latest.update(_count_end="2026-06-30", shares_basic=240e6, shares_diluted=240e6)
    assert fr.valuation(141.415, "2026-11-09", "iex", latest, {})["shares"] == 253016971


def test_an_up_cs_ratios_are_the_whole_companys():
    # Quantinuum, Q3 2026: Class A's part of a $117.851M loss is $18.9M.
    q = {"2026-09-30": dict(revenue=9.5e6, net_income=-18.9e6, profit_loss=-117.851e6,
                            total_assets=3.2e9, stockholders_equity=454.091e6,
                            minority_interest=2465.745e6)}
    row = fr.compute(q, quarterly=False, up_c=True)[0]
    assert row["net_margin"] == pytest.approx(-117.851 / 9.5 * 100, abs=0.01)
    assert row["net_income"] == -18.9e6       # the line itself stays as filed
    assert q["2026-09-30"]["net_income"] == -18.9e6
    assert fr.compute(q, quarterly=False)[0]["net_margin"] == pytest.approx(-18.9 / 9.5 * 100, abs=0.01)
    latest = dict(q["2026-09-30"], shares_outstanding=265.816e6)
    v = fr.valuation(64.01, "2026-12-24", "iex", latest, {}, multi_class=True, up_c=True)
    assert v["price_to_book"] == pytest.approx(5.83, abs=0.01)


def test_whole_company_without_the_filed_lines_keeps_the_parents():
    assert fr.whole_company(dict(net_income=5.0, stockholders_equity=9.0)) == dict(
        net_income=5.0, stockholders_equity=9.0)
