"""Run a single scheduler job once, then exit — for cron / serverless / CI.

Complements scheduler.run_forever (the always-on loop). Uses DATABASE_URL when set
(pg-backed jobs + job_runs recording); without it, only the pg-less jobs
(ingest:crypto, ingest:fx) are available. Silver is written to DATA_DIR; the caller
(e.g. a GitHub Actions workflow) syncs it to object storage.

CLI:  python -m src.run_job ingest:crypto
"""
from __future__ import annotations

import os
import sys
from datetime import UTC, datetime

from src.runtime import default_runners, pg_recorder
from src.scheduler import run_jobs


def _ch_or_none():
    """ClickHouse client for the runner map, resolved on first use.

    Without this `load:all` and `compute:metrics` are absent from the runner map
    entirely, so the one-shot entrypoint can ingest but never move a row into the
    serving layer — the failure reads as "job not runnable here", which sounds
    like the job does not exist.
    """
    from src.runtime import lazy_ch_client

    return lazy_ch_client()


def run(job: str) -> int:
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    conn = None
    if os.environ.get("DATABASE_URL"):
        from src.db import pg

        conn = pg.connect()
    runners = default_runners(pg_conn=conn, ch_client=_ch_or_none())
    record = pg_recorder(conn) if conn is not None else (lambda *a: None)

    if job not in runners:
        print(f"job {job!r} not runnable here (have {sorted(runners)}); "
              "set DATABASE_URL for pg-backed jobs", file=sys.stderr)
        return 2
    ran = run_jobs([job], now, runners, record)
    print(f"ran: {ran}")
    return 0 if ran else 1


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: python -m src.run_job <job>")
    raise SystemExit(run(sys.argv[1]))
