"""Container wiring: runner selection, delegation, recorder, unwired detection."""
from __future__ import annotations

from datetime import date

import pytest

from src import runtime
from src.scheduler import JOBS


def test_form4_runner_prefers_accession_driven_then_falls_back(monkeypatch):
    calls = {}

    def fake_filings(filings, as_of=None, done=None, aliases=None):
        calls["filings"] = filings
        if done is not None:
            done.extend(filings)
        return 1

    def fake_ciks(ciks, as_of=None):
        calls["ciks"] = ciks
        return 2

    monkeypatch.setattr("src.ingest.form4.ingest_insider_filings", fake_filings)
    monkeypatch.setattr("src.ingest.form4.ingest_insider", fake_ciks)

    # env override -> per-CIK path
    monkeypatch.setenv("FORM4_CIKS", "0000320193")
    assert runtime._ingest_form4("2026-07-24") == 2 and calls == {"ciks": ["0000320193"]}
    monkeypatch.delenv("FORM4_CIKS")
    calls.clear()

    # discovery -> accession-driven path over a lookback window, skipping
    # accessions already ingested and marking the new ones seen
    days = []

    def fake_between(start, end):
        days.append((start, end))
        return [{"cik": "1", "accession": "a", "filed": "x"},
                {"cik": "2", "accession": "old", "filed": "x"}]

    class FakeConn:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def commit(self): pass

    marked = []
    monkeypatch.setattr(runtime, "form4_filings_between", fake_between)
    monkeypatch.setattr("src.db.pg.connect", lambda: FakeConn())
    monkeypatch.setattr("src.db.pg.seen_among", lambda conn, accs: {"old"})
    monkeypatch.setattr("src.db.pg.all_symbols", lambda conn: [])
    monkeypatch.setattr("src.db.pg.mark_seen", lambda conn, fs: marked.extend(f["accession"] for f in fs))
    assert runtime._ingest_form4("2026-07-24") == 1
    assert [f["accession"] for f in calls["filings"]] == ["a"]
    assert marked == ["a"]
    from datetime import date
    assert days == [(date(2026, 7, 19), date(2026, 7, 24))], "five days back, not just the run date"


def test_ownership_filings_maps_and_caps(monkeypatch):
    monkeypatch.setenv("OWNERSHIP_MAX_FILERS", "2")
    monkeypatch.setattr("src.ingest.daily_index.filings_for", lambda d, forms: [
        {"cik": "1", "company": "A", "form": "4", "accession": "x", "date": "20260724"},
        {"cik": "2", "company": "B", "form": "4", "accession": "y", "date": "20260724"},
        {"cik": "3", "company": "C", "form": "4", "accession": "z", "date": "20260724"},
    ])
    out = runtime._ownership_filings({"4"}, "2026-07-24")
    assert len(out) == 2  # capped
    assert out[0] == {"cik": "1", "company": "A", "form": "4",
                      "accession": "x", "filed": "2026-07-24"}


def test_ownership_filings_count_filings_not_index_rows(monkeypatch):
    """The index lists a filing under each party to it, so a cap of 1,000 rows
    was about 500 filings: 1,069 of 16 November 2026's 1,597 were lost."""
    rows = [{"cik": party, "company": party, "form": "SCHEDULE 13G", "accession": acc, "date": "20261116"}
            for acc in ("x", "y", "z") for party in ("1", "2")]
    monkeypatch.setattr("src.ingest.daily_index.filings_for", lambda d, forms: rows)
    monkeypatch.setenv("OWNERSHIP_MAX_FILERS", "3")
    out = runtime._ownership_filings({"SCHEDULE 13G"}, "2026-11-16")
    assert [(f["accession"], f["cik"]) for f in out] == [("x", "1"), ("y", "1"), ("z", "1")]


def test_a_busy_day_fits_under_the_cap_and_a_cut_is_said(monkeypatch, capsys):
    monkeypatch.delenv("OWNERSHIP_MAX_FILERS", raising=False)
    monkeypatch.setattr("src.ingest.daily_index.filings_for", lambda d, forms: [
        {"cik": "1", "company": "A", "form": "4", "accession": str(i), "date": "20261116"}
        for i in range(5000)])
    assert len(runtime._ownership_filings({"4"}, "2026-11-16")) == 5000
    assert capsys.readouterr().out == ""
    monkeypatch.setenv("OWNERSHIP_MAX_FILERS", "10")
    assert len(runtime._ownership_filings({"4"}, "2026-11-16")) == 10
    assert "4990 of 5000 filings left out" in capsys.readouterr().out


@pytest.mark.parametrize("last_ok,start", [(date(2026, 12, 1), date(2026, 11, 28)),
                                           (date(2026, 11, 23), date(2026, 11, 22))])
def test_covers_and_revenue_breakdowns_are_read_back_to_the_last_successful_run(monkeypatch, last_ok, start):
    """Both read a fixed four days: after a longer gap the reports filed in it
    were read by no run."""
    from datetime import UTC, datetime

    seen = {}
    monkeypatch.setattr("src.db.pg.all_symbols", lambda conn: [])
    monkeypatch.setattr("src.db.pg.last_success_map", lambda conn: {
        job: datetime(last_ok.year, last_ok.month, last_ok.day, 4, 30, tzinfo=UTC)
        for job in ("ingest:class-shares", "ingest:revenue-breakdown")})
    monkeypatch.setattr("src.ingest.class_shares.reports_filed", lambda a, b: seen.update(covers=(a, b)) or [])
    monkeypatch.setattr("src.ingest.class_shares.ingest_class_shares", lambda *a, **k: 0)
    monkeypatch.setattr("src.ingest.revenue_breakdown.recent", lambda a, b: seen.update(revenue=(a, b)) or [])
    monkeypatch.setattr("src.ingest.revenue_breakdown.ingest", lambda *a, **k: 0)
    runners = runtime.default_runners(pg_conn=object(), as_of=lambda: "2026-12-02")
    runners["ingest:class-shares"]()
    runners["ingest:revenue-breakdown"]()
    assert seen == {"covers": (start, date(2026, 12, 2)), "revenue": (start, date(2026, 12, 2))}


def _realtime_env(monkeypatch, *, feed, changed=("AAPL",), latest=None):
    """Stub the realtime poller's collaborators; return the recorded calls."""
    rec = {"loaded": [], "materialize": []}
    monkeypatch.setenv("REALTIME_FORMS", "10-Q")
    monkeypatch.setattr("src.ingest.realtime.fetch_current", lambda form, count, start=0: feed if start == 0 else [])
    monkeypatch.setattr("src.db.pg.seen_among", lambda conn, accs: set())
    monkeypatch.setattr("src.db.pg.mark_seen", lambda conn, filings: len(filings))
    monkeypatch.setattr("src.db.pg.cusip_map", lambda conn: {})
    monkeypatch.setattr("src.db.pg.all_symbols",
                        lambda conn: [{"cik": 320193, "ticker": "AAPL"}])
    monkeypatch.setattr("src.ingest.edgar.ingest_fundamentals",
                        lambda syms, as_of, state=None, **kw: (
                            10, list(changed),
                            {"AAPL": "2026-07-31"} if latest is None else latest))
    monkeypatch.setattr("src.ingest.form4.ingest_insider_filings",
                        lambda filings, as_of=None, done=None, aliases=None: (done.extend(filings) if done is not None else None) or len(filings))
    monkeypatch.setattr("src.load.clickhouse.load",
                        lambda c, dataset, dt, **kw: rec["loaded"].append(dataset))
    monkeypatch.setattr("src.load.compute.materialize",
                        lambda c, as_of=None, symbols=None, **kw: rec["materialize"].append(symbols))
    return rec


def test_realtime_closes_loop_incrementally_for_fundamentals(monkeypatch):
    feed = [{"form": "10-Q", "company": "APPLE", "cik": "0000320193",
             "accession": "a-1", "filed": "2026-07-31", "updated": ""}]
    rec = _realtime_env(monkeypatch, feed=feed)

    n = runtime._ingest_realtime(object(), "2026-07-31", ch_client=object())

    assert n == 1
    assert rec["loaded"] == ["financials_std", "proforma_revenue"]  # fresh partitions loaded
    assert rec["materialize"] == [["AAPL"]]             # incremental: only the filer


def test_realtime_ownership_refreshes_only_ownership_metrics(monkeypatch):
    """The 5-minute poller must NEVER trigger a full rebuild: the full path
    truncates metric_values, so the serving table would be empty for the length of
    every rebuild (and stay empty if one failed)."""
    feed = [{"form": "4", "company": "COOK", "cik": "0001214156",
             "accession": "b-2", "filed": "2026-07-31", "updated": ""}]
    rec = {"loaded": [], "kwargs": []}
    monkeypatch.setenv("REALTIME_FORMS", "4")
    monkeypatch.setattr("src.ingest.realtime.fetch_current", lambda form, count, start=0: feed if start == 0 else [])
    monkeypatch.setattr("src.db.pg.seen_among", lambda conn, accs: set())
    monkeypatch.setattr("src.db.pg.mark_seen", lambda conn, filings: len(filings))
    monkeypatch.setattr("src.db.pg.cusip_map", lambda conn: {})
    monkeypatch.setattr("src.db.pg.all_symbols", lambda conn: [])
    monkeypatch.setattr("src.ingest.form4.ingest_insider_filings",
                        lambda filings, as_of=None, done=None, aliases=None: (done.extend(filings) if done is not None else None) or len(filings))
    monkeypatch.setattr("src.load.clickhouse.load",
                        lambda c, dataset, dt, **kw: rec["loaded"].append(dataset))

    def fake_mat(c, as_of=None, symbols=None, metrics=None, **kw):
        rec["kwargs"].append({"symbols": symbols, "metrics": metrics})
        return 1

    monkeypatch.setattr("src.load.compute.materialize", fake_mat)
    monkeypatch.setattr("src.load.compute.ownership_metric_ids",
                        lambda reg=None, datasets=None: ["insider_buy_sell_ratio"])

    runtime._ingest_realtime(object(), "2026-07-31", ch_client=object())

    assert rec["loaded"] == ["insider_transactions"]
    # scoped to ownership metric ids — never a full (symbols=None, metrics=None) pass
    assert rec["kwargs"] == [{"symbols": None, "metrics": ["insider_buy_sell_ratio"]}]
    assert not any(k["symbols"] is None and k["metrics"] is None for k in rec["kwargs"])


def test_realtime_without_clickhouse_only_ingests(monkeypatch):
    feed = [{"form": "10-Q", "company": "APPLE", "cik": "0000320193",
             "accession": "a-1", "filed": "2026-07-31", "updated": ""}]
    rec = _realtime_env(monkeypatch, feed=feed)

    assert runtime._ingest_realtime(object(), "2026-07-31", ch_client=None) == 1
    assert rec["loaded"] == [] and rec["materialize"] == []


def test_realtime_compute_failure_keeps_the_ingest_and_fails_the_run(monkeypatch):
    """The filings stay ingested and marked seen, but the run is recorded as an
    error: printing the failure and recording `ok` left the day's filers
    without metrics until the nightly run, with no trace in job_runs."""
    feed = [{"form": "10-Q", "company": "APPLE", "cik": "0000320193",
             "accession": "a-1", "filed": "2026-07-31", "updated": ""}]
    rec = _realtime_env(monkeypatch, feed=feed)
    marked = []
    monkeypatch.setattr("src.db.pg.mark_seen", lambda conn, filings: marked.extend(filings) or len(filings))
    monkeypatch.setattr("src.load.compute.materialize",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))

    with pytest.raises(RuntimeError, match="ingested 1 filing.*compute failed: boom"):
        runtime._ingest_realtime(object(), "2026-07-31", ch_client=object())
    assert [f["accession"] for f in marked] == ["a-1"]
    assert rec["loaded"], "the ingest was loaded before compute ran"


def test_default_runners_are_a_subset_of_scheduled_jobs():
    pg_only = runtime.default_runners(pg_conn=object())
    assert set(pg_only) == {"ingest:symbols", "ingest:edgar", "ingest:eod", "ingest:eod-settle",
                            "ingest:realtime", "ingest:crypto", "ingest:fx",
                            "ingest:form4", "ingest:ftd", "ingest:short-interest",
                            "derive:price-marks", "ingest:form4-bulk",
                            "ingest:narrative", "ingest:adr-ratios", "ingest:class-shares", "ingest:revenue-breakdown", "ingest:officer-photos", "ingest:splits", "ingest:guidance", "ingest:8k", "ingest:13f",
                            "ingest:13f-bulk", "ingest:nport", "ingest:activist", "ops:health",
                            "ops:archive-bronze", "ingest:iex-hist"}

    with_ch = runtime.default_runners(pg_conn=object(), ch_client=object())
    assert set(with_ch) == {"compute:investors", "ingest:officials", "ingest:investor-people", "ingest:symbols", "ingest:edgar", "ingest:eod", "ingest:eod-settle",
                            "ingest:realtime", "ingest:crypto", "ingest:fx",
                            "ingest:form4", "ingest:ftd", "ingest:short-interest",
                            "derive:price-marks", "ingest:form4-bulk",
                            "ingest:narrative", "ingest:adr-ratios", "ingest:class-shares", "ingest:revenue-breakdown", "ingest:officer-photos", "ingest:splits", "ingest:guidance", "ingest:8k", "ingest:13f",
                            "ingest:earnings-due", "ingest:earnings-bulk", "derive:business-peers", "derive:named-competitors", "ingest:policy", "derive:ticker-epochs", "derive:listings", "derive:prospectus-financials", "derive:segment-financials", "repair:13f-units",
                            "ingest:profiles", "ingest:profiles-all",
                            "ingest:company-guidance", "ingest:company-guidance-all", "ingest:deals",
                            "ingest:organic-growth", "ingest:organic-growth-all",
                            "news:filings", "news:filings-sweep",
                            "news:macro", "news:macro-calendar", "news:gdelt",
                            "ingest:treasury-curve", "ingest:h15", "ingest:census", "ingest:claims",
                            "ingest:macro-catchup",
                            "news:why", "news:why-premarket",
                            "ingest:13f-bulk", "ingest:nport", "ingest:activist",
                            "ops:health", "ops:archive-bronze", "load:all", "compute:metrics", "compute:price-analytics", "compute:ratings",
                            "audit:accuracy",
                            "ingest:earnings-flash", "ingest:earnings-sweep", "ingest:private-funds", "ingest:sixk-results",
                            "bootstrap:cusip", "backfill:ownership-symbols",
                            "ingest:iex-hist",
                            "compute:market-snapshot", "compute:market-fear-greed"}
    assert set(with_ch) <= set(JOBS)  # never schedule what we can't run

    # No database (CI / serverless): only the self-contained jobs are available.
    assert set(runtime.default_runners()) == {"ingest:crypto", "ingest:fx",
                                              "ingest:form4", "ingest:ftd",
                                              "ingest:short-interest",
                                              "derive:price-marks", "ingest:form4-bulk",
                                              "ingest:narrative", "ingest:adr-ratios", "ingest:class-shares", "ingest:revenue-breakdown", "ingest:officer-photos",
                                              "ingest:splits", "ingest:guidance", "ingest:8k",
                                              "ops:archive-bronze", "ingest:iex-hist"}


def test_unwired_reports_jobs_without_runners():
    # pg-only (no ClickHouse): the CH-dependent jobs are what's still unwired.
    unwired = runtime.unwired_jobs(runtime.default_runners(pg_conn=object()))
    assert "compute:metrics" in unwired and "load:all" in unwired
    assert "ingest:form4" not in unwired and "ingest:13f" not in unwired


def test_ingest_symbols_runner_delegates_to_fetch_and_upsert(monkeypatch):
    monkeypatch.setattr("src.ingest.symbols.fetch_symbols",
                        lambda: [{"ticker": "AAPL", "cik": 1, "name": "x", "exchange": "y"}])
    captured = {}

    def fake_upsert(conn, rows):
        captured["rows"] = rows
        return len(rows)

    monkeypatch.setattr("src.db.pg.upsert_symbols", fake_upsert)

    n = runtime.default_runners(pg_conn=object())["ingest:symbols"]()
    assert n == 1 and captured["rows"][0]["ticker"] == "AAPL"


def test_compute_metrics_full_first_then_incremental(monkeypatch):
    import types
    seen = {}

    def fake_materialize(client, symbols=None, metrics=None, produced=None, **kw):
        if metrics is None:  # the nightly valuation pass follows; see below
            seen["symbols"] = symbols
        elif produced is not None:
            produced.update(metrics)
        return 1

    monkeypatch.setattr("src.load.compute.materialize", fake_materialize)

    class _CH:
        def __init__(self, count, dirty):
            self.count, self.dirty = count, dirty

        def query(self, sql):
            rows = [(self.count,)] if "count()" in sql else [(s,) for s in self.dirty]
            return types.SimpleNamespace(result_rows=rows)

    runtime._compute_metrics(_CH(0, []))            # empty -> full rebuild
    assert seen["symbols"] is None

    runtime._compute_metrics(_CH(5000, ["AAPL", "MSFT"]))   # has data -> incremental
    assert seen["symbols"] == ["AAPL", "MSFT"]

    many = [f"S{i:05d}" for i in range(runtime.FULL_RUN_DIRTY_SYMBOLS + 1)]
    runtime._compute_metrics(_CH(5000, many))   # most of the universe -> full rebuild
    assert seen["symbols"] is None


def test_compute_metrics_merges_financials_std_before_reading_it(monkeypatch):
    """The metrics pivot reads financials_std without FINAL; a re-normalize
    leaves a fact's old and new versions under one key until a merge, and the
    pivot picked either: Lumentum's DSO read 19.8 days off a superseded $100M
    of receivables, against 45.5 off the $625.7M filed."""
    import types
    order = []
    monkeypatch.setattr("src.load.compute.materialize",
                        lambda client, symbols=None, **kw: order.append("materialize") or 1)
    monkeypatch.setattr("src.ingest.flash_results.release_fourth_quarters",
                        lambda ch: order.append("release") or 0)

    class _CH:
        def query(self, sql):
            return types.SimpleNamespace(result_rows=[(0,)])

        def command(self, sql):
            order.append(sql)

    runtime._compute_metrics(_CH())
    assert order == ["release", "OPTIMIZE TABLE financials_std FINAL "
                     "SETTINGS optimize_skip_merged_partitions = 1", "materialize"]


def test_pg_recorder_forwards_to_record_job_run(monkeypatch):
    seen = {}
    monkeypatch.setattr("src.db.pg.record_job_run",
                        lambda conn, *a: seen.setdefault("args", a))
    runtime.pg_recorder(object())("ingest:edgar", date(2026, 7, 15), "ok", 10, None)
    assert seen["args"] == ("ingest:edgar", date(2026, 7, 15), "ok", 10, None)


def test_load_all_looks_back_beyond_today():
    """`ingest:eod` writes after the US close; `load:all` runs at 07:00 the next
    morning and used to ask only for that morning's date — a partition that does
    not exist yet. The evening's file was never loaded by anyone, and `eod_bars`
    fell five days behind with the partition sitting on disk.
    """
    import inspect

    from src import runtime

    src = inspect.getsource(runtime._load_all)
    assert "LOAD_LOOKBACK_DAYS" in src, "a single date cannot self-heal a missed run"
    assert "timedelta" in src
    assert runtime.LOAD_LOOKBACK_DAYS >= 2


def test_eod_universe_always_prices_the_market_series(monkeypatch):
    """The market Fear & Greed reads ^GSPC, ^VIX, SPY and IEF. None of them is
    a registrant in the symbols master, so they must be added explicitly — and
    still be added when the fund list cannot be read."""
    monkeypatch.setattr("src.db.pg.all_symbols", lambda conn: [{"ticker": "AAPL"}])
    monkeypatch.setattr("src.ingest.symbols.fetch_exchange_listed", lambda: ["TSLL"])

    class _NoCH:
        def query(self, *_a, **_k):
            raise RuntimeError("down")

    out = runtime.eod_universe(object(), ch_client=_NoCH())
    assert set(runtime.MARKET_SERIES) <= set(out) and "AAPL" in out
    assert "TSLL" in out, "a listing SEC's files do not carry yet"


def test_eod_universe_survives_unreachable_exchange_directories(monkeypatch):
    monkeypatch.setattr("src.db.pg.all_symbols", lambda conn: [{"ticker": "AAPL"}])

    def down():
        raise OSError("unreachable")
    monkeypatch.setattr("src.ingest.symbols.fetch_exchange_listed", down)

    class _NoCH:
        def query(self, *_a, **_k):
            raise RuntimeError("down")

    assert "AAPL" in runtime.eod_universe(object(), ch_client=_NoCH())


def test_market_fear_greed_is_wired_with_clickhouse():
    assert "compute:market-fear-greed" in runtime.default_runners(ch_client=object())
    assert "compute:market-fear-greed" in JOBS


def test_a_market_fear_greed_run_that_misses_the_latest_session_fails(monkeypatch):
    """Rewriting the last two weeks without the newest session is a stale
    reading, and must not pass as a success."""
    import pytest
    from datetime import date

    monkeypatch.setattr("src.transform.market_fear_greed.build", lambda *_a, **_k: 9)
    monkeypatch.setattr("src.transform.market_fear_greed.latest_session", lambda _c: date(2026, 10, 21))
    monkeypatch.setattr("src.transform.market_fear_greed.latest_stored", lambda _c: date(2026, 10, 20))
    with pytest.raises(RuntimeError, match="2026-10-21"):
        runtime._compute_market_fear_greed(object())


def test_a_market_fear_greed_run_that_writes_nothing_fails(monkeypatch):
    """An empty run means no reading for the day; the health check must see it."""
    import pytest

    monkeypatch.setattr("src.transform.market_fear_greed.build", lambda *_a, **_k: 0)
    with pytest.raises(RuntimeError):
        runtime._compute_market_fear_greed(object())


def test_news_filings_runners_poll_the_live_feed_and_sweep_two_weeks(monkeypatch):
    from datetime import date, timedelta

    from src.news import filings
    calls = []
    monkeypatch.setattr(filings, "poll", lambda ch, now, **kw: calls.append(("poll", ch, now.tzinfo)) or 2)
    monkeypatch.setattr(filings, "run", lambda ch, since, **kw: calls.append(("run", ch, since, kw)) or 3)
    runners = runtime.default_runners(ch_client="CH")
    assert runners["news:filings"]() == 2
    assert runners["news:filings-sweep"]() == 3
    assert calls[0] == ("poll", "CH", None)                                  # naive UTC
    assert calls[1] == ("run", "CH", date.today() - timedelta(days=14), {})


def test_a_filing_companyfacts_does_not_carry_yet_is_retried(monkeypatch):
    """ServiceNow's Q3 10-Q was accepted at 21:12 UTC; the poll a minute later
    read companyfacts before the SEC had added it, marked it seen anyway, and
    the quarter waited for the 03:00 nightly. A filing counts as read only when
    the companyfacts read reaches its date."""
    feed = [{"form": "10-Q", "company": "APPLE", "cik": "0000320193",
             "accession": "a-1", "filed": "2026-10-28", "updated": ""}]
    marked = []
    _realtime_env(monkeypatch, feed=feed, latest={"AAPL": "2026-07-23"})
    monkeypatch.setattr("src.db.pg.mark_seen", lambda conn, filings: marked.extend(filings))

    assert runtime._ingest_realtime(object(), "2026-10-28", ch_client=object()) == 0
    assert marked == []


def test_a_filing_still_missing_a_day_later_is_left_to_the_nightly(monkeypatch):
    feed = [{"form": "10-Q", "company": "APPLE", "cik": "0000320193",
             "accession": "a-1", "filed": "2026-10-27", "updated": ""}]
    marked = []
    _realtime_env(monkeypatch, feed=feed, latest={"AAPL": "2026-07-23"})
    monkeypatch.setattr("src.db.pg.mark_seen", lambda conn, filings: marked.extend(filings))

    runtime._ingest_realtime(object(), "2026-10-28", ch_client=object())
    assert [f["accession"] for f in marked] == ["a-1"]


def test_the_market_snapshot_refreshes_the_valuation_metrics_at_its_close(monkeypatch):
    # The snapshot settles the day's IEX close; the valuation family is then
    # struck on it in place, not at the next morning's compute.
    calls = []
    monkeypatch.setattr("src.transform.market_snapshot.build", lambda ch, d: calls.append("build") or 7)
    monkeypatch.setattr("src.load.compute.valuation_metrics", lambda: ["market_cap", "pe_ratio"])
    monkeypatch.setattr("src.load.compute.materialize",
                        lambda ch, **kw: calls.append(("materialize", kw)) or 2)
    assert runtime._compute_market_snapshot(object()) == 7
    assert calls == ["build", ("materialize", {"metrics": ["market_cap", "pe_ratio"]})]


def test_a_valuation_refresh_that_fell_short_fails_the_job(monkeypatch):
    monkeypatch.setattr("src.transform.market_snapshot.build", lambda ch, d: 7)
    monkeypatch.setattr("src.load.compute.valuation_metrics", lambda: ["market_cap", "pe_ratio"])
    monkeypatch.setattr("src.load.compute.materialize", lambda ch, **kw: 1)
    with pytest.raises(RuntimeError, match="1 of 2"):
        runtime._compute_market_snapshot(object())


def test_realtime_skips_a_filing_postgres_has_seen_however_long_ago(monkeypatch):
    feed = [{"form": "10-Q", "company": "APPLE", "cik": "0000320193",
             "accession": "a-1", "filed": "2026-07-31", "updated": ""}]
    rec = _realtime_env(monkeypatch, feed=feed)
    monkeypatch.setattr("src.db.pg.seen_among", lambda conn, accs: {"a-1"} & set(accs))
    assert runtime._ingest_realtime(object(), "2026-07-31", ch_client=object()) == 0
    assert rec["loaded"] == []


def test_the_nightly_run_revalues_every_symbol(monkeypatch):
    """A symbol-scoped run values only its symbols (a21b408), so a symbol with
    no new filing kept the market cap of the last market snapshot: stale for
    days if that job failed. The nightly run refreshes the valuation family
    for the whole universe after the dirty symbols, with or without any."""
    import types

    from src.load import compute

    calls = []
    def fake(client, symbols=None, metrics=None, produced=None, **kw):
        calls.append((symbols, metrics))
        if metrics is not None and produced is not None:
            produced.update(metrics)
        return 1

    monkeypatch.setattr("src.load.compute.materialize", fake)
    monkeypatch.setattr("src.ingest.flash_results.release_fourth_quarters", lambda ch: 0)

    class _CH:
        def __init__(self, dirty):
            self.dirty = dirty

        def query(self, sql):
            rows = [(5000,)] if "count()" in sql else [(s,) for s in self.dirty]
            return types.SimpleNamespace(result_rows=rows)

        def command(self, sql):
            pass

    runtime._compute_metrics(_CH(["AAPL"]))
    assert calls == [(["AAPL"], None), (None, compute.valuation_metrics())]
    calls.clear()
    runtime._compute_metrics(_CH([]))
    assert calls == [(None, compute.valuation_metrics())], "a quiet night revalues too"


def test_a_short_nightly_valuation_refresh_fails_the_run_and_names_what_is_missing(monkeypatch):
    """Printed, a refresh that left a metric stale reached neither job_runs nor
    the accuracy audit. The dirty symbols' work is done first and kept."""
    import types

    import pytest

    from src.load import compute

    ids = compute.valuation_metrics()
    calls = []

    def fake(client, symbols=None, metrics=None, produced=None, **kw):
        calls.append(symbols or "valuation")
        if metrics is not None and produced is not None:
            produced.update(m for m in metrics if m != "pe_ratio")
        return len(metrics) - 1 if metrics else 7

    monkeypatch.setattr("src.load.compute.materialize", fake)
    monkeypatch.setattr("src.ingest.flash_results.release_fourth_quarters", lambda ch: 0)

    class _CH:
        def query(self, sql):
            rows = [(5000,)] if "count()" in sql else [("AAPL",)]
            return types.SimpleNamespace(result_rows=rows)

        def command(self, sql):
            pass

    assert "pe_ratio" in ids
    with pytest.raises(RuntimeError, match="pe_ratio"):
        runtime._compute_metrics(_CH())
    assert calls == [["AAPL"], "valuation"]


def test_a_window_reaches_back_to_the_last_successful_run():
    """Form 4, 13F, activist and load:all read a fixed few days back from the
    run date. The Mac slept from 23 to 27 November 2026; the 2 December runs
    read 27 November on, and the filings of 24 to 26 November (1,031 Form 4s,
    1.77M silver rows never loaded) were read by no run at all."""
    from datetime import UTC, date, datetime

    from src.runtime import catch_up_days

    today = date(2026, 12, 2)
    assert catch_up_days(5, datetime(2026, 11, 23, 20, 34, tzinfo=UTC), today) == 10
    assert catch_up_days(5, datetime(2026, 12, 1, 20, 0, tzinfo=UTC), today) == 5
    assert catch_up_days(5, None, today) == 5
    assert catch_up_days(5, datetime(2026, 1, 1, tzinfo=UTC), today, cap=45) == 45


def test_the_form4_window_starts_at_the_last_successful_run(monkeypatch):
    from datetime import UTC, date, datetime

    from src import runtime
    from src.db import pg

    seen = {}
    monkeypatch.setattr(runtime, "ingest_form4_window",
                        lambda start, end, as_of: seen.update(start=start) or 0)
    monkeypatch.setattr(pg, "last_success_map",
                        lambda conn: {"ingest:form4": datetime(2026, 11, 23, 20, 34, tzinfo=UTC)})
    runtime._ingest_form4("2026-12-02", pg_conn=object())
    assert seen["start"] == date(2026, 11, 22)


def test_load_all_reads_back_to_its_last_successful_run(monkeypatch):
    from datetime import UTC, datetime

    from src import runtime
    from src.db import pg
    from src.load import clickhouse, migrate

    dates = set()
    monkeypatch.setattr(migrate, "apply", lambda ch: None)
    monkeypatch.setattr(clickhouse, "load",
                        lambda ch, dataset, dt, skip_loaded=True: dates.add(dt) or 0)
    monkeypatch.setattr(pg, "last_success_map",
                        lambda conn: {"load:all": datetime(2026, 11, 23, 19, 32, tzinfo=UTC)})
    runtime._load_all(None, "2026-12-02", pg_conn=object())
    assert "2026-11-23" in dates and "2026-11-25" in dates


def test_load_all_loads_the_rest_then_fails_naming_what_did_not_load(monkeypatch):
    """A dataset that could not be loaded was printed and the run recorded ok:
    the job stayed green, its window kept moving on from the last success, and
    after seven days the rows it had skipped were never tried again."""
    from src import runtime
    from src.load import clickhouse, migrate

    loaded = []

    def load(ch, dataset, dt, skip_loaded=True):
        if dataset == "fx":
            raise RuntimeError("Code: 241. MEMORY_LIMIT_EXCEEDED\nstack")
        if dataset == "ftd":
            raise FileNotFoundError(dt)   # no file that day is not a failure
        loaded.append(dataset)
        return 2

    monkeypatch.setattr(migrate, "apply", lambda ch: None)
    monkeypatch.setattr(clickhouse, "load", load)
    monkeypatch.setattr(clickhouse, "DATASET_TABLE", {"eod": "a", "fx": "b", "ftd": "c", "crypto_ohlcv": "d"})
    with pytest.raises(RuntimeError) as e:
        runtime._load_all(None, "2026-12-02")
    assert loaded == ["eod"] * 7 + ["crypto_ohlcv"] * 7, "the others still load"
    assert "28 rows loaded" in str(e.value) and "fx" in str(e.value)
    assert "MEMORY_LIMIT_EXCEEDED" in str(e.value) and "2026-12-02" in str(e.value)
    assert "ftd" not in str(e.value) and "stack" not in str(e.value)


def test_the_weekly_eps_guidance_sweep_reads_through_the_release_cache(monkeypatch, tmp_path):
    """The Sunday sweep fetched eight releases per company uncached: about 25
    hours (11 December 2026), holding the lane's Monday prices, load and
    compute behind it. A filing never changes, so it reads the bronze text
    cache the revenue-guidance sweep keeps and fetches only what is new."""
    from src import runtime
    from src.ingest import eps_guidance

    seen = {}
    monkeypatch.setattr(eps_guidance, "ingest_guidance", lambda **kw: seen.update(kw) or 0)
    runtime._ingest_guidance("2026-12-13", data_dir=str(tmp_path))
    assert seen["cache_dir"] == tmp_path / "bronze" / "release_text"
    assert seen["as_of"] == "2026-12-13"
