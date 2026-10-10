"""Serving-side licence gate: who may be sent which price feed."""
from __future__ import annotations

import pytest

from src.api import auth, licensing, queries
from src.ingest import eod


def test_external_plans_are_restricted_to_redistributable_sources():
    """Yahoo/Stooq/Tiingo-free bars back our own products only."""
    for name in ("free", "pro"):
        sources = licensing.servable_eod_sources(auth.plan_for(name))
        assert sources is not None, f"{name} must be filtered"
        assert "yahoo" not in sources and "stooq" not in sources


def test_an_internal_key_is_unrestricted():
    """`None` means no SQL filter at all — our own dashboard is covered by the
    internal-use terms a customer is not."""
    assert licensing.servable_eod_sources(auth.plan_for("internal")) is None


def test_an_unknown_plan_name_is_treated_as_external():
    """A typo'd plan must fail closed, never open."""
    assert licensing.servable_eod_sources(auth.plan_for("nonsense")) is not None


def test_the_gate_reads_the_ingest_registry(monkeypatch):
    """Registering a licensed feed is the whole change — no second list."""
    licensed = eod.EodProvider(
        "acme_exchange", True, "ACME redistribution addendum 2026",
        lambda s, d, f: "", lambda t, s: [])
    monkeypatch.setitem(eod.PROVIDERS, "acme_exchange", licensed)

    sources = licensing.servable_eod_sources(auth.plan_for("pro"))
    assert "acme_exchange" in sources
    assert "yahoo" not in sources


def test_a_redistribution_claim_must_name_its_licence():
    """The boolean is a legal assertion; it needs evidence attached."""
    with pytest.raises(ValueError, match="names no licence"):
        eod.register_provider(eod.EodProvider(
            "undocumented", True, "   ", lambda s, d, f: "", lambda t, s: []))


def test_registering_a_duplicate_provider_is_refused():
    with pytest.raises(ValueError, match="already registered"):
        eod.register_provider(eod.EodProvider(
            "yahoo", False, "x", lambda s, d, f: "", lambda t, s: []))


def test_the_source_filter_is_applied_in_sql_not_after_the_fetch():
    """An unlicensed row must never leave the database."""
    sql, params = queries.eod("aapl", "2026-01-01", "2026-03-01",
                              sources=["databento"])
    assert "source IN {sources:Array(String)}" in sql
    assert params["sources"] == ["databento"]

    sql, _ = queries.eod("AAPL", "2026-01-01", "2026-03-01", sources=None)
    assert "source IN" not in sql, "an internal key runs an unfiltered query"


def test_an_empty_source_list_withholds_everything():
    """`[]` is a real restriction — nothing is licensed yet — not a missing arg."""
    sql, params = queries.eod("AAPL", "2026-01-01", "2026-03-01", sources=[])
    assert "source IN {sources:Array(String)}" in sql
    assert params["sources"] == []


def test_withheld_rows_are_reported_rather_than_silently_dropped():
    """An empty series would otherwise read as 'we have no data for this symbol'."""
    plan = auth.plan_for("pro")
    assert licensing.withheld_notice(plan, 0) is None

    notice = licensing.withheld_notice(plan, 412)
    assert notice["withheld_rows"] == 412
    assert "redistribution" in notice["reason"]
    assert notice["detail"]


def test_price_derived_metrics_follow_the_price_licence(monkeypatch):
    """A P/E computed from unlicensed closes is still unlicensed."""
    monkeypatch.setenv("METRIC_PRICE_SOURCE", "eod_bars")
    monkeypatch.setenv("EOD_PROVIDER", "yahoo")
    assert licensing.price_data_is_redistributable() is False


def test_filings_derived_prices_make_the_valuation_grid_resellable(monkeypatch):
    """13F-derived marks are public domain, so what is computed from them may be
    resold — which is what puts market cap and P/E back in the paid product."""
    monkeypatch.setenv("METRIC_PRICE_SOURCE", "price_marks")
    monkeypatch.setenv("EOD_PROVIDER", "yahoo")  # irrelevant: metrics do not read it
    assert licensing.price_data_is_redistributable() is True

    licensed = eod.EodProvider(
        "acme_exchange", True, "ACME redistribution addendum 2026",
        lambda s, d, f: "", lambda t, s: [])
    monkeypatch.setitem(eod.PROVIDERS, "acme_exchange", licensed)
    monkeypatch.setenv("EOD_PROVIDER", "acme_exchange")
    assert licensing.price_data_is_redistributable() is True


def test_an_unset_provider_is_not_assumed_licensed(monkeypatch):
    monkeypatch.setenv("METRIC_PRICE_SOURCE", "eod_bars")
    monkeypatch.delenv("EOD_PROVIDER", raising=False)
    assert licensing.price_data_is_redistributable() is False


def test_iex_bars_are_read_from_their_own_table():
    """IEX and vendor bars share (symbol, dt); one table would let one replace
    the other, so a customer's licensed bars come from both tables."""
    sql, params = queries.eod("AAPL", "2026-01-01", "2026-03-01", sources=["iex", "sec_13f"])
    assert "FROM eod_bars_iex FINAL" in sql and "FROM eod_bars FINAL" in sql
    assert params["sources"] == ["iex", "sec_13f"]

    sql, _ = queries.eod("AAPL", "2026-01-01", "2026-03-01", sources=["iex"])
    assert "FROM eod_bars_iex FINAL" in sql and "FROM eod_bars FINAL" not in sql

    sql, _ = queries.eod("AAPL", "2026-01-01", "2026-03-01", sources=None)
    assert "eod_bars_iex" not in sql, "internal reads keep the consolidated vendor close"


def test_model_derived_data_is_sold_on_a_condition_not_withheld():
    from src.api import licensing as lic
    assert lic.dataset_is_redistributable("eightk_classifications")
    assert lic.use_restriction("eightk_classifications") == lic.NO_MODEL_TRAINING
    assert lic.use_restriction("financials_std") is None
    # A withheld dataset is never also "sold on a condition".
    assert not set(lic.USE_RESTRICTED) & set(lic.NON_REDISTRIBUTABLE)
