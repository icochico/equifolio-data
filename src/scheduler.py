"""Cron core for the platform's ingest/load jobs.

The pure parts — `Schedule.matches`/`previous_fire`, `due`, `catch_up`, `tick` —
are unit-tested; `run_forever` wraps them in a once-a-minute loop and records
every run to `job_runs`. The sequential lanes work through a `LaneQueue`: one job
at a time, in the order they fell due, daily before weekly. On startup it runs
any job whose most recent scheduled
fire was missed (e.g. the box was rebooting), so a reboot never silently skips a
day. This is what the `scheduler` container executes. Times are UTC.

CLI:
    python -m src.scheduler --at 2026-07-15T22:30   # dry-run: print due jobs
    python -m src.scheduler                         # run the loop
"""
from __future__ import annotations

import threading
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


# No job here may use Claude or Jev: paid AI runs only when a person asks (src/ai.py).
# name -> when it runs. Ingests staggered before the load; weekly refreshes on Sun.
JOBS: dict[str, Schedule] = {
    "ingest:symbols": Schedule(hour=6, minute=0, weekdays=frozenset({6})),
    "ingest:edgar": Schedule(hour=3, minute=0),
    # The per-class share counts on the last four days' 10-Q / 10-K covers,
    # before load:all at 07:00 brings them in for compute:metrics.
    "ingest:class-shares": Schedule(hour=4, minute=30),
    # What their revenue is made of, from the same reports' XBRL.
    "ingest:revenue-breakdown": Schedule(hour=4, minute=45),
    # Live EDGAR poller: every 5 min on weekdays, 11:00-01:00 UTC (covers the
    # 07:00-21:00 ET filing window) -> fundamentals minutes after a filing.
    "ingest:realtime": Schedule(hour=11, every_minutes=5, until_hour=24,
                                weekdays=WEEKDAYS),
    "ingest:form4": Schedule(hour=4, minute=0),
    "ingest:13f": Schedule(hour=5, minute=0),
    "ingest:activist": Schedule(hour=5, minute=30),
    "ingest:eod": Schedule(hour=22, minute=30, weekdays=WEEKDAYS),
    # The evening run is too early to be complete: at 22:30 UTC the vendor has
    # published only 60-85% of the day's bars (8,418 of ~14,100 symbols for
    # Friday 25 September), and the rest arrived with the NEXT evening's run —
    # which for a Friday is Monday night, leaving 40% of prices a weekend
    # stale. A morning re-run, Tuesday to Saturday, completes the previous day
    # before load:all at 07:00. Same rolling-window ingest, so it only fills.
    "ingest:eod-settle": Schedule(hour=5, minute=0, weekdays=frozenset({1, 2, 3, 4, 5})),
    # IEX publishes the previous session's files overnight (the 7 October
    # TOPS file was stamped 06:45 UTC on the 8th); Tuesday-Saturday picks up
    # Monday-Friday. Streaming a day takes minutes on a server link.
    "ingest:iex-hist": Schedule(hour=12, minute=0, weekdays=frozenset({1, 2, 3, 4, 5})),
    # The fair value's resellable price and multiples, after IEX's previous
    # session has loaded (src/transform/market_snapshot.py).
    "compute:market-snapshot": Schedule(hour=13, minute=0, weekdays=frozenset({1, 2, 3, 4, 5})),
    "ingest:crypto": Schedule(hour=2, minute=0),  # 24/7 market -> daily
    # Health check every 15 min, all day: catches a stalled poller or a failing job
    # within one SLA window instead of at the next nightly run.
    "ops:health": Schedule(hour=0, every_minutes=15, until_hour=24),
    "ingest:fx": Schedule(hour=16, minute=30, weekdays=WEEKDAYS),  # after ECB ~16:00 CET publish

    "load:all": Schedule(hour=7, minute=0),
    # After load:all has brought in the night's 13F rows, before compute reads
    # them: puts back filings whose value column was transposed or in thousands.
    "repair:13f-units": Schedule(hour=7, minute=20),
    "compute:metrics": Schedule(hour=7, minute=30),  # after load -> materialize metric_values
    # The daily price family (moving averages, RSI, 52-week range, volatility)
    # from eod_bars. It had no schedule at all: price_analytics moved only when
    # rebuilt by hand, and sat eight days behind current bars. After load:all,
    # which brings in the previous evening's EOD partition.
    "compute:price-analytics": Schedule(hour=8, minute=0),
    # The Overview ratings read the night's metrics and the last close, so
    # after both the metric compute and the price family.
    "compute:ratings": Schedule(hour=8, minute=30),
    # Top Investors: officials' new trade reports (House, White House), then every
    # 13F portfolio and return again, on the night's filings and last closes.
    "ingest:officials": Schedule(hour=6, minute=15),
    "compute:investors": Schedule(hour=9, minute=0),
    "ingest:investor-people": Schedule(hour=6, minute=30, weekdays=frozenset({6})),
    # The market Fear & Greed reads the previous evening's bars and options,
    # which load:all brings in at 07:00 (after the 05:00 settle run has
    # completed them). Tuesday to Saturday: the mornings after a session.
    "compute:market-fear-greed": Schedule(hour=8, minute=15, weekdays=frozenset({1, 2, 3, 4, 5})),
    # The SEC publishes each half-month of fails-to-deliver a couple of weeks
    # later, so a weekly pull is as fresh as the source gets. Ahead of the CUSIP
    # bootstrap, which consumes it.
    # Short interest settles twice a month and publishes on the 7th business day
    # after. Weekly (Sundays) left a published file unused for up to five days:
    # the 15 September settlement, out on the 24th, was still missing on the
    # 25th. A run re-reads two months of files, a handful of downloads, so daily
    # costs nothing and lands each file the morning after it appears.
    "ingest:short-interest": Schedule(hour=5, minute=30),
    # Daily, unlike the rest: an event feed a day stale is not an event feed.
    # The rolling window re-reads recent days, so a missed run self-heals.
    "ingest:8k": Schedule(hour=2, minute=0),
    # News feed: an item per 8-K, summarised from the filing text. The live job reads EDGAR's
    # current 8-K feed (the daily index behind eightk_events is two days late) and records a
    # mark why-it-moved relies on. The sweep, once load:all has brought in the night's
    # eightk_events, re-covers two weeks: 8-Ks the feed scrolled past and summaries the model failed.
    "news:filings": Schedule(hour=10, every_minutes=10, until_hour=24, weekdays=WEEKDAYS),
    "news:filings-sweep": Schedule(hour=7, minute=30),
    # Macro releases: the releases land at 8:30-14:00 ET (12:30-19:00 UTC), auctions at
    # 13:00 ET, so every five minutes from 12:00 to 21:00 UTC picks each up within minutes.
    # A day with no release is normal, so this job has no SLA. The calendar refresh reads
    # the BLS, BEA, Fed and Treasury schedules for the next 45 days.
    "news:macro": Schedule(hour=12, every_minutes=5, until_hour=21, weekdays=WEEKDAYS),
    "news:macro-calendar": Schedule(hour=6, minute=0),
    # Macro series (spec 2026-11-03): Treasury posts the day's curves and the Fed Board the
    # H.15 after the close; Census releases land mornings, claims Thursdays 08:30 ET. The
    # catch-up re-reads recent BLS/BEA values the release window missed or later revised.
    "ingest:treasury-curve": Schedule(hour=22, minute=30, weekdays=WEEKDAYS),
    "ingest:h15": Schedule(hour=22, minute=40, weekdays=WEEKDAYS),
    "ingest:census": Schedule(hour=14, minute=0),
    # 14:00 UTC: after the 08:30 ET release in winter (13:30 UTC) as well as in summer.
    "ingest:claims": Schedule(hour=14, minute=0, weekdays=frozenset({3})),
    "ingest:macro-catchup": Schedule(hour=23, minute=0),
    # Laws, rules and presidential actions, and where each stands. Reading them takes a
    # model, so that waits for someone to press "Analyze with AI". The Federal Register posts the day's issue by 11:00 UTC, and the bill
    # record is updated through the morning.
    "ingest:policy": Schedule(hour=13, minute=30),
    # GDELT publishes a file pair every 15 minutes, every day. The job catches up on slots it missed.
    "news:gdelt": Schedule(hour=0, every_minutes=15),
    # Why it moved, for the large movers and the top movers among the 500 largest companies, plus
    # a line per fund. eod_bars reach ClickHouse only at load:all (07:00), so the close run is at
    # 08:30 the next morning, Tuesday to Saturday (Saturday's covers Friday's session). The
    # premarket run (08:15 ET in summer) recomputes the stocks an overnight 8-K or report reached,
    # refreshes the rows whose window gained items and adds any missing fund line; Mon-Fri.
    "news:why": Schedule(hour=8, minute=30, weekdays=frozenset({1, 2, 3, 4, 5})),
    "news:why-premarket": Schedule(hour=12, minute=15, weekdays=WEEKDAYS),
    # Earnings releases off the live 8-K feed, every two minutes from 10:00 UTC
    # (06:00 ET, the earliest pre-market releases) to midnight (8pm ET, past the
    # after-close ones). Then a morning sweep of the 8-K events, after ingest:8k
    # has read them, for anything filed while the scheduler was down.
    "ingest:earnings-flash": Schedule(hour=10, every_minutes=2, until_hour=24, weekdays=WEEKDAYS),
    "ingest:earnings-sweep": Schedule(hour=3, minute=30),
    # A foreign private issuer's quarters, off its 6-K results exhibits and
    # proven against its 20-F (ingest/sixk_results.py): daily, for the filers
    # that furnished a 6-K in the last three days.
    "ingest:sixk-results": Schedule(hour=4, minute=30),
    # Earnings dates. The companies due to report are refreshed each weekday
    # evening (23:30 UTC, after the after-close releases), so a quarter moves
    # from projected to reported the night it comes out; the whole history is
    # rebuilt weekly from the SEC's bulk submissions archive.
    "ingest:earnings-due": Schedule(hour=23, minute=30, weekdays=WEEKDAYS),
    "ingest:earnings-bulk": Schedule(hour=18, minute=0, weekdays=frozenset({6})),
    # Reads the submissions archive the weekly bulk earnings job fetches, and
    # looks up live the registrants still in registration there. Daily, before
    # the prospectus job: a listing priced midweek (Anthropic, 19 November
    # 2026) otherwise waited for Saturday.
    "derive:listings": Schedule(hour=19, minute=30),
    # Profiles are the symbol list the dashboard searches. Nightly for the
    # symbols with none, after the symbol master; the whole universe weekly
    # (~11k SEC requests), on Sunday after the bulk jobs.
    "ingest:profiles": Schedule(hour=19, minute=15),
    "ingest:profiles-all": Schedule(hour=22, minute=0, weekdays=frozenset({6})),
    # A new listing's prospectus once, then its 10-Qs' year-to-date flows as
    # they come: ~100 companies, a companyfacts request each. Daily, so a 10-Q
    # reaches its trailing year the day after it is filed.
    "derive:prospectus-financials": Schedule(hour=19, minute=45),
    # Their segments, from each post-IPO 10-Q's XBRL, and each segment's peers.
    "derive:segment-financials": Schedule(hour=20, minute=15),
    # No options sentiment: Cboe has refused automated requests for its delayed
    # quotes since 18 November 2026, and a refusal is not asked again. The code
    # stays (ingest/options_sentiment.py) for a source that allows it.
    "ingest:ftd": Schedule(hour=6, minute=30, weekdays=frozenset({6})),
    # Reads the fails file just ingested; before the price marks at 11:00.
    "derive:ticker-epochs": Schedule(hour=7, minute=30, weekdays=frozenset({6})),
    # The bulk windows are published quarterly, so a weekly check is ample. After
    # the CUSIP map is rebuilt (08:30) because holdings resolve tickers through
    # it at ingest time.
    "ingest:13f-bulk": Schedule(hour=9, minute=0, weekdays=frozenset({6})),
    # N-PORT is published quarterly and needs the CUSIP map, so it follows the
    # bootstrap. ~440 MB a quarter, hence its own slot.
    "ingest:nport": Schedule(hour=10, minute=0, weekdays=frozenset({6})),
    # Listed venture funds' N-PORTs straight from EDGAR, the bulk set being a
    # quarter behind. A few funds, two requests each: daily costs nothing.
    "ingest:private-funds": Schedule(hour=7, minute=40),
    # Reads both 13F and N-PORT holdings, so it follows both.
    "derive:price-marks": Schedule(hour=11, minute=0, weekdays=frozenset({6})),
    # Quarterly sets, ~14 MB each and no identifier resolution needed — the
    # filings name their issuer's ticker directly.
    "ingest:form4-bulk": Schedule(hour=12, minute=0, weekdays=frozenset({6})),
    # Bronze partitions past two weeks, packed into one .tar.zst each. Sunday
    # afternoon, after the weekly bulk jobs have written theirs.
    "ops:archive-bronze": Schedule(hour=14, minute=0, weekdays=frozenset({6})),
    # One 10-K per company: the heaviest ingest per row here, and the slowest,
    # so it gets the tail of the Sunday window.
    "ingest:narrative": Schedule(hour=13, minute=0, weekdays=frozenset({6})),
    # Reads the descriptions the narrative ingest just refreshed.
    "derive:business-peers": Schedule(hour=14, minute=30, weekdays=frozenset({6})),
    # Reads the 10-K text the narrative ingest left in bronze.
    "derive:named-competitors": Schedule(hour=14, minute=40, weekdays=frozenset({6})),
    # One 20-F per foreign filer (~700), before Monday's load:all + compute so
    # the week's valuations use the current ratios.
    "ingest:adr-ratios": Schedule(hour=15, minute=0, weekdays=frozenset({6})),
    "ingest:officer-photos": Schedule(hour=15, minute=30, weekdays=frozenset({6})),
    # Reads the same bulk archive as the fundamentals ingest, after it has run.
    "ingest:splits": Schedule(hour=16, minute=0, weekdays=frozenset({6})),
    # A press release per company per quarter: heavy, and it only changes when
    # a company reports, so it runs after the rest of the Sunday window.
    "ingest:guidance": Schedule(hour=17, minute=0, weekdays=frozenset({6})),
    # Revenue / EBITDA / FCF outlook: the week's reporters every morning after
    # the 8-K feed has caught up, and the whole universe on Sunday night so a
    # company missing from the feed is not missed for good.
    "ingest:company-guidance": Schedule(hour=7, minute=15),
    # After load:all has brought in the night's 8-K events.
    "ingest:deals": Schedule(hour=7, minute=45),
    # After the guidance job has cached the same releases' text.
    "ingest:organic-growth": Schedule(hour=7, minute=40),
    "ingest:company-guidance-all": Schedule(hour=19, minute=0, weekdays=frozenset({6})),
    "ingest:organic-growth-all": Schedule(hour=21, minute=0, weekdays=frozenset({6})),
    "bootstrap:cusip": Schedule(hour=7, minute=30, weekdays=frozenset({6})),
    # Runs after the CUSIP map is refreshed: every 13F ingest resolves tickers
    # against the map as it stood at ingest time, so a newly-mapped CUSIP only
    # reaches the already-written rows when this re-stamps them.
    "backfill:ownership-symbols": Schedule(hour=8, minute=0, weekdays=frozenset({6})),
    # Every company's served figures against the SEC's, once a week: Monday
    # 03:00 UTC, after the Sunday window has re-read the bulk archives and
    # before the week's filings start (src/audit/accuracy.py). A check that
    # grows week on week is posted to the alert webhook.
    "audit:accuracy": Schedule(hour=3, minute=0, weekdays=frozenset({0})),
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
        except SystemExit as exc:
            # A job's sys.exit is that job ending, not the scheduler: uncaught,
            # it stopped the process with code 0 and no traceback, and the
            # container restarted into the same catch-up (42 times on 11 Nov
            # 2026, about once a minute, with nothing in job_runs to say which).
            record(name, now.date(), "error", None, f"SystemExit({exc.code!r})")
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
        ls = last_success.get(name)
        # A weekly job that has run before is owed its week's fire: a restart
        # 30 hours after a Sunday otherwise skipped it for another week, and
        # eps_reported went two Sundays without the week's releases (November 2026).
        # So is any other: a weekday job that failed on Friday was past 24 hours
        # by Monday, and ingest:fx lost the day.
        window = WEEKLY_LOOKBACK if ls is not None else lookback
        if prev is None or now - prev > window:
            continue
        if ls is None or ls < prev:
            out.append(name)
    return out


#: How far back a job's missed fire is caught up on (see `catch_up`).
WEEKLY_LOOKBACK = timedelta(days=7)


def _weekly(sched: Schedule) -> bool:
    return not sched.every_minutes and sched.weekdays is not None and len(sched.weekdays) == 1


#: Pollers whose whole point is minutes. They run in a lane of their own, with
#: their own connections: in one sequential loop a long job — the catch-up
#: after the machine slept, or the daily metrics recompute — blocked the
#: two-minute earnings poll for over an hour, and every minute it was busy was
#: simply skipped.
FAST_LANE = frozenset({"ingest:earnings-flash", "ingest:realtime"})


#: The other pollers, and the health check that watches every lane. In the slow
#: lane they started only once the startup catch-up had finished, and between
#: restarts, sleeps and jobs of hours it never did: no live filing news, GDELT,
#: macro releases or health check ran from 10 November to 21 December 2026.
LIVE_LANE = frozenset({"news:filings", "news:macro", "news:gdelt", "ops:health"})

#: The per-symbol price fetches: ~18,000 requests, three to four hours. One
#: lane for both, since they write the same session's folder.
PRICE_LANE = frozenset({"ingest:eod", "ingest:eod-settle"})

Lanes = tuple[dict[str, Schedule], dict[str, Schedule]]


#: Downloads that can hold a lane for hours. After the Mac slept 23 November -
#: 2 December 2026 the startup catch-up reached iex-hist: five IEX sessions of
#: 10-24 GB each, about a day on that link, with load:all, the metrics, the
#: 8-Ks and guidance queued behind it. They run in a lane of their own.
BULK_LANE = frozenset({"ingest:iex-hist"})


def split_lanes(jobs: dict[str, Schedule] = JOBS) -> Lanes:
    """(slow lane, fast lane) of the schedule; the bulk lane is `bulk_lane`."""
    elsewhere = FAST_LANE | BULK_LANE | LIVE_LANE | PRICE_LANE
    return ({k: v for k, v in jobs.items() if k not in elsewhere},
            {k: v for k, v in jobs.items() if k in FAST_LANE})


def bulk_lane(jobs: dict[str, Schedule] = JOBS) -> dict[str, Schedule]:
    return {k: v for k, v in jobs.items() if k in BULK_LANE}


def live_lane(jobs: dict[str, Schedule] = JOBS) -> dict[str, Schedule]:
    return {k: v for k, v in jobs.items() if k in LIVE_LANE}


def price_lane(jobs: dict[str, Schedule] = JOBS) -> dict[str, Schedule]:
    return {k: v for k, v in jobs.items() if k in PRICE_LANE}


#: Daily ingests whose rows reach ClickHouse only through load:all.
LOAD_FEEDS = frozenset({
    "ingest:edgar", "ingest:class-shares", "ingest:revenue-breakdown", "ingest:form4",
    "ingest:13f", "ingest:activist", "ingest:eod", "ingest:eod-settle", "ingest:crypto",
    "ingest:fx", "ingest:short-interest", "ingest:8k"})

#: What runs again when one of them lands after the day's load, in order.
LOAD_CHAIN = ("load:all", "repair:13f-units", "compute:metrics",
              "compute:price-analytics", "compute:ratings", "compute:investors")

#: Waits before a failed job runs again; after the last it waits for its next
#: fire (or a restart). A weekly job is heavy, so it gets one more try.
RETRY_DAILY = (timedelta(minutes=30), timedelta(hours=2))
RETRY_WEEKLY = (timedelta(hours=6),)


def _utc_minute() -> datetime:
    return datetime.now(UTC).replace(second=0, microsecond=0)


@dataclass
class Owed:
    fire: datetime  # when it was due
    failures: int = 0
    not_before: datetime | None = None


class LaneQueue:
    """What a sequential lane owes, one job at a time.

    The schedule is read again after every job, so a daily job that falls due
    while a backlog runs goes ahead of the weekly jobs still in it. Jobs run in
    the order they were due, which is the order the schedule staggers them in:
    the ingests, then the load, then what reads it."""

    def __init__(self, jobs: dict[str, Schedule], runners: dict[str, Runner], record: Recorder,
                 clock: Callable[[], datetime] = _utc_minute,
                 loader: LaneQueue | None = None) -> None:
        self.jobs, self.runners, self.record, self.clock = jobs, runners, record, clock
        #: The lane load:all runs in: this one, unless told otherwise.
        self.loader = loader or self
        self.owed: dict[str, Owed] = {}
        self.checked = clock()
        self._lock = threading.Lock()  # another lane may owe this one a load

    def owe(self, name: str, fire: datetime) -> None:
        with self._lock:
            self.owed[name] = Owed(fire)

    def seed(self, last_success: dict[str, datetime | None]) -> list[str]:
        """Owe what was missed while the process was down."""
        now = self.checked
        missed = catch_up(now, last_success, self.jobs)
        for name in missed:
            self.owe(name, self.jobs[name].previous_fire(now) or now)
        return missed

    def _observe(self, now: datetime) -> None:
        """Owe every job whose latest fire passed since the last look, however
        long ago that was: a job of hours, or the machine asleep for days."""
        for name, sched in self.jobs.items():
            fire = sched.previous_fire(now)
            if fire is not None and self.checked < fire:
                self.owe(name, fire)
        self.checked = now

    def _next(self, now: datetime) -> str | None:
        with self._lock:
            ready = [(_weekly(self.jobs[n]), o.fire, n) for n, o in self.owed.items()
                     if o.not_before is None or o.not_before <= now]
        return min(ready)[2] if ready else None

    def step(self) -> str | None:
        """Run the next owed job. Returns its name, or None with nothing ready."""
        now = self.clock()
        self._observe(now)
        while (name := self._next(now)) is not None:
            with self._lock:
                job = self.owed.pop(name)
            status: list[str] = []

            def record(*outcome, _status=status) -> None:
                _status.append(outcome[2])
                self.record(*outcome)

            if not run_jobs([name], now, self.runners, record):
                continue  # not wired
            if status[-1] == "ok":
                self._reload_after(name, job.fire)
            else:
                self._retry(name, job)
            return name
        return None

    def _retry(self, name: str, job: Owed) -> None:
        waits = RETRY_WEEKLY if _weekly(self.jobs[name]) else RETRY_DAILY
        if job.failures >= len(waits):
            return
        with self._lock:
            # Due again meanwhile: that fire stands, with its own tries.
            self.owed.setdefault(name, Owed(job.fire, job.failures + 1,
                                            self.clock() + waits[job.failures]))

    def _reload_after(self, name: str, fire: datetime) -> None:
        """A feed that lands after the load it was meant for waits a day in
        silver; queue the load again. On time, or with a load still owed, no."""
        lane, load = self.loader, self.loader.jobs.get("load:all")
        if load is None or name not in LOAD_FEEDS:
            return
        now = self.clock()
        loaded = load.previous_fire(now)
        if loaded is None or fire >= loaded:
            return
        with lane._lock:
            if "load:all" in lane.owed:
                return
            for i, step in enumerate(LOAD_CHAIN):
                if step in lane.jobs:
                    lane.owed[step] = Owed(now + timedelta(microseconds=i))

    def run_forever(self) -> None:  # pragma: no cover
        while True:
            if self.step() is None:
                time.sleep(15)


def chain_snapshot(runners: dict[str, Runner]) -> dict[str, Runner]:
    """The bulk lane's runners: an iex-hist run that loaded new sessions prices
    the market snapshot after it. In the slow lane the 13:00 snapshot followed
    the 12:00 download; in a lane of its own the download can still be running
    then, and the snapshot would price on the session before."""
    out = {k: runners[k] for k in BULK_LANE if k in runners}
    iex, snap = runners.get("ingest:iex-hist"), runners.get("compute:market-snapshot")
    if iex is not None and snap is not None:
        def run() -> int:
            rows = iex()
            if rows:
                snap()
            return rows
        out["ingest:iex-hist"] = run
    return out


#: A gap between ticks longer than this means minutes went unchecked.
GAP = timedelta(minutes=2)
#: How far back a gap is filled; beyond it the startup catch-up's rule applies.
GAP_LOOKBACK = timedelta(hours=24)


def missed_between(prev: datetime, now: datetime,
                   jobs: dict[str, Schedule] = JOBS) -> list[str]:
    """Jobs scheduled in a minute strictly between `prev` and `now`, each once.

    The loop checks the schedule once a minute. When the machine sleeps, or a
    long job holds the loop, minutes pass unchecked and their jobs were simply
    lost: on 2 Oct the Mac slept from 05:31 to 10:00 UTC, and the price settle,
    the ClickHouse load and the metrics run all waited for the next day. A
    restart caught such jobs up; a sleep did not.
    """
    start = max(prev, now - GAP_LOOKBACK) + timedelta(minutes=1)
    out: list[str] = []
    t = start
    while t < now:
        for name in due(t, jobs):
            if name not in out:
                out.append(name)
        t += timedelta(minutes=1)
    # A weekly job is owed its fire for a week, as `catch_up` owes it after a
    # restart. The day's window alone dropped every Sunday job whenever the Mac
    # slept through Sunday and woke on Monday afternoon: ops:archive-bronze and
    # ingest:symbols went two weeks without a run (22 Nov and 29 Nov 2026).
    owed = []
    for name, sched in jobs.items():
        if name in out or not _weekly(sched):
            continue
        fire = sched.previous_fire(now - timedelta(minutes=1))
        if fire is not None and fire > prev and now - fire <= WEEKLY_LOOKBACK:
            owed.append((fire, name))
    return [name for _, name in sorted(owed)] + out


def _loop(runners: dict[str, Runner], record: Recorder,
          jobs: dict[str, Schedule], last: datetime | None = None) -> None:  # pragma: no cover
    while True:
        now = datetime.now(UTC).replace(second=0, microsecond=0)
        if now != last:  # one tick per wall-clock minute
            missed = missed_between(last, now, jobs) if last is not None and now - last > GAP else []
            if missed:
                print(f"[scheduler] {int((now - last).total_seconds() // 60)} unchecked minutes; "
                      f"running what they held: {missed}", flush=True)
            due_now = [n for n in due(now, jobs) if n not in missed]
            run_jobs(missed + due_now, now, runners, record)
            last = now
        time.sleep(15)


def start_bulk_lane(runners: dict[str, Runner], record: Recorder,
                    last_success: dict[str, datetime | None]) -> None:  # pragma: no cover
    """The bulk lane: its own startup catch-up, then its own minute loop."""
    jobs = bulk_lane()
    lane = chain_snapshot(runners)

    def go() -> None:
        now = datetime.now(UTC).replace(second=0, microsecond=0)
        missed = catch_up(now, last_success, jobs)
        run_jobs(missed + [n for n in due(now, jobs) if n not in missed], now, lane, record)
        _loop(lane, record, jobs, last=now)

    start_lane("bulk", go)


def start_lane(name: str, target: Callable[[], None]) -> None:  # pragma: no cover
    """Run a lane in a thread. One that dies takes the process with it, so the
    container restarts and catches up: a dead thread alone goes unnoticed."""
    def go() -> None:
        import os
        import traceback

        try:
            target()
        except BaseException:  # noqa: BLE001 - reported, then the process ends
            traceback.print_exc()
            print(f"[scheduler] the {name} lane died; restarting", flush=True)
        os._exit(1)

    threading.Thread(target=go, name=f"{name}-lane", daemon=True).start()


def start_poll_lane(name: str, jobs: dict[str, Schedule], runners: dict[str, Runner],
                    record: Recorder) -> None:  # pragma: no cover
    start_lane(name, lambda: _loop(runners, record, jobs))


if __name__ == "__main__":  # pragma: no cover
    import sys

    if "--at" in sys.argv:
        at = datetime.fromisoformat(sys.argv[sys.argv.index("--at") + 1])
        print(f"due at {at.isoformat()}: {due(at) or '(none)'}")
    else:
        from src.db import pg
        from src.prod_guard import enforce
        from src.runtime import (default_runners, isolate, isolated_jobs, lazy_ch_client,
                                 pg_recorder, unwired_jobs)

        from src.observability import configure_logging, init_sentry

        configure_logging()
        enforce("scheduler")
        init_sentry("scheduler")

        conn = pg.connect()
        # Connect to ClickHouse LAZILY so load/compute always exist as jobs.
        #
        # The previous version connected once here and, on failure, dropped
        # load/compute from the runner map for the life of the process. Since
        # the scheduler and ClickHouse start together, losing that race disabled
        # the serving-layer load indefinitely — silver accumulated for nine days
        # while the API served August. A per-call resolve turns the race into a
        # retry, and a real outage into a recorded job failure that is visible in
        # `job_runs` rather than a job that quietly does not exist.
        ch = lazy_ch_client()
        # Every job but the polls runs in a child process, so that one killed
        # for memory does not take the scheduler with it (runtime.isolated_jobs).
        runners = isolate(default_runners(pg_conn=conn, ch_client=ch))
        unwired = unwired_jobs(runners)
        if unwired:
            print(f"[scheduler] scheduled but not yet wired (skipped): {unwired}")
        print(f"[scheduler] running; wired jobs: {sorted(runners)}; "
              f"in a process of their own: {isolated_jobs()}")
        # Each lane gets connections of its own: a psycopg connection and a
        # ClickHouse session are not shared between threads.
        def lane_runners(own_process: bool = False):
            c = pg.connect()
            made = default_runners(pg_conn=c, ch_client=lazy_ch_client())
            return c, isolate(made) if own_process else made

        _, fast = split_lanes()
        fast_conn, fast_runners = lane_runners()
        start_poll_lane("fast", fast, fast_runners, pg_recorder(fast_conn))
        live_conn, live_runners = lane_runners()
        start_poll_lane("live", live_lane(), live_runners, pg_recorder(live_conn))
        # The bulk lane too: a download of hours must not hold the loads.
        bulk_conn, bulk_runners = lane_runners(own_process=True)
        start_bulk_lane(bulk_runners, pg_recorder(bulk_conn), pg.last_success_map(bulk_conn))

        slow, _ = split_lanes()
        last: dict = pg.last_success_map(conn)
        main_lane = LaneQueue(slow, runners, pg_recorder(conn))
        price_conn, price_runners = lane_runners(own_process=True)
        prices = LaneQueue(price_lane(), price_runners, pg_recorder(price_conn), loader=main_lane)
        owed = main_lane.seed(last) + prices.seed(last)
        if owed:
            print(f"[scheduler] catch-up for missed jobs: {sorted(owed)}", flush=True)
        start_lane("price", prices.run_forever)
        main_lane.run_forever()
