"""Efficiency executors: TTM flow / average balance, days, and the cycle."""
from __future__ import annotations

import executors as E


def test_turnovers_flow_over_avg_balance() -> None:
    at = E.render("asset_turnover")
    assert "sum(revenue) OVER w4" in at
    assert "first_value(total_assets) OVER w4" in at  # (begin+end)/2
    assert "count(*) OVER w4 = 4" in at


def test_days_metrics_use_365_and_avg_balance() -> None:
    for mid, bal in [("days_sales_outstanding", "receivables"),
                     ("days_inventory", "inventory"), ("days_payable", "payables")]:
        sql = E.render(mid)
        assert "365 *" in sql
        assert f"first_value({bal}) OVER w4" in sql


def test_cash_conversion_cycle_is_dso_plus_dio_minus_dpo() -> None:
    sql = E.render("cash_conversion_cycle")
    assert sql.count("365 *") == 3
    assert ") + (" in sql and ") - (" in sql


def test_accrual_ratio_cashflow_based_scaled_percent() -> None:
    sql = E.render("accrual_ratio")
    assert "sum(net_income) OVER w4" in sql
    assert "investing_cash_flow" not in sql   # securities bought are not accruals
    assert "* 100" in sql


def _accruals(rows: str) -> dict:
    import json

    import pytest

    pytest.importorskip("chdb")
    from chdb import session

    s = session.Session()
    s.query("DROP DATABASE IF EXISTS accr")
    s.query("CREATE DATABASE accr ENGINE = Atomic")
    s.query("USE accr")
    s.query("CREATE TABLE financials_q (symbol String, period_end Date, net_income Nullable(Float64), "
            "operating_cash_flow Nullable(Float64), investing_cash_flow Nullable(Float64), "
            "capex Nullable(Float64), capitalized_software Nullable(Float64), "
            "total_assets Nullable(Float64)) ENGINE = Memory")
    s.query(f"INSERT INTO financials_q VALUES {rows}")
    out = str(s.query(E.render("accrual_ratio"), "JSONEachRow")).strip().splitlines()
    return {(r["symbol"], r["period_end"]): r["accrual_ratio"] for r in map(json.loads, out)}


def test_accrual_ratio_needs_four_quarters_of_cash_flow() -> None:
    """An earnings release carries the quarter's income but no cash-flow
    statement, and a windowed sum skips the missing quarter: NVDA's trailing
    year read four quarters of net income against three of cash flow, 68.1%
    instead of the prior quarter's 57.9%. With a cash-flow quarter missing the
    year is unknown, so the prior quarter's reading stands."""
    import pytest

    got = _accruals("('A','2025-03-31',10,8,-2,3,NULL,100),('A','2025-06-30',10,8,-2,3,NULL,100),"
                    "('A','2025-09-30',10,8,-2,3,NULL,100),('A','2025-12-31',10,8,-2,3,NULL,100),"
                    # The release quarter: income and assets, no cash flow yet.
                    "('A','2026-03-31',10,NULL,NULL,NULL,NULL,100)")
    assert got[("A", "2025-12-31")] == pytest.approx((40 - (32 - 12)) / 100 * 100)
    assert got[("A", "2026-03-31")] is None


def test_accruals_are_income_less_free_cash_flow() -> None:
    """Buying Treasuries is not an accrual. NVDA's investing cash flow carried
    $40.6bn of securities and $17.5bn of equity stakes in FY26, and income less
    operating plus investing cash flow read 57.9% of assets; income less free
    cash flow (Stockopedia's, Simply Wall St's) reads its capex alone. Out of
    sample it ranked future profitability better (Quality IC 0.6976 vs 0.6943)."""
    import pytest

    rows = ",".join(f"('{s}','{d}',10,8,{icf},3,{sw},100)"
                    for s, icf, sw in (("A", -2, "NULL"), ("B", -50, "NULL"), ("C", -2, 1))
                    for d in ("2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31"))
    got = _accruals(rows)
    assert got[("A", "2025-12-31")] == pytest.approx(40 - (32 - 12))
    assert got[("B", "2025-12-31")] == pytest.approx(40 - (32 - 12))   # securities bought: no change
    assert got[("C", "2025-12-31")] == pytest.approx(40 - (32 - 16))   # capitalised software is capex


def test_accruals_read_a_filer_without_a_capex_line_as_spending_none() -> None:
    """Biotechs and software houses often tag no capex. Requiring it dropped a
    quarter of the companies; read as none, their accruals are income less
    operating cash flow."""
    import pytest

    rows = ",".join(f"('D','{d}',10,8,NULL,NULL,NULL,100)"
                    for d in ("2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31"))
    assert _accruals(rows)[("D", "2025-12-31")] == pytest.approx(40 - 32)
