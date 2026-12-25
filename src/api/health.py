"""Pipeline health: evaluate each job against a freshness SLA and surface failures.

The nightly jobs and the 5-minute real-time poller have very different
expectations, so a single staleness threshold is meaningless. Each job gets a
max-age budget; a job is:

  ok       last run succeeded and is within its budget
  stale    last success is older than the budget (silently stopped / falling behind)
  failing  the most recent run errored
  unknown  never run

`evaluate` is pure (takes already-fetched job rows) so it is fully testable; the
route supplies them and the alerter consumes the result.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from src.scheduler import JOBS

# job -> max acceptable age of its last SUCCESS, in minutes.
# The real-time poller runs every 5 min, so 30 min of silence is a real incident;
# nightly jobs get a day-plus of slack. Weekly jobs get 8 days.
SLA_MINUTES: dict[str, int] = {
    "ingest:realtime": 30,
    "ingest:edgar": 36 * 60,
    "ingest:eod": 36 * 60,
    "ingest:crypto": 36 * 60,
    "ingest:fx": 96 * 60,          # weekdays only; a long weekend is fine
    "ingest:form4": 36 * 60,
    "ingest:13f": 36 * 60,
    "ingest:activist": 36 * 60,
    "load:all": 36 * 60,
    "compute:metrics": 36 * 60,
    # Tuesday to Saturday: Saturday's run to Tuesday's is 72 hours.
    "compute:market-fear-greed": 96 * 60,
    "news:filings-sweep": 36 * 60,
    "news:macro-calendar": 36 * 60,
    # Weekdays only (Friday evening to Monday midday is ~63h); a day with no releases is normal.
    "news:filings": 96 * 60,
    "news:macro": 96 * 60,
    "ingest:treasury-curve": 96 * 60,   # weekdays only
    "ingest:h15": 96 * 60,
    "ingest:claims": 9 * 24 * 60,       # weekly
    "news:gdelt": 3 * 60,   # every 15 minutes, every day
    # Tuesday to Saturday (Saturday's run to Tuesday's is 72h), and Monday to Friday.
    "news:why": 96 * 60,
    "news:why-premarket": 96 * 60,
    "ingest:symbols": 8 * 24 * 60,   # weekly
    "bootstrap:cusip": 8 * 24 * 60,  # weekly
}
DEFAULT_SLA_MINUTES = 36 * 60

#: How long after it falls due a run may take to finish: the sequential lanes
#: queue behind jobs of hours.
RUN_SLACK_MINUTES = 24 * 60


def budget_minutes(job: str, now: datetime) -> int:
    """How old a job's last success may be: what SLA_MINUTES says, or the time
    since the fire before its latest one, plus slack. A flat 36 hours called
    every Sunday job stale five days a week, and jobs that had really stopped
    were lost among thirty that had not."""
    if job in SLA_MINUTES:
        return SLA_MINUTES[job]
    sched = JOBS.get(job)
    last = sched.previous_fire(now) if sched else None
    if last is None:
        return DEFAULT_SLA_MINUTES
    # Up to the slack after it fires, the run before it is still the newest due.
    if (now - last).total_seconds() / 60 < RUN_SLACK_MINUTES:
        last = sched.previous_fire(last - timedelta(minutes=1)) or last
    return max(DEFAULT_SLA_MINUTES, int((now - last).total_seconds() // 60) + 1)


_SEVERITY = {"failing": 3, "stale": 2, "unknown": 1, "ok": 0}


def _age_minutes(ts, now: datetime) -> float | None:
    if ts is None:
        return None
    if isinstance(ts, str):
        try:
            ts = datetime.fromisoformat(ts)
        except ValueError:
            return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    return (now - ts).total_seconds() / 60.0


def evaluate(job_rows: list[dict], last_success: dict, now: datetime | None = None,
             slas: dict[str, int] | None = None, expected: list[str] | None = None) -> dict:
    """job_rows: [{job, last_status, last_rows, last_finished, message}] (latest run
    per job). last_success: {job: datetime of last ok}. `expected` names jobs that
    SHOULD have run: history of any other job (a retired name) is ignored, and any with
    no history is reported 'unknown' rather than silently omitted, so a scheduler that never started doesn't look healthy.
    Returns a health report."""
    now = now or datetime.now(UTC)
    checks: list[dict] = []

    if expected is not None:
        # History of jobs no longer scheduled (retired names stay in job_runs) is not a problem.
        want = set(expected)
        job_rows = [r for r in job_rows if r["job"] in want]
    seen = {r["job"] for r in job_rows}
    rows = list(job_rows) + [{"job": j, "last_status": None, "last_rows": None,
                              "last_finished": None, "message": None}
                             for j in (expected or []) if j not in seen]

    for row in rows:
        job = row["job"]
        budget = slas.get(job, DEFAULT_SLA_MINUTES) if slas else budget_minutes(job, now)
        age = _age_minutes(last_success.get(job), now)

        if age is None:
            state, detail = "unknown", "no successful run recorded"
        elif row.get("last_status") == "error":
            state, detail = "failing", (row.get("message") or "last run errored")
        elif age > budget:
            state, detail = "stale", f"last success {age:.0f}m ago (budget {budget}m)"
        else:
            state, detail = "ok", None

        checks.append({
            "job": job, "state": state, "detail": detail,
            "age_minutes": (round(age, 1) if age is not None else None),
            "sla_minutes": budget, "last_status": row.get("last_status"),
            "last_rows": row.get("last_rows"),
        })

    checks.sort(key=lambda c: (-_SEVERITY[c["state"]], c["job"]))
    counts: dict[str, int] = {}
    for c in checks:
        counts[c["state"]] = counts.get(c["state"], 0) + 1
    problems = [c for c in checks if c["state"] != "ok"]
    return {
        "healthy": not problems,
        "status": ("ok" if not problems
                   else ("failing" if any(c["state"] == "failing" for c in problems)
                         else "degraded")),
        "counts": counts,
        "checks": checks,
        "problems": problems,
        "checked_at": now.isoformat(),
    }
