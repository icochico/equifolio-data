"""Thin Postgres access for operational data (symbols, cusip_map, job_runs).

Keeps SQL in one place; psycopg is imported lazily in `connect` so the module
stays import-light and the query fns are unit-testable with a fake connection.
Every fn takes an open connection and commits its own unit of work.
"""
from __future__ import annotations

import os
from datetime import date


def connect(dsn: str | None = None):  # pragma: no cover - needs a live server
    import psycopg

    return psycopg.connect(dsn or os.environ["DATABASE_URL"])


def record_job_run(conn, job: str, run_date: date, status: str,
                   rows: int | None, message: str | None) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO job_runs (job, run_date, status, rows, message, finished_at) "
            "VALUES (%s, %s, %s, %s, %s, now())",
            (job, run_date, status, rows, message),
        )
    conn.commit()


def upsert_symbols(conn, rows: list[dict]) -> int:
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO symbols (ticker, cik, name, exchange, updated_at) "
            "VALUES (%s, %s, %s, %s, now()) "
            "ON CONFLICT (ticker) DO UPDATE SET "
            "cik = EXCLUDED.cik, name = EXCLUDED.name, "
            "exchange = EXCLUDED.exchange, updated_at = now()",
            [(r["ticker"], r["cik"], r["name"], r["exchange"]) for r in rows],
        )
    conn.commit()
    return len(rows)


def upsert_cusip_map(conn, rows: list[dict]) -> int:
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO cusip_map (cusip, ticker, issuer, source, confidence, updated_at) "
            "VALUES (%s, %s, %s, %s, %s, now()) "
            "ON CONFLICT (cusip) DO UPDATE SET "
            "ticker = EXCLUDED.ticker, issuer = EXCLUDED.issuer, "
            "source = EXCLUDED.source, confidence = EXCLUDED.confidence, updated_at = now()",
            [(r["cusip"], r["ticker"], r.get("issuer"),
              r.get("source", "name_match"), r.get("confidence", 0.8)) for r in rows],
        )
    conn.commit()
    return len(rows)


def active_ciks(conn) -> list[int]:
    with conn.cursor() as cur:
        cur.execute("SELECT DISTINCT cik FROM symbols ORDER BY cik")
        return [r[0] for r in cur.fetchall()]


def all_symbols(conn) -> list[dict]:
    with conn.cursor() as cur:
        cur.execute("SELECT ticker, cik, name FROM symbols")
        return [{"ticker": t, "cik": c, "name": n} for t, c, n in cur.fetchall()]


def ingest_state_map(conn) -> dict[str, str]:
    """symbol -> latest filing date already ingested (ISO string)."""
    with conn.cursor() as cur:
        cur.execute("SELECT symbol, last_filed FROM ingest_state")
        return {sym: str(f) for sym, f in cur.fetchall() if f is not None}


def set_ingest_state(conn, rows: list[tuple[str, str]]) -> None:
    """Upsert (symbol, last_filed) watermarks."""
    if not rows:
        return
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO ingest_state (symbol, last_filed, updated_at) "
            "VALUES (%s, %s, now()) ON CONFLICT (symbol) DO UPDATE SET "
            "last_filed = EXCLUDED.last_filed, updated_at = now()",
            rows,
        )
    conn.commit()


def seen_accessions(conn, limit: int = 5000) -> set[str]:
    """Recently-ingested accessions, for the real-time poller's dedup watermark."""
    with conn.cursor() as cur:
        cur.execute("SELECT accession FROM seen_filings "
                    "ORDER BY ingested_at DESC LIMIT %s", (limit,))
        return {r[0] for r in cur.fetchall()}


def seen_among(conn, accessions: list[str]) -> set[str]:
    """Which of `accessions` have already been ingested."""
    if not accessions:
        return set()
    with conn.cursor() as cur:
        cur.execute("SELECT accession FROM seen_filings WHERE accession = ANY(%s)", (list(accessions),))
        return {r[0] for r in cur.fetchall()}


def mark_seen(conn, filings: list[dict]) -> int:
    """Record accessions as ingested (idempotent)."""
    if not filings:
        return 0
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO seen_filings (accession, form, cik, filed) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (accession) DO NOTHING",
            [(f["accession"], f.get("form"), f.get("cik"), f.get("filed") or None)
             for f in filings],
        )
    conn.commit()
    return len(filings)


def cusip_map(conn) -> dict[str, str]:
    """cusip -> ticker, for resolving 13F holdings to symbols."""
    with conn.cursor() as cur:
        cur.execute("SELECT cusip, ticker FROM cusip_map")
        return {c: t for c, t in cur.fetchall()}


def last_success_map(conn) -> dict[str, object]:
    """job -> last successful finish time (for the scheduler's reboot catch-up)."""
    with conn.cursor() as cur:
        cur.execute("SELECT job, max(finished_at) FROM job_runs "
                    "WHERE status = 'ok' GROUP BY job")
        return {job: ts for job, ts in cur.fetchall()}


def job_status(conn) -> list[dict]:
    """Latest run per job (for the ops status endpoint)."""
    with conn.cursor() as cur:
        cur.execute("SELECT DISTINCT ON (job) job, status, rows, finished_at, message "
                    "FROM job_runs ORDER BY job, finished_at DESC NULLS LAST")
        return [{"job": j, "last_status": s, "last_rows": r,
                 "last_finished": str(f) if f else None, "message": m}
                for j, s, r, f, m in cur.fetchall()]


def recent_runs(conn, limit: int = 50) -> list[dict]:
    """Most recent job runs across all jobs, newest first."""
    with conn.cursor() as cur:
        cur.execute("SELECT job, run_date, status, rows, message, started_at, finished_at "
                    "FROM job_runs ORDER BY started_at DESC LIMIT %s", (limit,))
        return [{"job": j, "run_date": str(rd), "status": s, "rows": r, "message": m,
                 "started_at": str(st), "finished_at": str(f) if f else None}
                for j, rd, s, r, m, st, f in cur.fetchall()]
