"""Ratios on a near-zero or negative base are stored as not meaningful."""
from __future__ import annotations

import sys

import pytest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "metrics" / "engine"))

import executors as E  # noqa: E402
import registry as R  # noqa: E402

from src.load import compute  # noqa: E402


def test_margins_and_returns_declare_a_plausible_range():
    reg = R.load()
    for mid in ("gross_margin", "operating_margin", "net_margin", "fcf_margin",
                "ebitda_margin", "roe", "roic"):
        lo, hi = reg.metrics[mid].valid_range
        assert lo < 0 < hi
    assert reg.metrics["gross_margin"].valid_range == (-100.0, 100.0)
    # A currency amount has no plausible range to declare.
    assert reg.metrics["ebit"].valid_range is None


def test_the_range_is_enforced_where_metrics_are_written():
    reg = R.load()
    sql = compute._insert_metric("fcf_margin", reg, "auto", "2026-10-08")
    if sql is None:  # fcf_margin may be executor-backed
        sql = compute._insert_metric("fcf_margin", reg, "executor", "2026-10-08")
    assert ("if(isFinite(fcf_margin) AND fcf_margin BETWEEN -1000.0 AND 100.0, "
            "fcf_margin, nan)") in sql
    roe = compute._insert_metric("roe", reg, "executor", "2026-10-08")
    assert "BETWEEN -500.0 AND 500.0" in roe
    # An unbounded metric still drops non-finite values.
    ebit = (compute._insert_metric("ebit", reg, "auto", "2026-10-08")
            or compute._insert_metric("ebit", reg, "executor", "2026-10-08"))
    assert "AND isFinite(ebit)" in ebit


def test_returns_need_a_positive_base():
    """Negative equity turns a profit into a negative ROE; it is null instead."""
    for mid in ("roe", "roa", "roce", "roic"):
        sql = E.EXECUTORS[mid]()
        assert ") > 0, (" in sql and "* 100, nan)" in sql


def test_long_term_debt_is_carried_only_into_periods_that_reported_current_debt():
    """Baxter's 10-Qs tag short-term borrowings and no long-term line; its
    year-end long-term debt stands in, never older than two quarters."""
    sql = compute._carried_debt_sql(["BAX"])
    assert "WHERE field = 'debt_current'" in sql          # the period reported debt
    assert "LEFT ANTI JOIN" in sql                         # ...and no long-term line
    assert "'debt_noncurrent' AS field" in sql             # only long-term is carried
    assert "c.period_end >= n.period_end" in sql           # from an earlier or same-day figure
    assert "if(c.period_type = 'annual', 400, 200)" in sql
    assert "symbol IN ('BAX')" in sql
    # Rolled forward by long-term debt issued and repaid since, never copied.
    assert "n.v + (fc.cum - fn.cum) AS value" in sql
    assert "field IN ('debt_issued', 'debt_repaid')" in sql
    assert sql.rstrip().endswith("WHERE value > 0")


def test_both_pivots_read_the_carried_debt():
    reg = R.load()
    assert "debt_noncurrent' AS field" in compute._facts_wide_sql(reg, ["BAX"])
    assert "debt_noncurrent' AS field" in compute._quarterly_snapshot_sql()


def test_net_debt_survives_a_missing_short_term_investments_line():
    import compile_sql as CS
    sql = CS.inline("net_debt", R.load())
    assert "coalesce(f.short_term_investments, 0)" in sql


def test_cash_ratio_survives_a_missing_short_term_investments_line():
    """Bloom Energy's newest cash ratio was from 2019: no short-term investments
    line, so the bare sum was NULL, as net debt's was before."""
    import compile_sql as CS
    sql = CS.inline("cash_ratio", R.load())
    assert "coalesce(f.short_term_investments, 0)" in sql


def test_warrants_rights_and_units_get_no_valuation():
    """GMBLZ's dividend yield read 2,403%: a warrant's price over its issuer's
    per-share figures. Valuation metrics leave such tickers out; a metric
    priced on the security itself (a return) keeps them."""
    reg = R.load()
    pe = compute._insert_metric("pe_ratio", reg, "executor", "2026-10-08", non_common=True)
    assert "NOT IN (SELECT DISTINCT a.symbol FROM company_profiles" in pe
    assert "company_profiles" not in compute._insert_metric("pe_ratio", reg, "executor", "2026-10-08")
    margin = compute._insert_metric("gross_margin", reg, "auto", "2026-10-08", non_common=True)
    assert "company_profiles" not in margin


def test_implausible_values_are_stored_as_not_meaningful():
    """Near-zero denominators gave P/E 23 million, interest coverage 1.4
    million, days inventory 315 million; every ratio prone to it has a range."""
    reg = R.load()
    for mid in ("pe_ratio", "fcf_yield", "dividend_yield", "interest_coverage", "days_inventory",
                "institutional_ownership_pct", "effective_tax_rate", "return_1m", "accrual_ratio"):
        assert reg.metrics[mid].valid_range is not None, mid
    lo, hi = reg.metrics["market_cap"].valid_range
    assert lo == 1e3 and hi == 2e13


def test_stability_damps_a_percent_series_in_percent():
    """Revenue growth and FCF margin are held in percent; damping them by 1
    (a fraction's unit) zeroed revenue stability for most companies."""
    assert "nullIf(100 + abs(avg(g) OVER w20), 0)" in E.EXECUTORS["revenue_stability"]()
    assert "(100 + abs(avg(m) OVER w20))" in E.EXECUTORS["fcf_stability"]()
    assert "(1 + abs(avg(m) OVER w20))" in E.EXECUTORS["eps_stability"]()  # dollars, not percent


def test_debt_to_ebitda_has_no_value_when_ebitda_is_not_positive():
    """CRWD read 79.9x and NET 6.9x: net cash over negative EBITDA is a
    positive quotient of two negatives, not leverage. The registry's own edge
    case: null when EBITDA <= 0 (NaN, which no reader serves)."""
    import math
    import re

    import compile_sql as CS
    chdb = pytest.importorskip("chdb")

    expr = CS.inline("debt_to_ebitda", R.load())
    cols = sorted(set(re.findall(r"f\.(\w+)", expr)))

    def run(**v):
        row = ", ".join(f"toNullable(toFloat64({v.get(c, 'NULL')})) AS {c}" for c in cols)
        out = str(chdb.query(f"SELECT {expr} AS x FROM (SELECT {row}) AS f", "CSV")).strip()
        return float(out) if out not in ("\\N", "") else None

    # CRWD, TTM to 31 July 2026: debt 746M, cash 5,014M; operating loss.
    crwd = run(debt_total=746e6, cash_and_equivalents=5013.6e6, operating_income=-140e6,
               depreciation_amortization=86.6e6)
    assert crwd is None or math.isnan(crwd)
    ok = run(debt_total=500e6, cash_and_equivalents=100e6, operating_income=150e6,
             depreciation_amortization=50e6)
    assert ok == pytest.approx(2.0)


def _run_inline(mid: str, **v) -> float | None:
    import re

    import compile_sql as CS
    chdb = pytest.importorskip("chdb")
    expr = CS.inline(mid, R.load())
    cols = sorted(set(re.findall(r"f\.(\w+)", expr)))
    row = ", ".join(f"toNullable(toFloat64({v.get(c, 'NULL')})) AS {c}" for c in cols)
    out = str(chdb.query(f"SELECT {expr} AS x FROM (SELECT {row}) AS f", "CSV")).strip()
    return float(out) if out not in ("\\N", "") else None


def test_ebit_is_operating_income():
    """Alphabet's trailing pretax income carried ~$127bn of gains on equity
    securities: EBIT read $290.7bn against $157.0bn of operating income, above
    its own EBITDA, and ROIC 40% against ~23%. EBIT is operating income."""
    assert _run_inline("ebit", operating_income=157.0e9, pretax_income=290.7e9,
                       interest_expense=0) == pytest.approx(157.0e9)


def test_ebit_falls_back_to_pretax_plus_interest_without_an_operating_line():
    """Fluence and most banks file no operating income."""
    assert _run_inline("ebit", pretax_income=50e6, interest_expense=10e6) == pytest.approx(60e6)


def test_ebit_without_an_operating_line_leaves_non_operating_income_out():
    """Pretax plus interest kept interest income and other gains in: within 5%
    of filed operating income for 40% of company-quarters, 57% without them."""
    assert _run_inline("ebit", pretax_income=50e6, interest_expense=10e6,
                       nonoperating_income=8e6) == pytest.approx(52e6)
    assert _run_inline("ebit", operating_income=40e6, pretax_income=50e6,
                       nonoperating_income=8e6) == pytest.approx(40e6)


def test_ebitda_without_an_operating_line_leaves_non_operating_income_out():
    assert _run_inline("ebitda", cost_of_revenue=900e6, pretax_income=358.8e6,
                       interest_expense=46.3e6, nonoperating_income=27.2e6,
                       depreciation_amortization=147.1e6) == pytest.approx(525.0e6)


def test_every_ebit_reads_operating_income_first():
    from src.load import compute
    assert E._EBIT.startswith("coalesce(operating_income,")
    assert compute._SNAP_TTM["ttm_ebit"] == E._EBIT


def test_preferreds_and_notes_get_no_valuation_once_the_line_tables_exist():
    """SLNHP's market cap was Soluna's common share count at the preferred's
    $11.00 (security_lines). Before the cover and 13F snapshots exist, only
    warrants, rights and units can be named."""
    from src.transform import security_lines

    class Client:
        def __init__(self, tables):
            self.tables = tables

        def query(self, sql):
            name = sql.split()[-1]
            return type("R", (), {"result_rows": [[1 if name in self.tables else 0]]})()

    every = {"company_profiles", "class_shares", "snap_13f_holder_counts", "eod_bars"}
    assert compute._non_common_sql(Client(every)) == security_lines.NON_COMMON_SQL
    derivative_only = compute._non_common_sql(Client({"company_profiles"}))
    assert derivative_only == security_lines.DERIVATIVE_LINES_SQL
    assert compute._non_common_sql(Client(set())) is None
    reg = R.load()
    mc = compute._insert_metric("market_cap", reg, "executor", "2026-11-10",
                                non_common=compute._non_common_sql(Client(every)))
    assert "snap_13f_holder_counts" in mc and "class_shares" in mc


def test_net_debt_to_ebitda_is_unknown_where_ebitda_is_unknown():
    """NaN is "not meaningful": CleanSpark's negative trailing EBITDA. A
    trailing year with no EBITDA on file is unknown, and stored as NaN it
    withdrew the filed year from every reader (queries._latest_grid):
    Starbucks' fiscal 2025 2.70x, NextEra's 6.07x, Exelon's 5.51x, Waters'
    0.81x, 219 companies in all on 10 November 2026."""
    import re

    chdb = pytest.importorskip("chdb")
    reg = R.load()
    expr = compute.C.inline("debt_to_ebitda", reg)
    facts = sorted(set(re.findall(r"f\.(\w+)", expr)))
    rows = {  # operating income, D&A, debt, cash
        "SBUX": (None, 1.0e9, 15.0e9, 3.0e9),     # no operating income on file
        "CLSK": (-600e6, 150e6, 1.8e9, 0.4e9),    # EBITDA negative: not meaningful
        "OK": (800e6, 200e6, 3.0e9, 1.0e9),
    }
    cols = ", ".join(f"{c} Nullable(Float64)" for c in facts)
    values = []
    for sym, (oi, da, debt, cash) in rows.items():
        known = {"operating_income": oi, "depreciation_amortization": da,
                 "debt_total": debt, "cash_and_equivalents": cash}
        values.append(f"('{sym}', " + ", ".join(
            "NULL" if known.get(c) is None else repr(known[c]) for c in facts) + ")")
    sql = (f"SELECT symbol, toString({expr}) FROM values('symbol String, {cols}', "
           + ", ".join(values) + ") AS f ORDER BY symbol")
    out = dict(line.split(",") for line in
               str(chdb.query(sql, "CSV")).replace('"', "").split())
    assert out == {"CLSK": "nan", "OK": "2", "SBUX": "\\N"}


def test_net_debt_to_ebitda_is_never_struck_on_one_quarter():
    """A quarter's row divided the balance sheet's net debt by that quarter's
    EBITDA alone: Coherent's September 2026 read 4.07x beside 1.31x on the
    trailing year. The ratio is kept for filed years and trailing years."""
    reg = R.load()
    sql = compute._insert_metric("debt_to_ebitda", reg, "auto", "2026-11-12")
    assert "FROM facts_wide AS f WHERE f.period_type IN ('annual')" in sql
    assert "FROM facts_ttm AS f" in sql
    # Flow over flow is meaningful for a single quarter: no other metric loses it.
    assert "WHERE f.period_type IN" not in compute._insert_metric("ebitda", reg, "auto", "2026-11-12")
