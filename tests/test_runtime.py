"""Container wiring: runner selection, delegation, recorder, unwired detection."""
from __future__ import annotations

from datetime import date

from src import runtime
from src.scheduler import JOBS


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


def test_pg_recorder_forwards_to_record_job_run(monkeypatch):
    seen = {}
    monkeypatch.setattr("src.db.pg.record_job_run",
                        lambda conn, *a: seen.setdefault("args", a))
    runtime.pg_recorder(object())("ingest:edgar", date(2026, 7, 15), "ok", 10, None)
    assert seen["args"] == ("ingest:edgar", date(2026, 7, 15), "ok", 10, None)
