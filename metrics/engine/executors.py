"""Hand-written executors for metrics the pure-arithmetic compiler can't express.

First family: return-on-capital (ROE/ROA/ROCE/ROIC) — a trailing-twelve-month
flow divided by an AVERAGE balance. Both need window functions:

    flow_ttm    = SUM(flow) over the 4 quarters ending at the current row
    avg_balance = (balance_now + balance_at_start_of_the_4q_window) / 2   # (begin+end)/2

Input relation `financials_q`: one row per (symbol, period_end) with the
standardized fact columns, ALREADY point-in-time-resolved (each fact is the value
from the latest filing with filed <= as_of; restatements superseded). The window
`w4` needs a full 4 quarters, else the metric is NULL.

Run:  python metrics/engine/executors.py            # prints ROE
      python metrics/engine/executors.py roic
"""
from __future__ import annotations

import sys

W4 = "PARTITION BY symbol ORDER BY period_end ROWS BETWEEN 3 PRECEDING AND CURRENT ROW"
ENOUGH = "count(*) OVER w4 = 4"  # require a complete trailing year


def ttm(expr: str) -> str:
    """Trailing-twelve-month sum of a flow expression."""
    return f"sum({expr}) OVER w4"


def avg_bal(expr: str) -> str:
    """(begin + end)/2 average of a balance over the TTM window."""
    return f"(({expr}) + first_value({expr}) OVER w4) / 2"


def _return_on(metric_id: str, numerator: str, denominator: str) -> str:
    return (
        f"-- {metric_id}: trailing flow / average balance (percent)\n"
        f"SELECT\n"
        f"    symbol,\n"
        f"    period_end,\n"
        f"    if({ENOUGH},\n"
        f"       ({numerator}) / nullIf({denominator}, 0) * 100,\n"
        f"       NULL) AS {metric_id}\n"
        f"FROM financials_q\n"
        f"WINDOW w4 AS ({W4})\n"
        f"ORDER BY symbol, period_end"
    )


_TOTAL_DEBT = "debt_current + debt_noncurrent"
_EBIT = "pretax_income + interest_expense"
# effective tax rate on a TTM basis, clamped to [0, 0.35], default 0.21 when N/A.
_TAX_RATE = (
    f"least(greatest({ttm('income_tax_expense')} "
    f"/ nullIf({ttm('pretax_income')}, 0), 0), 0.35)"
)
_NOPAT = f"({ttm(_EBIT)}) * (1 - ifNull({_TAX_RATE}, 0.21))"


def roe() -> str:
    return _return_on("roe", ttm("net_income"), avg_bal("stockholders_equity"))


def roa() -> str:
    return _return_on("roa", ttm("net_income"), avg_bal("total_assets"))


def roce() -> str:
    return _return_on("roce", ttm(_EBIT), avg_bal("total_assets - current_liabilities"))


def roic() -> str:
    return _return_on(
        "roic", _NOPAT, avg_bal(f"{_TOTAL_DEBT} + stockholders_equity - cash_and_equivalents")
    )


# Metric id -> renderer. compile_sql imports this to know which "unhandled"
# metrics now have an executor.
EXECUTORS = {"roe": roe, "roa": roa, "roce": roce, "roic": roic}


def render(metric_id: str) -> str:
    return EXECUTORS[metric_id]()


if __name__ == "__main__":
    mid = sys.argv[1] if len(sys.argv) > 1 else "roe"
    print(f"# executor-backed metrics: {', '.join(EXECUTORS)}\n")
    print(render(mid))
