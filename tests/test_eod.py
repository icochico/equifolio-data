"""Provider-agnostic EOD: registry, licensing gate, scraper drives any adapter."""
from __future__ import annotations

import pytest

from src.ingest.eod import (
    PROVIDERS,
    EodProvider,
    EodScraper,
    get_provider,
    redistributable_providers,
)


def test_registry_selection_and_unknown_provider():
    assert get_provider("tiingo").name == "tiingo"
    assert get_provider(None).name == "tiingo"  # default
    with pytest.raises(KeyError):
        get_provider("bogus")


def test_free_adapters_are_not_redistributable():
    # Dev feeds must be gated out of the paid tier until a licensed feed is added.
    assert PROVIDERS["tiingo"].redistributable is False
    assert PROVIDERS["stooq"].redistributable is False
    # The resellable prices: IEX's free historical feed (attribution required;
    # built by ingest/iex_hist.py, not a per-symbol adapter) and the prices
    # derived from filings.
    assert redistributable_providers() == ["iex", "sec_13f", "sec_ftd", "sec_nport"]
    assert {p for p in PROVIDERS if PROVIDERS[p].redistributable} == {"iex"}


def test_env_selects_provider(monkeypatch):
    monkeypatch.setenv("EOD_PROVIDER", "stooq")
    assert get_provider().name == "stooq"


def test_scraper_keeps_the_whole_fetched_window(tmp_path):
    """The fetch asks for a trailing window precisely so a missed session can be
    recovered; parse used to discard every bar but `as_of`, which defeated that
    one step later. The job then failed for 26 days, every one of those sessions
    was downloaded and thrown away, and eod_bars was left with a hole from
    2026-08-14 to 2026-09-09 that stopped the daily metrics dead.

    Re-inserting a day already held is free — eod_bars is a ReplacingMergeTree
    keyed on (symbol, dt).
    """
    pytest.importorskip("polars")
    import polars as pl

    fake = EodProvider(
        name="fake", redistributable=True, license="public domain",
        fetch_raw=lambda sym, date, full: f"RAW:{sym}",
        parse=lambda text, sym: [
            {"symbol": sym, "dt": "2026-07-14", "open": 1.0, "high": 2.0, "low": 1.0,
             "close": 1.5, "volume": 10, "adj_close": 1.5, "source": "fake"},
            {"symbol": sym, "dt": "2026-07-15", "open": 1.5, "high": 2.5, "low": 1.4,
             "close": 2.0, "volume": 20, "adj_close": 2.0, "source": "fake"},
        ],
        ext="txt",
    )
    silver = EodScraper(["AAPL"], provider=fake, data_dir=tmp_path).run("2026-07-15")

    # bronze written under the provider's name for provenance
    assert (tmp_path / "bronze" / "fake" / "eod" / "dt=2026-07-15" / "AAPL.txt").exists()
    df = pl.read_parquet(silver)
    assert df.height == 2, "both fetched sessions must survive, not just as_of"
    assert sorted(df["dt"].to_list()) == ["2026-07-14", "2026-07-15"]
    assert df["source"][0] == "fake"


def test_one_bad_symbol_does_not_end_the_run(tmp_path, monkeypatch):
    """A single raise used to abort all ~8,000 symbols, which is why
    `ingest:eod` never completed and eod_bars sat 26 days stale while every
    price-derived metric stayed empty."""
    from src.ingest import eod

    def flaky(symbol, date, full_history):
        if symbol == "BOOM":
            raise RuntimeError("HTTP Error 429: Too Many Requests")
        return '{"chart": {"result": []}}'

    provider = eod.EodProvider("t", False, "test", flaky, lambda t, s: [], ext="json")
    sc = eod.EodScraper(["AAA", "BOOM", "ZZZ"], provider=provider, data_dir=str(tmp_path))
    bdir = sc.fetch("2026-09-09")

    stored = sorted(p.stem for p in bdir.glob("*.json"))
    assert stored == ["AAA", "ZZZ"], "the good symbols must survive the bad one"


def test_a_rerun_resumes_instead_of_refetching(tmp_path):
    """Bronze is written per symbol, so an interrupted hour-long run should pick
    up where it stopped rather than re-spending the rate budget that stopped it."""
    from src.ingest import eod

    calls: list[str] = []

    def counting(symbol, date, full_history):
        calls.append(symbol)
        return '{"chart": {"result": []}}'

    provider = eod.EodProvider("t", False, "test", counting, lambda t, s: [], ext="json")
    sc = eod.EodScraper(["AAA", "BBB"], provider=provider, data_dir=str(tmp_path))
    sc.fetch("2026-09-09")
    assert calls == ["AAA", "BBB"]

    sc.fetch("2026-09-09")          # same date again
    assert calls == ["AAA", "BBB"], "already-stored symbols must not be refetched"


def test_a_total_failure_still_raises(tmp_path):
    """Isolating failures must not turn a real outage into a silent success."""
    import pytest

    from src.ingest import eod

    def always_fails(symbol, date, full_history):
        raise RuntimeError("connection refused")

    provider = eod.EodProvider("t", False, "test", always_fails, lambda t, s: [], ext="json")
    sc = eod.EodScraper(["AAA", "BBB"], provider=provider, data_dir=str(tmp_path))
    with pytest.raises(RuntimeError, match="got nothing"):
        sc.fetch("2026-09-09")


def test_a_rate_limit_backs_off_in_tens_of_seconds():
    """The generic ladder burns all three attempts in under five seconds, while
    Yahoo's 429 is still in force."""
    from src.ingest import yahoo_eod

    assert yahoo_eod._RATE_LIMIT_BACKOFF_SECONDS[0] >= 5.0
    assert yahoo_eod._RATE_LIMIT_BACKOFF_SECONDS[-1] >= 30.0
    assert list(yahoo_eod._RATE_LIMIT_BACKOFF_SECONDS) == sorted(
        yahoo_eod._RATE_LIMIT_BACKOFF_SECONDS
    ), "backoff must grow"


def test_a_bar_for_a_session_still_trading_is_not_a_close():
    from datetime import UTC, datetime
    from src.ingest.yahoo_eod import parse_yahoo_json
    mon = int(datetime(2026, 9, 28, 13, 30, tzinfo=UTC).timestamp())
    fri = int(datetime(2026, 9, 25, 13, 30, tzinfo=UTC).timestamp())
    doc = {"chart": {"result": [{"timestamp": [fri, mon], "indicators": {
        "quote": [{"open": [1, 2], "high": [1, 2], "low": [1, 2], "close": [1.0, 2.0],
                   "volume": [10, 20]}], "adjclose": [{"adjclose": [1.0, 2.0]}]}}]}}
    during = datetime(2026, 9, 28, 17, 0, tzinfo=UTC)      # 13:00 in New York
    after = datetime(2026, 9, 28, 21, 0, tzinfo=UTC)       # 17:00 in New York
    assert [r["dt"] for r in parse_yahoo_json(doc, "X", now=during)] == ["2026-09-25"]
    assert [r["dt"] for r in parse_yahoo_json(doc, "X", now=after)] == ["2026-09-25", "2026-09-28"]


def test_a_day_a_restart_interrupted_is_finished_later(tmp_path):
    """The scheduler restarted at 23:40 UTC on 2 November 2026, an hour into
    that evening's fetch. Its bronze was never parsed, and the next run wrote
    3 November instead, so 2 November had no bar for FN or ~9,000 others."""
    from src.ingest import eod

    provider = eod.EodProvider("t", False, "test", lambda s, d, f: "{}",
                               lambda t, s: [], ext="json")
    sc = eod.EodScraper(["AAA"], provider=provider, data_dir=str(tmp_path))
    sc.fetch("2026-11-02")                       # fetched, then the restart
    sc.fetch("2026-10-30")
    sc.silver_path("2026-10-30").parent.mkdir(parents=True)
    sc.silver_path("2026-10-30").write_bytes(b"x")   # a finished day
    sc.fetch("2026-10-01")                       # too old to chase

    assert sc.unfinished("2026-11-03") == ["2026-11-02"]
    assert sc.unfinished("2026-11-02") == [], "the day being run is not a leftover"


def test_a_rerun_refetches_a_symbol_whose_last_bar_had_not_settled(tmp_path, monkeypatch):
    """The 05:00 settle run reruns the evening's date, and the resume skipped
    every symbol already on disk, so a bar Yahoo had not closed yet was never
    fetched again: 3 November 2026 had a close for 5,143 of ~14,000 symbols
    after both runs. A stored payload the provider calls unsettled is fetched
    again; a settled one still is not."""
    from src.ingest import eod

    calls: list[str] = []

    def counting(symbol, date, full_history):
        calls.append(symbol)
        return "pending" if len(calls) <= 2 and symbol == "AAA" else "final"

    provider = eod.EodProvider("t", False, "test", counting, lambda t, s: [], ext="json",
                               settled=lambda text: text != "pending")
    sc = eod.EodScraper(["AAA", "BBB"], provider=provider, data_dir=str(tmp_path))
    import os
    from datetime import UTC, datetime

    evening = datetime(2026, 11, 4, 1, 57, tzinfo=UTC)          # the 3rd's evening run
    monkeypatch.setattr(eod, "_utcnow", lambda: evening)
    sc.fetch("2026-11-04")
    assert calls == ["AAA", "BBB"]
    for f in sc.bronze_dir("2026-11-04").iterdir():
        os.utime(f, (evening.timestamp(), evening.timestamp()))

    monkeypatch.setattr(eod, "_utcnow", lambda: datetime(2026, 11, 4, 5, 0, tzinfo=UTC))
    sc.fetch("2026-11-04")          # the settle run
    assert calls == ["AAA", "BBB", "AAA"], "only the unsettled payload is fetched again"
    assert (sc.bronze_dir("2026-11-04") / "AAA.json").read_text() == "final"


def test_a_failed_refetch_keeps_the_payload_already_stored(tmp_path):
    """Refetching an unsettled payload must not lose the bars it does have."""
    from src.ingest import eod

    def first_then_fail(symbol, date, full_history):
        if (tmp_path / "x").exists():
            raise OSError("rate limited")
        (tmp_path / "x").write_text("")
        return "pending"

    provider = eod.EodProvider("t", False, "test", first_then_fail, lambda t, s: [], ext="json",
                               settled=lambda text: False)
    sc = eod.EodScraper(["AAA"], provider=provider, data_dir=str(tmp_path))
    sc.fetch("2026-11-04")
    sc.fetch("2026-11-04")
    assert (sc.bronze_dir("2026-11-04") / "AAA.json").read_text() == "pending"


def test_a_payload_fetched_before_the_last_close_is_fetched_again(tmp_path, monkeypatch):
    """A run that starts after midnight UTC is dated the next day: 3 November
    2026's evening fetch ran at 00:22 UTC and wrote dt=2026-11-04, so the run
    on the evening of the 4th found every symbol present, settled on the 3rd,
    and would have fetched no 4 November bar at all. A payload taken before
    the latest session's close is not that session's."""
    import os
    from datetime import UTC, datetime

    from src.ingest import eod

    calls: list[str] = []

    def counting(symbol, date, full_history):
        calls.append(symbol)
        return "final"

    provider = eod.EodProvider("t", False, "test", counting, lambda t, s: [], ext="json",
                               settled=lambda text: True)
    sc = eod.EodScraper(["AAA"], provider=provider, data_dir=str(tmp_path))
    dest = sc.bronze_dir("2026-11-04") / "AAA.json"
    dest.parent.mkdir(parents=True)
    dest.write_text("final")
    fetched = datetime(2026, 11, 4, 1, 57, tzinfo=UTC).timestamp()       # the 3rd, 20:57 NY
    os.utime(dest, (fetched, fetched))

    monkeypatch.setattr(eod, "_utcnow", lambda: datetime(2026, 11, 4, 23, 0, tzinfo=UTC))
    sc.fetch("2026-11-04")                     # the 4th's evening run: its close has passed
    assert calls == ["AAA"]

    calls.clear()
    monkeypatch.setattr(eod, "_utcnow", lambda: datetime(2026, 11, 4, 15, 0, tzinfo=UTC))
    os.utime(dest, (fetched, fetched))
    sc.fetch("2026-11-04")                     # mid-session on the 4th: the 3rd's close is the latest
    assert calls == []


def test_the_latest_close_skips_the_weekend():
    from datetime import UTC, datetime

    from src.ingest import eod

    # Monday 9 Nov 2026, 10:00 New York: the latest close is Friday's.
    assert eod.latest_close(datetime(2026, 11, 9, 15, 0, tzinfo=UTC)) == datetime(2026, 11, 6, 21, 30, tzinfo=UTC)


def test_a_payload_fetched_hours_after_the_close_is_final(tmp_path, monkeypatch):
    """A bar Yahoo still has no close for hours after the session is one that
    never traded. On 5 November 2026 ~3,500 thin OTC symbols kept a null last
    close, the 05:00 settle run refetched every one, Yahoo rate-limited it, and
    the run held the scheduler until 16:00 UTC: no load, no metrics that day.
    Taken long enough after the close, a stored payload stands as it is."""
    import os
    from datetime import UTC, datetime

    from src.ingest import eod

    calls: list[str] = []

    def counting(symbol, date, full_history):
        calls.append(symbol)
        return "pending"

    provider = eod.EodProvider("t", False, "test", counting, lambda t, s: [], ext="json",
                               settled=lambda text: False)
    sc = eod.EodScraper(["EARLY", "LATE"], provider=provider, data_dir=str(tmp_path))
    bdir = sc.bronze_dir("2026-11-05")
    bdir.mkdir(parents=True)
    for sym, at in (("EARLY", datetime(2026, 11, 5, 1, 57, tzinfo=UTC)),    # 4.5 h after the close
                    ("LATE", datetime(2026, 11, 5, 4, 10, tzinfo=UTC))):    # 6.7 h after
        (bdir / f"{sym}.json").write_text("pending")
        os.utime(bdir / f"{sym}.json", (at.timestamp(), at.timestamp()))

    monkeypatch.setattr(eod, "_utcnow", lambda: datetime(2026, 11, 5, 5, 0, tzinfo=UTC))
    sc.fetch("2026-11-05")
    assert calls == ["EARLY"]


def test_a_rate_limited_run_stops_instead_of_holding_the_scheduler(tmp_path):
    """Every throttled symbol waits ~85 s in backoff; thousands of them held the
    one scheduler lane for eleven hours. A run whose fetches keep failing stops,
    keeping what it has, and the next run resumes from there."""
    from src.ingest import eod

    calls: list[str] = []

    def throttled(symbol, date, full_history):
        calls.append(symbol)
        if symbol == "AAA":
            return "{}"
        raise OSError("HTTP Error 429")

    provider = eod.EodProvider("t", False, "test", throttled, lambda t, s: [], ext="json")
    syms = ["AAA"] + [f"S{i:03d}" for i in range(200)]
    sc = eod.EodScraper(syms, provider=provider, data_dir=str(tmp_path))
    sc.fetch("2026-11-05")
    assert len(calls) == 1 + eod.MAX_CONSECUTIVE_FAILURES
