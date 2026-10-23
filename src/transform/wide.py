"""Build the wide `financials_q` relation the metric SQL reads, by pivoting
`financials_std` (long) to one row per fiscal quarter.

Discovered during integration: the dei cover-page `EntityCommonStockSharesOutstanding`
facts carry mid-quarter dates, creating PHANTOM quarters with only a share count.
We anchor on an income-statement line (revenue) via HAVING to drop them.
"""
from __future__ import annotations

# Standardized fields exposed as columns (the executors reference these).
CORE = [
    "revenue", "net_income", "operating_income", "cost_of_revenue", "gross_profit",
    "total_assets", "stockholders_equity", "current_assets", "current_liabilities",
    "cash_and_equivalents", "short_term_investments", "debt_current", "debt_noncurrent",
    "debt_total",
    "operating_cash_flow", "capex", "capitalized_software", "depreciation_amortization",
    "eps_diluted",
    "shares_diluted", "inventory", "receivables", "payables", "interest_expense",
    "income_tax_expense", "pretax_income", "investing_cash_flow", "retained_earnings",
]


def financials_q_sql(parquet_glob: str, symbol_literal: str, period_type: str = "quarterly") -> str:
    # OrNull: anyIf returns 0.0 for a missing fact, which reads as a real zero
    cols = ",\n".join(f"  anyIfOrNull(value, field = '{f}') AS {f}" for f in CORE)
    return (
        f"SELECT '{symbol_literal}' AS symbol, period_end,\n{cols}\n"
        f"FROM file('{parquet_glob}', 'Parquet')\n"
        f"WHERE period_type = '{period_type}'\n"
        f"GROUP BY period_end\n"
        # drop phantom quarters (dei cover-date rows with no income statement)
        f"HAVING revenue IS NOT NULL\n"
        f"ORDER BY period_end"
    )
