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


# Seed Form 4 issuers — override with FORM4_CIKS. (At scale, drive from the EDGAR
# daily index / the active universe instead of a fixed watchlist.)
_DEFAULT_FORM4_CIKS = ["0000320193", "0000789019", "0001018724", "0001045810"]


def _ingest_form4(as_of: str) -> int:
    from src.ingest.form4 import ingest_insider

    ciks = [c.strip() for c in os.environ.get("FORM4_CIKS", "").split(",") if c.strip()]
    return ingest_insider(ciks or _DEFAULT_FORM4_CIKS, as_of=as_of)


# Seed 13F managers (well-known filers) — override with THIRTEENF_CIKS.
_DEFAULT_13F_CIKS = ["0001067983", "0001350694", "0001649339", "0001336528"]


def _ingest_13f(pg_conn, as_of: str) -> int:
    from src.db import pg
    from src.ingest.thirteenf import ingest_institutional

    ciks = [c.strip() for c in os.environ.get("THIRTEENF_CIKS", "").split(",") if c.strip()]
    return ingest_institutional(ciks or _DEFAULT_13F_CIKS,
                                cusip_map=pg.cusip_map(pg_conn), as_of=as_of)


# Seed activist filers (well-known 13D/G filers) — override with ACTIVIST_CIKS.
_DEFAULT_ACTIVIST_CIKS = ["0000921669", "0001091818", "0001541617", "0001336528"]


def _ingest_activist(pg_conn, as_of: str) -> int:
    from src.db import pg
    from src.ingest.activist import ingest_activist

    ciks = [c.strip() for c in os.environ.get("ACTIVIST_CIKS", "").split(",") if c.strip()]
    return ingest_activist(ciks or _DEFAULT_ACTIVIST_CIKS,
                           cusip_map=pg.cusip_map(pg_conn), as_of=as_of)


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
