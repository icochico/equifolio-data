"""Yahoo EOD adapter: pure parse + the licensing gate."""
from __future__ import annotations

import json

from src.ingest.eod import PROVIDERS, get_provider, redistributable_providers
from src.ingest.yahoo_eod import build_url, parse, parse_yahoo_json

DOC = {
    "chart": {
        "result": [{
            "timestamp": [1735689600, 1735776000, 1735862400],
            "indicators": {
                "quote": [{
                    "open": [10.0, 11.0, None],
                    "high": [10.5, 11.5, None],
                    "low": [9.5, 10.5, None],
                    "close": [10.2, 11.2, None],
                    "volume": [1000, 2000, None],
                }],
                "adjclose": [{"adjclose": [9.9, 10.9, None]}],
            },
        }],
    },
}


def test_a_session_with_no_close_is_not_a_bar():
    """Yahoo pads its arrays with nulls for halts and partial days. Emitting a
    zero-close bar would corrupt every metric derived from it."""
    rows = parse_yahoo_json(DOC, "aapl")
    assert len(rows) == 2, "the null session is dropped, not zeroed"
    assert [r["dt"] for r in rows] == ["2025-01-01", "2025-01-02"]
    assert rows[0]["symbol"] == "AAPL"
    assert rows[0]["close"] == 10.2 and rows[0]["adj_close"] == 9.9


def test_missing_adjclose_falls_back_to_close():
    """adj_close must always be populated — absent means unadjusted, not null."""
    doc = json.loads(json.dumps(DOC))
    del doc["chart"]["result"][0]["indicators"]["adjclose"]
    rows = parse_yahoo_json(doc, "AAPL")
    assert rows[0]["adj_close"] == rows[0]["close"]


def test_an_unknown_symbol_yields_no_rows_rather_than_raising():
    assert parse_yahoo_json({"chart": {"result": None, "error": "not found"}}, "ZZZZ") == []
    assert parse_yahoo_json({}, "ZZZZ") == []
    assert parse("not json", "ZZZZ") == []


def test_ragged_arrays_do_not_index_out_of_range():
    # Yahoo occasionally returns a shorter volume/adjclose array than timestamps.
    doc = json.loads(json.dumps(DOC))
    doc["chart"]["result"][0]["indicators"]["quote"][0]["volume"] = [1000]
    rows = parse_yahoo_json(doc, "AAPL")
    assert rows[1]["volume"] == 0, "a missing volume is zero, not a crash"


def test_full_history_asks_for_an_explicit_daily_window():
    """`range=max` silently downsamples to ~quarterly bars, so the adapter must
    always request an explicit period window at interval=1d."""
    url = build_url("AAPL", "2026-08-14", full_history=True)
    assert "interval=1d" in url
    assert "range=" not in url, "range=max returns quarterly bars, not daily"
    assert "period1=" in url and "period2=" in url


def test_a_daily_run_still_asks_for_a_trailing_window():
    # A single-day request would leave a permanent hole across a market holiday.
    daily = build_url("AAPL", "2026-08-14", full_history=False)
    p1 = int(daily.split("period1=")[1].split("&")[0])
    p2 = int(daily.split("period2=")[1].split("&")[0])
    assert p2 - p1 >= 9 * 86400


def test_yahoo_is_registered_but_never_redistributable():
    """The whole point of the flag: this feed may serve us internally and must
    never back anything sold onward."""
    assert "yahoo" in PROVIDERS
    assert get_provider("yahoo").redistributable is False
    assert "yahoo" not in redistributable_providers()
