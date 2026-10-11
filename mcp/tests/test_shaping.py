from equifolio_data_mcp import shaping

UNIVERSE = [
    {"symbol": "AAPL", "name": "Apple Inc.", "exchange": "Nasdaq", "asset_type": "Stock"},
    {
        "symbol": "APLE",
        "name": "Apple Hospitality REIT, Inc.",
        "exchange": "NYSE",
        "asset_type": "Stock",
    },
    {"symbol": "XAPL", "name": "Pineapple Fund", "exchange": "", "asset_type": "Fund"},
    {"symbol": "NVDA", "name": "NVIDIA CORP", "exchange": "Nasdaq", "asset_type": "Stock"},
]


def test_search_exact_ticker_first():
    assert shaping.search_symbols(UNIVERSE, "nvda")[0]["symbol"] == "NVDA"


def test_search_name_prefix_before_substring():
    assert [m["symbol"] for m in shaping.search_symbols(UNIVERSE, "apple")] == [
        "AAPL",
        "APLE",
        "XAPL",
    ]


def test_search_empty_query_matches_nothing():
    assert shaping.search_symbols(UNIVERSE, "  ") == []


def test_pivot_statement_newest_first_and_limited():
    rows = [
        {"period_end": "2026-01-31", "field": "revenue", "value": 10.0, "filed": "2026-02-20"},
        {"period_end": "2026-04-30", "field": "revenue", "value": 12.0, "filed": "2026-05-20"},
        {"period_end": "2026-04-30", "field": "net_income", "value": 3.0, "filed": "2026-05-20"},
        {"period_end": "2025-10-31", "field": "revenue", "value": 9.0, "filed": "2025-11-20"},
    ]
    out = shaping.pivot_statement(rows, 2)
    assert [p["period_end"] for p in out] == ["2026-04-30", "2026-01-31"]
    assert out[0]["items"] == {"revenue": 12.0, "net_income": 3.0}


def test_pivot_statement_takes_latest_filing_date():
    rows = [
        {"period_end": "2026-04-30", "field": "revenue", "value": 12.0, "filed": "2026-05-20"},
        {"period_end": "2026-04-30", "field": "eps", "value": 1.0, "filed": "2026-08-01"},
    ]
    assert shaping.pivot_statement(rows, 1)[0]["filed"] == "2026-08-01"


def test_tail_series_keeps_latest_oldest_first():
    pts = [{"dt": f"2026-0{i}-01", "value": i} for i in range(1, 6)]
    assert shaping.tail_series(list(reversed(pts)), 2) == [
        {"date": "2026-04-01", "value": 4},
        {"date": "2026-05-01", "value": 5},
    ]


def test_company_summary_drops_contact_details_and_clips():
    profile = {
        "symbol": "X",
        "name": "X Corp",
        "phone": "555",
        "hq_street": "1 Main",
        "description": "word " * 500,
    }
    out = shaping.company_summary(profile, None)
    assert "phone" not in out and "hq_street" not in out
    assert len(out["description"]) <= shaping.TEXT_LIMIT


def test_feed_summary_keeps_terms_verbatim_and_limits_rows():
    body = {
        "days": 14,
        "source": "SEC EDGAR Form 8-K",
        "use_restriction": "May not be used to train.",
        "filings": [{"symbol": f"S{i}", "headline": "h" * 1000} for i in range(5)],
    }
    out = shaping.feed_summary(body, 2)
    assert out["use_restriction"] == "May not be used to train."
    assert len(out["filings"]) == 2
    assert len(out["filings"][0]["headline"]) <= shaping.TEXT_LIMIT


def test_guidance_summary_limits_history_and_clips_evidence():
    body = {
        "symbol": "X",
        "source": "8-K",
        "current": [{"metric": "revenue", "evidence": "e" * 900}],
        "history": [{"metric": "revenue", "filed": str(i)} for i in range(10)],
    }
    out = shaping.guidance_summary(body, 3)
    assert len(out["history"]) == 3
    assert len(out["current"][0]["evidence"]) <= shaping.TEXT_LIMIT
