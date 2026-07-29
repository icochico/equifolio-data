"""Container wiring: runner selection, delegation, recorder, unwired detection."""
from __future__ import annotations

from datetime import date

from src import runtime
from src.scheduler import JOBS


def test_ownership_ciks_override_discovery_and_seed_fallback(monkeypatch):
    seed = ["0000000001"]

    # explicit env override wins outright
    monkeypatch.setenv("FORM4_CIKS", "0000320193, 0000789019")
    assert runtime._ownership_ciks("FORM4_CIKS", {"4"}, "2026-07-24", seed) == \
        ["0000320193", "0000789019"]
    monkeypatch.delenv("FORM4_CIKS")

    # otherwise discover from the daily index for the run date
    monkeypatch.setattr("src.ingest.daily_index.ciks_for",
                        lambda d, forms, limit=None: ["0001111111", "0002222222"])
    assert runtime._ownership_ciks("FORM4_CIKS", {"4"}, "2026-07-24", seed) == \
        ["0001111111", "0002222222"]

    # empty index (weekend/holiday) -> fall back to the seed list
    monkeypatch.setattr("src.ingest.daily_index.ciks_for", lambda d, forms, limit=None: [])
    assert runtime._ownership_ciks("FORM4_CIKS", {"4"}, "2026-07-25", seed) == seed


def test_default_runners_are_a_subset_of_scheduled_jobs():
    pg_only = runtime.default_runners(pg_conn=object())
    assert set(pg_only) == {"ingest:symbols", "ingest:edgar", "ingest:eod",
                            "ingest:crypto", "ingest:fx", "ingest:form4", "ingest:13f",
                            "ingest:activist"}

    with_ch = runtime.default_runners(pg_conn=object(), ch_client=object())
    assert set(with_ch) == {"ingest:symbols", "ingest:edgar", "ingest:eod",
                            "ingest:crypto", "ingest:fx", "ingest:form4", "ingest:13f",
                            "ingest:activist", "load:all", "compute:metrics",
                            "bootstrap:cusip"}
    assert set(with_ch) <= set(JOBS)  # never schedule what we can't run

    # No database (CI / serverless): only the self-contained jobs are available.
    assert set(runtime.default_runners()) == {"ingest:crypto", "ingest:fx", "ingest:form4"}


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

    def fake_materialize(client, symbols=None, **kw):
        seen["symbols"] = symbols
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


def test_pg_recorder_forwards_to_record_job_run(monkeypatch):
    seen = {}
    monkeypatch.setattr("src.db.pg.record_job_run",
                        lambda conn, *a: seen.setdefault("args", a))
    runtime.pg_recorder(object())("ingest:edgar", date(2026, 7, 15), "ok", 10, None)
    assert seen["args"] == ("ingest:edgar", date(2026, 7, 15), "ok", 10, None)
