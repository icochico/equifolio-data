"""Cron core for the platform's ingest/load jobs.

The pure parts — `Schedule.matches`, `due`, `tick` — are unit-tested; `run_forever`
wraps them in a once-a-minute loop and records every run to `job_runs`. This is
what the `scheduler` container executes. Times are UTC.

CLI:
    python -m src.scheduler --at 2026-07-15T22:30   # dry-run: print due jobs
    python -m src.scheduler                         # run the loop
"""
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime

WEEKDAYS = frozenset({0, 1, 2, 3, 4})  # Mon..Fri (Monday=0)


@dataclass(frozen=True)
class Schedule:
    hour: int
    minute: int = 0
    weekdays: frozenset[int] | None = None  # None = every day

    def matches(self, dt: datetime) -> bool:
        return (
            dt.hour == self.hour
            and dt.minute == self.minute
            and (self.weekdays is None or dt.weekday() in self.weekdays)
        )


# name -> when it runs. Ingests staggered before the load; weekly refreshes on Sun.
JOBS: dict[str, Schedule] = {
    "ingest:symbols": Schedule(hour=6, minute=0, weekdays=frozenset({6})),
    "ingest:edgar": Schedule(hour=3, minute=0),
    "ingest:form4": Schedule(hour=4, minute=0),
    "ingest:13f": Schedule(hour=5, minute=0),
    "ingest:eod": Schedule(hour=22, minute=30, weekdays=WEEKDAYS),
    "ingest:crypto": Schedule(hour=2, minute=0),  # 24/7 market -> daily
    "ingest:fx": Schedule(hour=16, minute=30, weekdays=WEEKDAYS),  # after ECB ~16:00 CET publish

    "load:all": Schedule(hour=7, minute=0),
    "bootstrap:cusip": Schedule(hour=7, minute=30, weekdays=frozenset({6})),
}

# A runner returns the number of rows it produced. A recorder persists the outcome.
Runner = Callable[[], int]
Recorder = Callable[[str, date, str, int | None, str | None], None]


def due(now: datetime, jobs: dict[str, Schedule] = JOBS) -> list[str]:
    return [name for name, sched in jobs.items() if sched.matches(now)]


def tick(now: datetime, runners: dict[str, Runner], record: Recorder,
         jobs: dict[str, Schedule] = JOBS) -> list[str]:
    """Run every job due at `now`, recording each outcome. Returns names run."""
    ran: list[str] = []
    for name in due(now, jobs):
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


def run_forever(runners: dict[str, Runner], record: Recorder) -> None:  # pragma: no cover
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
        runners = default_runners(pg_conn=conn)  # ch_client wired when serving layer is up
        unwired = unwired_jobs(runners)
        if unwired:
            print(f"[scheduler] scheduled but not yet wired (skipped): {unwired}")
        print(f"[scheduler] running; wired jobs: {sorted(runners)}")
        run_forever(runners, pg_recorder(conn))
