"""Container wiring: runner selection, delegation, recorder, unwired detection."""
from __future__ import annotations

from datetime import date

from src import runtime
from src.scheduler import JOBS


def test_form4_runner_prefers_accession_driven_then_falls_back(monkeypatch):
    calls = {}

    def fake_filings(filings, as_of=None):
        calls["filings"] = filings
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

    # discovery -> accession-driven path
    monkeypatch.setattr(runtime, "_ownership_filings",
                        lambda forms, as_of: [{"cik": "1", "accession": "a", "filed": "x"}])
    assert runtime._ingest_form4("2026-07-24") == 1
    assert calls["filings"][0]["accession"] == "a"
    calls.clear()

    # empty daily index -> seed fallback (per-CIK)
    monkeypatch.setattr(runtime, "_ownership_filings", lambda forms, as_of: [])
    assert runtime._ingest_form4("2026-07-25") == 2
    assert calls["ciks"] == runtime._DEFAULT_FORM4_CIKS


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


def test_default_runners_are_a_subset_of_scheduled_jobs():
    pg_only = runtime.default_runners(pg_conn=object())
    assert set(pg_only) == {"ingest:symbols", "ingest:edgar", "ingest:eod",
                            "ingest:realtime", "ingest:crypto", "ingest:fx",
                            "ingest:form4", "ingest:13f", "ingest:activist"}

    with_ch = runtime.default_runners(pg_conn=object(), ch_client=object())
    assert set(with_ch) == {"ingest:symbols", "ingest:edgar", "ingest:eod",
                            "ingest:realtime", "ingest:crypto", "ingest:fx",
                            "ingest:form4", "ingest:13f", "ingest:activist",
                            "load:all", "compute:metrics", "bootstrap:cusip"}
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
