"""Forensic scores: Beneish M-score, Altman Z'' and the DuPont factors.

Beneish (1999) is eight year-over-year indices; above -1.78 flags a likely
earnings manipulator. Altman Z'' (1995) is the model for non-manufacturers,
on book equity rather than market value, so it needs no price. The DuPont
factors split return on equity into what drives it.
"""
from __future__ import annotations

import json
import math

import pytest

chdb = pytest.importorskip("chdb")

import executors as E  # noqa: E402
from tests.test_metric_validity import _run_inline  # noqa: E402

_Q = ["2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31",
      "2026-03-31", "2026-06-30", "2026-09-30", "2026-12-31"]

# Per quarter: revenue, gross profit, SG&A, D&A, net income, operating cash flow.
_FLOWS_PRIOR = (100.0, 40.0, 10.0, 5.0, 8.0, 10.0)
_FLOWS_NOW = (120.0, 42.0, 13.0, 5.0, 12.0, 6.0)
# Balances: receivables, current assets, PP&E, total assets, current liabilities, long-term debt.
_BAL_PRIOR = (50.0, 150.0, 200.0, 500.0, 80.0, 120.0)
_BAL_NOW = (90.0, 180.0, 210.0, 600.0, 100.0, 170.0)

_COLS = ("revenue", "gross_profit", "selling_general_admin", "depreciation_amortization",
         "net_income", "operating_cash_flow", "receivables", "current_assets", "ppe_net",
         "total_assets", "current_liabilities", "debt_noncurrent")


def _rows(symbol: str, drop: str | None = None) -> list[str]:
    out = []
    for i, d in enumerate(_Q):
        vals = (_FLOWS_PRIOR + _BAL_PRIOR) if i < 4 else (_FLOWS_NOW + _BAL_NOW)
        cells = ["NULL" if c == drop else repr(v) for c, v in zip(_COLS, vals, strict=True)]
        out.append(f"('{symbol}', '{d}', {', '.join(cells)})")
    return out


@pytest.fixture(scope="module")
def beneish():
    from chdb import session
    s = session.Session()
    s.query("DROP DATABASE IF EXISTS forensic")
    s.query("CREATE DATABASE forensic ENGINE = Atomic")
    s.query("USE forensic")
    cols = ", ".join(f"{c} Nullable(Float64)" for c in _COLS)
    s.query(f"CREATE TABLE financials_q (symbol String, period_end Date, cost_of_revenue Nullable(Float64), "
            f"{cols}) ENGINE=MergeTree ORDER BY (symbol, period_end)")
    names = "symbol, period_end, " + ", ".join(_COLS)
    s.query(f"INSERT INTO financials_q ({names}) VALUES " + ",".join(_rows("ACME") + _rows("NOSGA", drop="selling_general_admin")))
    out = str(s.query(E.render("beneish_m_score"), "JSONEachRow")).strip()
    return {(r["symbol"], r["period_end"]): r["beneish_m_score"] for r in map(json.loads, out.splitlines())}


def test_beneish_is_the_eight_index_model_on_trailing_years(beneish):
    dsri = (90 / 480) / (50 / 400)
    gmi = (160 / 400) / (168 / 480)
    aqi = (1 - (180 + 210) / 600) / (1 - (150 + 200) / 500)
    sgi = 480 / 400
    depi = (20 / (20 + 200)) / (20 / (20 + 210))
    sgai = (52 / 480) / (40 / 400)
    lvgi = ((100 + 170) / 600) / ((80 + 120) / 500)
    tata = (48 - 24) / 600
    m = (-4.84 + 0.920 * dsri + 0.528 * gmi + 0.404 * aqi + 0.892 * sgi + 0.115 * depi
         - 0.172 * sgai + 4.679 * tata - 0.327 * lvgi)
    assert beneish[("ACME", "2026-12-31")] == pytest.approx(m, abs=1e-6)


def test_beneish_needs_a_prior_year_and_every_input(beneish):
    # The first year has no year before it.
    assert beneish[("ACME", "2025-12-31")] is None
    # A missing index is no score, not a partial one.
    assert beneish[("NOSGA", "2026-12-31")] is None


def test_altman_z_double_prime_is_the_non_manufacturer_model_on_book_equity():
    # X1 = 50/500, X2 = 100/500, X3 = 40/500, X4 = 200/300.
    z = _run_inline("altman_z_double_prime", current_assets=150.0, current_liabilities=100.0,
                    retained_earnings=100.0, operating_income=40.0, total_assets=500.0,
                    stockholders_equity=200.0, total_liabilities=300.0)
    assert z == pytest.approx(6.56 * 0.1 + 3.26 * 0.2 + 6.72 * 0.08 + 1.05 * (200 / 300))


def test_the_dupont_factors_multiply_back_to_return_on_equity():
    v = dict(net_income=60.0, pretax_income=80.0, operating_income=100.0,
             total_assets=1000.0, stockholders_equity=400.0, revenue=500.0)
    tax = _run_inline("tax_burden", **v)
    interest = _run_inline("interest_burden", **v)
    leverage = _run_inline("equity_multiplier", **v)
    assert (tax, interest, leverage) == pytest.approx((0.75, 0.8, 2.5))
    # NI/EBT x EBT/EBIT x EBIT/revenue x revenue/assets x assets/equity = NI/equity.
    assert tax * interest * (100 / 500) * (500 / 1000) * leverage == pytest.approx(60 / 400)
    # No positive equity, no multiplier: NaN, the registry's no-value, which no reader serves.
    for equity in (0.0, -50.0):
        v = _run_inline("equity_multiplier", total_assets=1000.0, stockholders_equity=equity)
        assert v is None or math.isnan(v)
