"""IEX HIST daily bars: parsing, symbols, licensing."""
from __future__ import annotations

from datetime import date

from src.ingest import iex_hist

CSV = """symbol,open,high,low,close,volume,trades,close_ns,close_source
BRK.B,480.1000,482.0000,479.5000,481.2500,1200,40,1791403200000000000,round_lot
CRDO,214.0400,217.1300,208.1000,211.3400,90000,1500,1791403199000000000,round_lot
ZIEXT,10.0000,10.0000,10.0000,10.0000,100,1,1791403100000000000,official
"""


def test_bars_map_symbols_and_drop_test_securities():
    rows = iex_hist.parse_bars(CSV, "2026-10-07")
    assert [r["symbol"] for r in rows] == ["BRK-B", "CRDO"]
    crdo = rows[1]
    assert crdo["close"] == 211.34 and crdo["adj_close"] == 211.34
    assert crdo["source"] == "iex" and crdo["dt"] == "2026-10-07" and crdo["volume"] == 90000


def test_previous_session_skips_the_weekend():
    assert iex_hist.previous_session(date(2026, 10, 12)) == "2026-10-09"   # Monday -> Friday
    assert iex_hist.previous_session(date(2026, 10, 8)) == "2026-10-07"


def test_iex_is_registered_as_resellable_with_its_terms():
    from src.ingest import eod

    assert eod.PROVIDERS["iex"].redistributable
    assert "hist-data-terms" in eod.PROVIDERS["iex"].license
    assert "iex" in eod.redistributable_providers()


def test_iex_bars_load_into_a_table_of_their_own():
    """eod_bars is keyed (symbol, dt): an IEX bar there replaced the vendor bar."""
    from src.load import clickhouse

    assert clickhouse.DATASET_TABLE["eod_iex"] == "eod_bars_iex"


def test_the_nightly_job_is_scheduled():
    from src.scheduler import JOBS

    assert "ingest:iex-hist" in JOBS


def test_every_missed_session_of_the_week_is_fetched_oldest_first():
    # 14 October 2026 was skipped when the scheduler restarted on the 16th.
    have = {"2026-10-09", "2026-10-12", "2026-10-13", "2026-10-15"}
    assert iex_hist.missing_sessions(date(2026, 10, 17), have) == ["2026-10-14", "2026-10-16"]
    assert iex_hist.missing_sessions(date(2026, 10, 17), have | {"2026-10-14", "2026-10-16"}) == []
