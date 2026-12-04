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
    have = {"2026-10-07", "2026-10-08", "2026-10-09", "2026-10-12", "2026-10-13", "2026-10-15"}
    assert iex_hist.missing_sessions(date(2026, 10, 17), have) == ["2026-10-14", "2026-10-16"]
    assert iex_hist.missing_sessions(date(2026, 10, 17), have | {"2026-10-14", "2026-10-16"}) == []


def test_a_session_the_bucket_still_holds_after_a_week_is_fetched():
    # On 3 December 2026 the 25 November file was still in IEX's bucket, but
    # the seven-day window had already passed it, so it was never fetched.
    # Thanksgiving (the 26th) has no file and is asked for, cheaply, each day.
    have = {"2026-11-23", "2026-11-24", "2026-11-27", "2026-11-30", "2026-12-01", "2026-12-02"}
    assert iex_hist.missing_sessions(date(2026, 12, 3), have) == ["2026-11-25", "2026-11-26"]


def test_one_failing_day_does_not_stop_the_catch_up(monkeypatch):
    """A session IEX served badly raised out of the loop, so the sessions after
    it were not fetched until it succeeded."""
    import pytest

    from src import runtime
    from src.ingest import iex_hist

    tried = []

    def ingest_and_load(day, client=None):
        tried.append(day)
        if day == "2026-10-14":
            raise OSError("stream cut")
        return 10

    monkeypatch.setattr(iex_hist, "missing_sessions",
                        lambda today, have: ["2026-10-13", "2026-10-14", "2026-10-15"])
    monkeypatch.setattr(iex_hist, "ingested", lambda: set())
    monkeypatch.setattr(iex_hist, "ingest_and_load", ingest_and_load)
    monkeypatch.setattr(iex_hist, "load_unloaded", lambda today, **kw: 0)
    with pytest.raises(RuntimeError, match="2026-10-14"):
        runtime._ingest_iex_hist("2026-10-16")
    assert tried == ["2026-10-13", "2026-10-14", "2026-10-15"]


def test_a_day_written_but_not_loaded_is_loaded_on_the_next_run(tmp_path, monkeypatch):
    """Silver written, then the load failed: the day counts as ingested and
    is never fetched again, so its load has to be retried on its own."""
    import polars as pl

    from src.ingest import iex_hist
    from src.load import clickhouse

    for day, loaded in (("2026-10-13", True), ("2026-10-14", False)):
        p = tmp_path / "silver" / iex_hist.DATASET / f"dt={day}" / "data.parquet"
        p.parent.mkdir(parents=True)
        pl.DataFrame({"symbol": ["A"]}).write_parquet(p)
        if loaded:
            open(clickhouse.loaded_marker(str(p)), "w").close()
    calls = []
    monkeypatch.setattr(clickhouse, "load",
                        lambda client, ds, day, data_dir=None, **kw: calls.append((day, kw)) or 1)
    n = iex_hist.load_unloaded(date(2026, 10, 16), client=object(), data_dir=str(tmp_path))
    assert n == 1 and calls == [("2026-10-14", {"skip_loaded": True})]


class _Resp:
    def __init__(self, status, body=None, headers=None):
        self.status_code, self._body, self.headers = status, body, headers or {}

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            import httpx
            raise httpx.HTTPStatusError(str(self.status_code), request=None, response=None)


def test_a_forbidden_catalog_falls_back_to_the_stored_file(monkeypatch):
    """IEX's catalog has answered 403 since 14 November 2026 while the files it
    linked stay public, so no session after the 11th was fetched."""
    asked = []

    def get(url, headers=None, **kw):
        asked.append((url, headers))
        if "api/1.0/hist" in url:
            return _Resp(403)
        return _Resp(206, headers={"content-range": "bytes 0-0/23644266015"})

    monkeypatch.setattr(iex_hist.httpx, "get", get)
    files = iex_hist.list_files("2026-11-20")
    assert files == [{
        "feed": "TOPS", "version": "1.6", "protocol": "IEXTP1", "date": "20261120",
        "link": "https://storage.googleapis.com/iex/data/feeds/20261120/20261120_IEXTP1_TOPS1.6.pcap.gz",
        "size": 23644266015, "source": "direct",
    }]
    assert asked[1][1] == {"Range": "bytes=0-0"}


def test_no_stored_file_is_a_day_without_trading(monkeypatch):
    """The bucket cannot be listed, so a missing object answers 403, not 404:
    weekends, holidays, sessions not yet published and those past the week or
    so the bucket keeps all look alike."""
    import pytest
    for missing in (403, 404):
        monkeypatch.setattr(iex_hist.httpx, "get",
                            lambda url, headers=None, m=missing, **kw: _Resp(403 if "api/1.0" in url else m))
        assert iex_hist.list_files("2026-11-26") == []
    monkeypatch.setattr(iex_hist.httpx, "get",
                        lambda url, headers=None, **kw: _Resp(403 if "api/1.0" in url else 500))
    with pytest.raises(Exception):
        iex_hist.list_files("2026-11-26")


def test_the_catalog_is_still_read_while_it_answers(monkeypatch):
    listing = [{"feed": "TOPS", "link": "https://x/y.pcap.gz", "size": "5"}]
    monkeypatch.setattr(iex_hist.httpx, "get", lambda url, headers=None, **kw: _Resp(200, listing))
    assert iex_hist.list_files("2026-11-10") == listing


class _DroppingStream:
    """httpx.stream stand-in: serves `data` from the requested offset, `step`
    bytes at a time, and drops the connection after each piece."""
    calls = 0

    def __init__(self, data, step):
        self.data, self.step = data, step

    def __call__(self, method, url, headers=None, **kw):
        import httpx
        start = int(headers["Range"][6:-1]) if headers else 0
        data, step, outer = self.data, self.step, self
        outer.calls += 1

        class R:
            status_code = 206 if headers else 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def raise_for_status(self):
                pass

            def iter_bytes(self, chunk_size=None):
                piece = data[start:start + step]
                if piece:
                    yield piece
                if start + step < len(data):
                    raise httpx.RemoteProtocolError("peer closed connection")
        return R()


def test_a_download_that_keeps_moving_is_resumed_as_often_as_it_drops(monkeypatch, tmp_path):
    """On 25 November 2026 the bucket cut the stream every 10-30 MB; five
    resumes in all failed every 13-24 GB session while each one progressed."""
    data = b"x" * 90
    fake = _DroppingStream(data, 10)          # nine pieces, eight drops
    monkeypatch.setattr(iex_hist.httpx, "stream", fake)
    monkeypatch.setattr(iex_hist, "_bin", lambda: "cat")
    monkeypatch.setattr(iex_hist.time, "sleep", lambda s: None)
    monkeypatch.setenv("IEX_DOWNLOAD_DIR", str(tmp_path))
    assert iex_hist.stream_bars("https://x/f.pcap.gz", len(data)) == "x" * 90
    assert fake.calls == 9


def test_a_download_that_stops_moving_still_fails(monkeypatch, tmp_path):
    import httpx
    import pytest
    fake = _DroppingStream(b"x" * 90, 0)      # every attempt drops with nothing
    monkeypatch.setattr(iex_hist.httpx, "stream", fake)
    monkeypatch.setattr(iex_hist, "_bin", lambda: "cat")
    monkeypatch.setattr(iex_hist.time, "sleep", lambda s: None)
    monkeypatch.setenv("IEX_DOWNLOAD_DIR", str(tmp_path))
    with pytest.raises(httpx.RemoteProtocolError):
        iex_hist.stream_bars("https://x/f.pcap.gz", 90)
    assert fake.calls == iex_hist.RESUME_ATTEMPTS + 1


def test_a_stream_that_ends_short_without_moving_is_refused(monkeypatch, tmp_path):
    import pytest

    class Short:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def raise_for_status(self):
            pass

        def iter_bytes(self, chunk_size=None):
            return iter(())

    monkeypatch.setattr(iex_hist.httpx, "stream", lambda *a, **k: Short())
    monkeypatch.setattr(iex_hist, "_bin", lambda: "cat")
    monkeypatch.setattr(iex_hist.time, "sleep", lambda s: None)
    monkeypatch.setenv("IEX_DOWNLOAD_DIR", str(tmp_path))
    with pytest.raises(RuntimeError, match="incomplete"):
        iex_hist.stream_bars("https://x/f.pcap.gz", 90)


def test_a_download_left_by_an_earlier_run_is_resumed_and_then_removed(monkeypatch, tmp_path):
    """The bar builder reads more slowly than the bucket sends; streamed into
    it, the connection idled and was cut every few megabytes, and the eight
    megabytes in flight were lost each time. The file is fetched to disk first,
    resuming whatever an earlier run (a restart, a laptop asleep) left there."""
    data = b"abcdefghij" * 9
    monkeypatch.setenv("IEX_DOWNLOAD_DIR", str(tmp_path))
    part = iex_hist.download_path("https://x/feeds/20261119/f.pcap.gz")
    part.parent.mkdir(parents=True, exist_ok=True)
    part.write_bytes(data[:40])
    fake = _DroppingStream(data, 100)
    monkeypatch.setattr(iex_hist.httpx, "stream", fake)
    monkeypatch.setattr(iex_hist, "_bin", lambda: "cat")
    assert iex_hist.stream_bars("https://x/feeds/20261119/f.pcap.gz", len(data)) == data.decode()
    assert fake.calls == 1 and not part.exists()
