"""Currency translation: which rate applies, and when to decline."""
from __future__ import annotations

import importlib

fx_mod = importlib.import_module("src.transform.fx")
norm = importlib.import_module("src.transform.normalize")

# 1 EUR = N units. USD strengthens across the window, CAD weakens.
ROWS = [
    ("USD", "2025-01-02", 1.00), ("USD", "2025-07-01", 1.10), ("USD", "2025-12-31", 1.20),
    ("CAD", "2025-01-02", 1.50), ("CAD", "2025-07-01", 1.50), ("CAD", "2025-12-31", 1.50),
]


def rates() -> "fx_mod.FxRates":
    return fx_mod.FxRates(ROWS)


def test_a_flow_uses_the_period_average_not_the_closing_rate():
    """Revenue accrues across the period, so it translates at the average.

    Here USD averages (1.00+1.10+1.20)/3 = 1.10 against a closing 1.20. Using the
    closing rate would overstate a half-year of revenue by 9%, and by most of the
    move in a year where a currency slides.
    """
    flow, rate = rates().to_usd(1_500, "CAD", "2025-12-31", "2025-01-01")
    assert round(rate, 6) == round(1.10 / 1.50, 6)
    assert round(flow, 2) == 1_100.00


def test_an_instant_uses_the_closing_rate():
    """Total assets exist on one date, so they translate at that date's rate."""
    stock, rate = rates().to_usd(1_500, "CAD", "2025-12-31")
    assert round(rate, 6) == round(1.20 / 1.50, 6)
    assert round(stock, 2) == 1_200.00


def test_a_weekend_period_end_carries_the_previous_rate_forward():
    """Rates publish on business days; a quarter ending on a Sunday has none."""
    stock, rate = rates().to_usd(1_500, "CAD", "2026-01-04")   # after the last row
    assert round(rate, 6) == round(1.20 / 1.50, 6)
    assert round(stock, 2) == 1_200.00


def test_usd_passes_through_untouched():
    assert rates().to_usd(1_234.5, "USD", "2025-12-31", "2025-01-01") == (1_234.5, 1.0)


def test_an_uncovered_currency_returns_nothing():
    """Declining is the point: recording an unconverted figure in a USD column
    is the failure this module exists to prevent."""
    assert rates().to_usd(1_000, "ZWL", "2025-12-31") is None


def test_a_date_before_the_series_begins_returns_nothing():
    assert rates().to_usd(1_000, "CAD", "1990-01-01") is None


def test_share_counts_are_never_treated_as_money():
    """A Canadian filer's share count is a count, not an amount in CAD."""
    assert norm._currency_of("shares", "shares") is None
    assert norm._currency_of("CAD", "shares") is None


def test_per_share_units_carry_their_currency():
    assert norm._currency_of("CAD/shares", "USD/shares") == "CAD"
    assert norm._currency_of("USD/shares", "USD/shares") == "USD"
    assert norm._currency_of("shares", "USD/shares") is None


def test_normalize_translates_a_foreign_filing_end_to_end():
    """Cameco files revenue in CAD under the IFRS taxonomy."""
    cf = {"cik": 1009001, "facts": {"ifrs-full": {"Revenue": {"units": {"CAD": [
        {"start": "2025-01-01", "end": "2025-12-31", "fp": "FY", "fy": 2025,
         "form": "40-F", "filed": "2026-03-19", "val": 1_500},
    ]}}}}}
    rows = norm.standardize_company(cf, fx=rates())
    rev = next(r for r in rows if r["field"] == "revenue")
    assert round(rev["value"], 2) == 1_100.00     # average rate, as a flow


def test_normalize_without_rates_skips_rather_than_mis_records():
    """No fx table is the old behaviour, and it must stay a skip."""
    cf = {"cik": 1009001, "facts": {"ifrs-full": {"Revenue": {"units": {"CAD": [
        {"start": "2025-01-01", "end": "2025-12-31", "fp": "FY", "fy": 2025,
         "form": "40-F", "filed": "2026-03-19", "val": 1_500},
    ]}}}}}
    assert [r for r in norm.standardize_company(cf) if r["field"] == "revenue"] == []
