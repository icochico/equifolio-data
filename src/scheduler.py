"""Cron core for the platform's ingest/load jobs.

The pure parts — `Schedule.matches`/`previous_fire`, `due`, `catch_up`, `tick` —
are unit-tested; `run_forever` wraps them in a once-a-minute loop and records
every run to `job_runs`. On startup it runs any job whose most recent scheduled
fire was missed (e.g. the box was rebooting), so a reboot never silently skips a
day. This is what the `scheduler` container executes. Times are UTC.

CLI:
    python -m src.scheduler --at 2026-07-15T22:30   # dry-run: print due jobs
    python -m src.scheduler                         # run the loop
"""
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

WEEKDAYS = frozenset({0, 1, 2, 3, 4})  # Mon..Fri (Monday=0)


@dataclass(frozen=True)
class Schedule:
    hour: int
    minute: int = 0
    weekdays: frozenset[int] | None = None  # None = every day
    # Interval mode: fire every `every_minutes` within [hour, until_hour) instead of
    # once at hour:minute. Used by the real-time poller (e.g. every 5 min, 11-01 UTC).
    every_minutes: int | None = None
    until_hour: int = 24

    def _day_ok(self, dt: datetime) -> bool:
        return self.weekdays is None or dt.weekday() in self.weekdays

    def matches(self, dt: datetime) -> bool:
        if not self._day_ok(dt):
            return False
        if self.every_minutes:
            return (self.hour <= dt.hour < self.until_hour
                    and dt.minute % self.every_minutes == 0)
        return dt.hour == self.hour and dt.minute == self.minute

    def previous_fire(self, now: datetime) -> datetime | None:
        """Most recent datetime <= now when this schedule would have fired."""
        if self.every_minutes:
            # Interval jobs are frequent; the most recent fire is minutes ago, so
            # catch-up is not meaningful for them.
            return None
        cand = now.replace(hour=self.hour, minute=self.minute, second=0, microsecond=0)
        if cand > now:
            cand -= timedelta(days=1)
        for _ in range(8):  # scan back to the most recent matching weekday
            if self._day_ok(cand):
                return cand
            cand -= timedelta(days=1)
        return None


# name -> when it runs. Ingests staggered before the load; weekly refreshes on Sun.
JOBS: dict[str, Schedule] = {
    "ingest:symbols": Schedule(hour=6, minute=0, weekdays=frozenset({6})),
    "ingest:edgar": Schedule(hour=3, minute=0),
    # Live EDGAR poller: every 5 min on weekdays, 11:00-01:00 UTC (covers the
    # 07:00-21:00 ET filing window) -> fundamentals minutes after a filing.
    "ingest:realtime": Schedule(hour=11, every_minutes=5, until_hour=24,
                                weekdays=WEEKDAYS),
    "ingest:form4": Schedule(hour=4, minute=0),
    "ingest:13f": Schedule(hour=5, minute=0),
    "ingest:activist": Schedule(hour=5, minute=30),
    "ingest:eod": Schedule(hour=22, minute=30, weekdays=WEEKDAYS),
    "ingest:crypto": Schedule(hour=2, minute=0),  # 24/7 market -> daily
    # Health check every 15 min, all day: catches a stalled poller or a failing job
    # within one SLA window instead of at the next nightly run.
    "ops:health": Schedule(hour=0, every_minutes=15, until_hour=24),
    "ingest:fx": Schedule(hour=16, minute=30, weekdays=WEEKDAYS),  # after ECB ~16:00 CET publish

    "load:all": Schedule(hour=7, minute=0),
    "compute:metrics": Schedule(hour=7, minute=30),  # after load -> materialize metric_values
    "bootstrap:cusip": Schedule(hour=7, minute=30, weekdays=frozenset({6})),
}

# A runner returns the number of rows it produced. A recorder persists the outcome.
Runner = Callable[[], int]
Recorder = Callable[[str, date, str, int | None, str | None], None]


def due(now: datetime, jobs: dict[str, Schedule] = JOBS) -> list[str]:
    return [name for name, sched in jobs.items() if sched.matches(now)]


def run_jobs(names: list[str], now: datetime, runners: dict[str, Runner],
             record: Recorder) -> list[str]:
    """Run the named jobs, recording each outcome. Unwired names are skipped."""
    ran: list[str] = []
    for name in names:
        run = runners.get(name)
        if run is None:
            continue
        try:
            rows = run()
            record(name, now.date(), "ok", rows, None)
        except Exception as exc:  # noqa: BLE001 - record and keep the loop alive
            record(name, now.date(), "error", None, str(exc))
        ran.append(name)
    return ran


def tick(now: datetime, runners: dict[str, Runner], record: Recorder,
         jobs: dict[str, Schedule] = JOBS) -> list[str]:
    """Run every job due at `now`, recording each outcome. Returns names run."""
    return run_jobs(due(now, jobs), now, runners, record)


def catch_up(now: datetime, last_success: dict[str, datetime | None],
             jobs: dict[str, Schedule] = JOBS,
             lookback: timedelta = timedelta(hours=24)) -> list[str]:
    """Jobs whose most recent scheduled fire (within `lookback`) has no successful
    run at/after it — i.e. missed because the process was down. `last_success` maps
    job -> last ok finish time (aware UTC) or None."""
    out: list[str] = []
    for name, sched in jobs.items():
        prev = sched.previous_fire(now)
        if prev is None or now - prev > lookback:
            continue
        ls = last_success.get(name)
        if ls is None or ls < prev:
            out.append(name)
    return out


def run_forever(runners: dict[str, Runner], record: Recorder,
                last_success: dict[str, datetime | None] | None = None) -> None:  # pragma: no cover
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    if last_success is not None:
        missed = catch_up(now, last_success)
        if missed:
            print(f"[scheduler] catch-up for missed jobs: {sorted(missed)}")
            run_jobs(missed, now, runners, record)
    seen: str | None = None
    while True:
        now = datetime.now(UTC).replace(second=0, microsecond=0)
        stamp = now.isoformat()
        if stamp != seen:  # one tick per wall-clock minute
            tick(now, runners, record)
            seen = stamp
        time.sleep(15)


if __name__ == "__main__":  # pragma: no cover
    import sys

    if "--at" in sys.argv:
        at = datetime.fromisoformat(sys.argv[sys.argv.index("--at") + 1])
        print(f"due at {at.isoformat()}: {due(at) or '(none)'}")
    else:
        from src.db import pg
        from src.runtime import default_runners, pg_recorder, unwired_jobs

        conn = pg.connect()
        # Connect to ClickHouse so load/compute run too; without it the pipeline
        # would ingest but never reach the serving layer. Optional so an
        # ingest-only deployment still starts.
        ch = None
        try:
            from src.cli import _ch_client

            ch = _ch_client()
            ch.query("SELECT 1")
        except Exception as exc:  # noqa: BLE001
            print(f"[scheduler] ClickHouse unavailable ({str(exc).splitlines()[0][:80]}); "
                  "load/compute jobs disabled")
            ch = None
        runners = default_runners(pg_conn=conn, ch_client=ch)
        unwired = unwired_jobs(runners)
        if unwired:
            print(f"[scheduler] scheduled but not yet wired (skipped): {unwired}")
        print(f"[scheduler] running; wired jobs: {sorted(runners)}")
        run_forever(runners, pg_recorder(conn), last_success=pg.last_success_map(conn))
