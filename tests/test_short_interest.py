"""FINRA consolidated short interest: parsing, windowing, and the licence gate."""
from __future__ import annotations

import datetime

from src.api import auth, licensing, queries
from src.ingest.short_interest import month_bounds, parse_csv, recent_months

_CSV = (
    '"accountingYearMonthNumber","symbolCode","issueName","issuerServicesGroupExchangeCode",'
    '"marketClassCode","currentShortPositionQuantity","previousShortPositionQuantity",'
    '"stockSplitFlag","averageDailyVolumeQuantity","daysToCoverQuantity","revisionFlag",'
    '"changePercent","changePreviousNumber","settlementDate"\n'
    '"20260814","A","Agilent Technologies Inc.","A","NYSE","5170553","5749623",,'
    '"1369994","3.77",,"-10.07","-579070","2026-08-14"\n'
    '"20260814","AAA","Alternative Access First Prior","E","ARCA","7843","8896",,'
    '"83513","1.00",,"-11.84","-1053","2026-08-14"\n'
)


def test_rows_map_to_the_short_interest_table():
    rows = parse_csv(_CSV)
    assert rows[0] == {"symbol": "A", "settlement_date": "2026-08-14",
                       "short_interest": 5170553, "avg_daily_volume": 1369994,
                       "days_to_cover": 3.77}


def test_the_header_row_is_not_a_security():
    assert len(parse_csv(_CSV)) == 2


def test_a_row_without_a_symbol_or_date_is_dropped():
    bad = _CSV + '"20260814","","No Symbol","A","NYSE","1","1",,"1","1",,"0","0","2026-08-14"\n'
    assert len(parse_csv(bad)) == 2

    bad = _CSV + '"20260814","ZZZZ","No Date","A","NYSE","1","1",,"1","1",,"0","0",""\n'
    assert len(parse_csv(bad)) == 2


def test_an_unparseable_days_to_cover_is_absent_not_zero():
    """A zero days-to-cover is a real figure — no short interest at all."""
    row = parse_csv(_CSV.replace('"3.77"', '""'))[0]
    assert row["days_to_cover"] is None
    assert row["short_interest"] == 5170553, "the real numbers survive"


def test_a_missing_volume_does_not_discard_the_short_position():
    row = parse_csv(_CSV.replace('"1369994"', '"n/a"'))[0]
    assert row["avg_daily_volume"] == 0
    assert row["short_interest"] == 5170553


def test_month_bounds_cover_both_settlement_dates():
    """Settlement is twice monthly, so a whole-month window catches both."""
    assert month_bounds("2026-02") == ("2026-02-01", "2026-02-28")
    assert month_bounds("2024-02") == ("2024-02-01", "2024-02-29"), "leap year"
    assert month_bounds("2026-08") == ("2026-08-01", "2026-08-31")


def test_recent_months_walks_back_across_a_year_boundary():
    assert recent_months(3, datetime.date(2026, 1, 15)) == ["2026-01", "2025-12", "2025-11"]


# --- licensing --------------------------------------------------------------

def test_short_interest_is_not_resellable_as_data():
    """FINRA forbids charging for the data and forbids end users passing it on,
    so API plans — which hand customers the rows — never receive it."""
    assert licensing.dataset_is_redistributable("short_interest") is False
    assert licensing.servable_dataset(auth.plan_for("pro"), "short_interest") is False
    assert licensing.servable_dataset(auth.plan_for("free"), "short_interest") is False


def test_an_internal_key_may_receive_it():
    assert licensing.servable_dataset(auth.plan_for("internal"), "short_interest") is True


def test_filings_derived_datasets_stay_redistributable():
    """The restriction is per-source; SEC-derived data is public domain."""
    for dataset in ("financials_std", "institutional_holdings", "company_profiles"):
        assert licensing.dataset_is_redistributable(dataset) is True
        assert licensing.servable_dataset(auth.plan_for("pro"), dataset) is True


def test_a_refusal_names_the_terms_rather_than_just_saying_no():
    msg = licensing.dataset_refusal("short_interest")
    assert "FINRA" in msg and "incremental fee" in msg


def test_short_interest_may_be_displayed_inside_a_subscription():
    """FINRA's bundling clause: allowed alongside fee-liable data at no
    incremental fee, attributed. Recorded, so a product can act on it."""
    terms = licensing.bundle_terms("short_interest")
    assert terms and "no incremental fee" in terms
    assert licensing.bundle_terms("eod") is None


def test_attribution_is_carried_with_the_data():
    """FINRA's terms require they be named wherever the data is shown."""
    assert licensing.attribution("short_interest") == "Source: FINRA"
    assert licensing.attribution("financials_std") is None


def test_the_query_is_newest_settlement_first():
    sql, params = queries.short_interest("aapl", limit=10)
    assert "ORDER BY settlement_date DESC" in sql
    assert params == {"symbol": "AAPL", "lim": 10}

    sql, params = queries.short_interest("AAPL", since="2025-01-01")
    assert "settlement_date >= {since:Date}" in sql
    assert params["since"] == "2025-01-01"


def test_crypto_exchange_data_is_not_resellable():
    """Coinbase licenses its public market data for personal or research use."""
    from src.ingest.crypto import PROVIDERS
    assert not any(p.redistributable for p in PROVIDERS.values())
    assert licensing.dataset_is_redistributable("crypto_ohlcv") is False
