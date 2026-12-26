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


def test_a_bar_taken_before_the_close_is_never_stored_whenever_it_is_parsed():
    """CRDO, fetched 10:01 New York on 7 October and reparsed on the 8th: the
    morning bar (211.34) was stored as the day's close. The payload's own
    snapshot time decides, not the parse time."""
    from datetime import UTC, datetime

    def doc(snapshot_ny_hour):
        # 7 Oct 2026 is EDT (UTC-4).
        snap = int(datetime(2026, 10, 7, snapshot_ny_hour + 4, 1, tzinfo=UTC).timestamp())
        return {"chart": {"result": [{
            "meta": {"regularMarketTime": snap},
            "timestamp": [1791293400, 1791379800],          # 6 and 7 Oct, 09:30 NY
            "indicators": {"quote": [{"open": [213.0, 214.04], "high": [226.6, 217.13],
                                      "low": [209.61, 208.1], "close": [220.83, 211.34],
                                      "volume": [1, 1]}],
                           "adjclose": [{"adjclose": [220.83, 211.34]}]}}]}}

    later = datetime(2026, 10, 8, 23, 0, tzinfo=UTC)
    morning = parse_yahoo_json(doc(10), "CRDO", now=later)
    assert [r["dt"] for r in morning] == ["2026-10-06"]
    evening = parse_yahoo_json(doc(16), "CRDO", now=later)
    assert [r["dt"] for r in evening] == ["2026-10-06", "2026-10-07"]


def test_a_half_days_close_is_a_close():
    """24 December 2026 closed at 13:00 New York. BURL's payload, stamped 13:00:02
    with the session's end at 13:00:00, held the 215.74 close; it was dropped as
    a price from a session still trading, as were ~13,500 other symbols'."""
    from datetime import UTC, datetime

    def doc(snap):
        return {"chart": {"result": [{
            "meta": {"regularMarketTime": snap,
                     "currentTradingPeriod": {"regular": {"start": 1798122600, "end": 1798135200}}},
            "timestamp": [1798036200, 1798122600],          # 23 and 24 Dec, 09:30 NY
            "indicators": {"quote": [{"open": [1, 1], "high": [1, 1], "low": [1, 1],
                                      "close": [221.41, 215.74], "volume": [1, 1]}],
                           "adjclose": [{"adjclose": [221.41, 215.74]}]}}]}}

    later = datetime(2026, 12, 25, 4, 18, tzinfo=UTC)
    assert [r["dt"] for r in parse_yahoo_json(doc(1798135202), "BURL", now=later)] == ["2026-12-23", "2026-12-24"]
    assert [r["dt"] for r in parse_yahoo_json(doc(1798131600), "BURL", now=later)] == ["2026-12-23"], "at noon"


def test_an_index_symbol_keeps_its_caret():
    """^GSPC and ^VIX are stored under Yahoo's own names, caret included, so
    the market Fear & Greed can read them back by the symbol it asked for."""
    assert {r["symbol"] for r in parse(json.dumps(DOC), "^VIX")} == {"^VIX"}


def test_a_payload_whose_last_session_has_no_close_is_unsettled():
    """NVDA, fetched 01:57 UTC on 4 November 2026: Yahoo already stamped the
    3 November session and its 202.06 -> 206.69 move in `meta`, but the bar's
    close was still null. Stored as it was, the day had no close for NVDA or
    ~8,500 other symbols until the next evening's run."""
    from datetime import UTC, datetime

    from src.ingest.yahoo_eod import settled

    def doc(last_close):
        snap = int(datetime(2026, 11, 3, 21, 0, tzinfo=UTC).timestamp())   # 16:00 EST
        return json.dumps({"chart": {"result": [{
            "meta": {"regularMarketTime": snap, "regularMarketPrice": 206.69},
            "timestamp": [1793629800, 1793716200],                   # 2 and 3 Nov, 09:30 NY
            "indicators": {"quote": [{"open": [1, 1], "high": [1, 1], "low": [1, 1],
                                      "close": [202.06, last_close],
                                      "volume": [119272200, 90303192]}],
                           "adjclose": [{"adjclose": [202.06, last_close]}]}}]}})

    assert not settled(doc(None))
    assert settled(doc(206.69))


def test_a_payload_with_no_bars_counts_as_settled():
    """An unknown or delisted symbol has nothing to wait for; refetching it on
    every run would only spend the rate budget."""
    from src.ingest.yahoo_eod import settled

    assert settled('{"chart": {"result": []}}')
    assert settled("not json")
