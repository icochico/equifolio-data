"""Container wiring: bind scheduler job names to real callables + a job_runs
recorder. Kept separate from `scheduler.py` so the scheduler core stays pure and
free of DB/network imports. The `scheduler` container's entrypoint builds the
clients, calls `default_runners`, and hands both to `scheduler.run_forever`.
"""
from __future__ import annotations

import os
from collections.abc import Callable
from datetime import UTC, date, datetime

import pyarrow.parquet as pq

from src.scheduler import JOBS, Recorder, Runner


def _today() -> str:
    return datetime.now(UTC).date().isoformat()


def pg_recorder(conn) -> Recorder:
    from src.db import pg

    def record(job: str, run_date: date, status: str,
               rows: int | None, message: str | None) -> None:
        pg.record_job_run(conn, job, run_date, status, rows, message)

    return record


# --- runners (each returns a row count) -------------------------------------

def _ingest_symbols(pg_conn) -> int:
    from src.db import pg
    from src.ingest.symbols import fetch_symbols

    return pg.upsert_symbols(pg_conn, fetch_symbols())


def _ingest_edgar(pg_conn, as_of: str) -> int:
    from src.db import pg
    from src.ingest.edgar import ingest_fundamentals

    symbols = pg.all_symbols(pg_conn)          # ticker + cik
    state = pg.ingest_state_map(pg_conn)       # last-filed watermark per symbol
    rows, changed, new_state = ingest_fundamentals(symbols, as_of, state)
    pg.set_ingest_state(pg_conn, list(new_state.items()))
    return rows


def _ingest_realtime(pg_conn, as_of: str, ch_client=None) -> int:
    """Poll EDGAR's live feed and ingest anything new since the last poll, then —
    when a ClickHouse client is available — load the fresh partitions and recompute
    metrics for just the affected symbols. That closes the loop: served metrics, not
    only raw filings, update minutes after a filing. Returns filings ingested."""
    from src.db import pg
    from src.ingest import realtime
    from src.ingest.activist import ingest_activist_filings
    from src.ingest.edgar import ingest_fundamentals
    from src.ingest.form4 import ingest_insider_filings
    from src.ingest.thirteenf import ingest_institutional_filings
    from src.load import clickhouse, compute

    forms = [f.strip() for f in os.environ.get(
        "REALTIME_FORMS", "10-Q,10-K,4,13F-HR,SC 13D").split(",") if f.strip()]
    count = int(os.environ.get("REALTIME_COUNT", "100"))

    filings: list[dict] = []
    for form in forms:
        filings += realtime.fetch_current(form, count)
    fresh = realtime.new_filings(filings, pg.seen_accessions(pg_conn))
    if not fresh:
        return 0

    buckets = realtime.route(fresh)
    cmap = pg.cusip_map(pg_conn)
    ingested: list[dict] = []
    datasets: list[str] = []          # silver partitions written this poll
    dirty: set[str] = set()           # symbols whose metrics must be recomputed

    if buckets["fundamentals"]:
        # companyfacts is full-history and keyed by CIK, so re-fetching the filer
        # picks up the just-filed period. Map CIK -> ticker where we know it.
        by_cik = {str(s["cik"]).zfill(10): s["ticker"] for s in pg.all_symbols(pg_conn)}
        syms = [{"cik": f["cik"], "ticker": by_cik.get(f["cik"], "")}
                for f in buckets["fundamentals"] if by_cik.get(f["cik"])]
        if syms:
            _, changed, _ = ingest_fundamentals(syms, as_of, state={})  # force refresh
            dirty.update(changed)
            datasets.append("financials_std")
        ingested += buckets["fundamentals"]

    for dataset, fn in (("insider_transactions", ingest_insider_filings),
                        ("institutional_holdings", ingest_institutional_filings),
                        ("activist_positions", ingest_activist_filings)):
        batch = buckets[dataset]
        if not batch:
            continue
        if dataset == "insider_transactions":
            fn(batch, as_of=as_of)
        else:
            fn(batch, cusip_map=cmap, as_of=as_of)
        datasets.append(dataset)
        ingested += batch

    pg.mark_seen(pg_conn, ingested)

    if ch_client is not None and datasets:
        for dataset in datasets:
            try:
                clickhouse.load(ch_client, dataset, as_of)
            except FileNotFoundError:
                continue
        # Ownership metrics are universe-wide as-of snapshots, so they can't be
        # refreshed per-symbol — but they must NOT trigger a full rebuild either:
        # this runs every 5 minutes, and the full path truncates metric_values,
        # leaving the serving table empty for the length of each rebuild. Refresh
        # just the ownership metric ids instead; fundamentals stay per-symbol.
        ownership_touched = any(d != "financials_std" for d in datasets)
        try:
            if ownership_touched:
                compute.materialize(ch_client, as_of=as_of,
                                    metrics=compute.ownership_metric_ids())
            if dirty:
                compute.materialize(ch_client, as_of=as_of, symbols=sorted(dirty))
        except Exception as exc:  # noqa: BLE001 - ingest already succeeded; don't lose it
            print(f"[realtime] compute failed: {str(exc).splitlines()[0][:120]}")

    return len(ingested)


def _ingest_eod(pg_conn, as_of: str) -> int:
    from src.db import pg
    from src.ingest.eod import EodScraper  # provider from EOD_PROVIDER env

    tickers = [s["ticker"] for s in pg.all_symbols(pg_conn)]
    silver = EodScraper(tickers).run(as_of)
    return pq.read_metadata(silver).num_rows


def _ingest_crypto(as_of: str) -> int:
    from src.ingest.crypto import DEFAULT_PAIRS, CryptoScraper

    pairs = [p.strip() for p in os.environ.get("CRYPTO_PAIRS", "").split(",") if p.strip()]
    silver = CryptoScraper(pairs or DEFAULT_PAIRS).run(as_of)
    return pq.read_metadata(silver).num_rows


def _ingest_fx(as_of: str) -> int:
    from src.ingest.fx import EcbFxScraper

    silver = EcbFxScraper().run(as_of)
    return pq.read_metadata(silver).num_rows


# Seed filers used only as a fallback when the EDGAR daily index is empty
# (weekend/holiday) or unreachable.
_DEFAULT_FORM4_CIKS = ["0000320193", "0000789019", "0001018724", "0001045810"]
_DEFAULT_13F_CIKS = ["0001067983", "0001350694", "0001649339", "0001336528"]
_DEFAULT_ACTIVIST_CIKS = ["0000921669", "0001091818", "0001541617", "0001336528"]


def _env_ciks(env_var: str) -> list[str]:
    return [c.strip() for c in os.environ.get(env_var, "").split(",") if c.strip()]


def _ownership_filings(forms: set[str], as_of: str) -> list[dict]:
    """Filings [{cik, company, form, accession, filed}] of `forms` from the EDGAR
    daily index for the run date, capped by OWNERSHIP_MAX_FILERS. Empty when the run
    date isn't parseable or it's a non-filing day (weekend/holiday)."""
    from datetime import date

    from src.ingest.daily_index import filings_for

    cap = int(os.environ.get("OWNERSHIP_MAX_FILERS", "1000"))
    try:
        d = date.fromisoformat(as_of)
    except ValueError:
        return []
    out = []
    for r in filings_for(d, forms):
        ymd = r["date"]
        out.append({"cik": r["cik"], "company": r["company"], "form": r["form"],
                    "accession": r["accession"], "filed": f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:8]}"})
        if len(out) >= cap:
            break
    return out


def _ingest_form4(as_of: str) -> int:
    from src.ingest.form4 import ingest_insider, ingest_insider_filings

    if override := _env_ciks("FORM4_CIKS"):
        return ingest_insider(override, as_of=as_of)
    filings = _ownership_filings({"4", "4/A"}, as_of)
    if filings:
        return ingest_insider_filings(filings, as_of=as_of)
    return ingest_insider(_DEFAULT_FORM4_CIKS, as_of=as_of)


def _ingest_13f(pg_conn, as_of: str) -> int:
    from src.db import pg
    from src.ingest.thirteenf import ingest_institutional, ingest_institutional_filings

    cmap = pg.cusip_map(pg_conn)
    if override := _env_ciks("THIRTEENF_CIKS"):
        return ingest_institutional(override, cusip_map=cmap, as_of=as_of)
    filings = _ownership_filings({"13F-HR", "13F-HR/A"}, as_of)
    if filings:
        return ingest_institutional_filings(filings, cusip_map=cmap, as_of=as_of)
    return ingest_institutional(_DEFAULT_13F_CIKS, cusip_map=cmap, as_of=as_of)


def _ingest_activist(pg_conn, as_of: str) -> int:
    from src.db import pg
    from src.ingest.activist import ingest_activist, ingest_activist_filings

    cmap = pg.cusip_map(pg_conn)
    if override := _env_ciks("ACTIVIST_CIKS"):
        return ingest_activist(override, cusip_map=cmap, as_of=as_of)
    filings = _ownership_filings({"SC 13D", "SC 13D/A", "SC 13G", "SC 13G/A"}, as_of)
    if filings:
        return ingest_activist_filings(filings, cusip_map=cmap, as_of=as_of)
    return ingest_activist(_DEFAULT_ACTIVIST_CIKS, cusip_map=cmap, as_of=as_of)


def _check_health(pg_conn) -> int:
    """Evaluate pipeline health and alert on state changes. Returns alerts sent."""
    from src.api import alerts
    from src.api.health import evaluate
    from src.db import pg
    from src.scheduler import JOBS

    report = evaluate(pg.job_status(pg_conn), pg.last_success_map(pg_conn),
                      expected=list(JOBS))
    return len(alerts.dispatch(report))


def _compute_metrics(ch_client) -> int:
    from src.load import compute

    def _scalar(sql):
        r = ch_client.query(sql).result_rows
        return r[0][0] if r else 0

    # first run (nothing materialized) -> full rebuild; otherwise recompute only
    # the symbols loaded in the last ~day (nightly incremental).
    if not _scalar("SELECT count() FROM metric_values"):
        return compute.materialize(ch_client)
    dirty = [r[0] for r in ch_client.query(
        "SELECT DISTINCT symbol FROM financials_std "
        "WHERE ingested_at >= now() - INTERVAL 25 HOUR AND symbol != ''").result_rows]
    if not dirty:
        return 0
    return compute.materialize(ch_client, symbols=dirty)


def _load_all(ch_client, as_of: str) -> int:
    from src.load import clickhouse, migrate

    migrate.apply(ch_client)
    total = 0
    for dataset in clickhouse.DATASET_TABLE:
        try:
            total += clickhouse.load(ch_client, dataset, as_of)
        except FileNotFoundError:
            continue  # nothing produced for this dataset/date
    return total


def _bootstrap_cusip(pg_conn, ch_client) -> int:
    from src.db import pg
    from src.transform.cusip import bootstrap

    res = ch_client.query(
        "SELECT DISTINCT cusip, issuer FROM institutional_holdings WHERE issuer != ''")
    holdings = [{"cusip": c, "issuer": i} for c, i in res.result_rows]
    mapped, _ = bootstrap(holdings, pg.all_symbols(pg_conn))
    return pg.upsert_cusip_map(pg_conn, mapped)


def default_runners(*, pg_conn=None, ch_client=None,
                    as_of: Callable[[], str] = _today) -> dict[str, Runner]:
    """Wire the jobs whose pipeline exists. crypto/fx need nothing; symbol/edgar/eod
    need Postgres; load/cusip need ClickHouse. Runners are included only when their
    dependency is supplied — so the pg-less (crypto/fx) subset works in CI/serverless."""
    runners: dict[str, Runner] = {
        "ingest:crypto": lambda: _ingest_crypto(as_of()),
        "ingest:fx": lambda: _ingest_fx(as_of()),
        "ingest:form4": lambda: _ingest_form4(as_of()),
    }
    if pg_conn is not None:
        runners["ingest:symbols"] = lambda: _ingest_symbols(pg_conn)
        runners["ingest:edgar"] = lambda: _ingest_edgar(pg_conn, as_of())
        runners["ingest:eod"] = lambda: _ingest_eod(pg_conn, as_of())
        # ch_client may be None (ingest-only); when present the poller also loads +
        # recomputes the affected symbols, so metrics update minutes after a filing.
        runners["ingest:realtime"] = lambda: _ingest_realtime(pg_conn, as_of(), ch_client)
        runners["ops:health"] = lambda: _check_health(pg_conn)
        runners["ingest:13f"] = lambda: _ingest_13f(pg_conn, as_of())
        runners["ingest:activist"] = lambda: _ingest_activist(pg_conn, as_of())
    if ch_client is not None:
        runners["load:all"] = lambda: _load_all(ch_client, as_of())
        runners["compute:metrics"] = lambda: _compute_metrics(ch_client)
        runners["bootstrap:cusip"] = lambda: _bootstrap_cusip(pg_conn, ch_client)
    return runners


def unwired_jobs(runners: dict[str, Runner], jobs: dict = JOBS) -> list[str]:
    """Scheduled jobs with no runner (sources not yet built) — logged at startup
    so the gap is visible rather than a silent no-op."""
    return sorted(set(jobs) - set(runners))
