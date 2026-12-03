"""Scheduler core: schedule matching, due-selection, catch-up, tick dispatch."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from src.scheduler import Schedule, catch_up, due, tick

TUE_2230 = datetime(2026, 7, 14, 22, 30)  # a Tuesday
SAT_2230 = datetime(2026, 7, 18, 22, 30)  # a Saturday
SUN_0600 = datetime(2026, 7, 19, 6, 0)    # a Sunday


def test_weekday_schedule_matches_only_on_weekdays():
    eod = Schedule(hour=22, minute=30, weekdays=frozenset({0, 1, 2, 3, 4}))
    assert eod.matches(TUE_2230)
    assert not eod.matches(SAT_2230)   # weekend excluded
    assert not eod.matches(datetime(2026, 7, 14, 22, 31))  # wrong minute


def test_due_selects_the_eod_ingest_on_a_weekday_evening():
    # the 5-min real-time poller, the 2-min earnings poll and the 15-min
    # health check and the 10-min filings news job also fire at :30
    assert set(due(TUE_2230)) == {"ingest:eod", "ingest:realtime", "ingest:earnings-flash",
                                  "ops:health", "news:filings", "news:gdelt", "ingest:treasury-curve"}
    # eod/realtime skip weekends; the health check deliberately does not
    assert set(due(SAT_2230)) == {"ops:health", "news:gdelt"}  # news:filings is weekdays only; GDELT runs daily
    assert set(due(SUN_0600)) == {"ingest:symbols", "ops:health", "news:macro-calendar", "news:gdelt"}  # weekly refresh


def test_tick_records_ok_and_error_and_skips_unwired_jobs():
    jobs = {
        "good": Schedule(hour=1, minute=0),
        "bad": Schedule(hour=1, minute=0),
        "unwired": Schedule(hour=1, minute=0),
    }
    calls: list[tuple] = []
    runners = {
        "good": lambda: 42,
        "bad": lambda: (_ for _ in ()).throw(RuntimeError("boom")),
    }
    ran = tick(datetime(2026, 7, 14, 1, 0),
               runners, lambda *a: calls.append(a), jobs)

    assert set(ran) == {"good", "bad"}             # unwired skipped
    by_name = {c[0]: c for c in calls}
    assert by_name["good"][2] == "ok" and by_name["good"][3] == 42
    assert by_name["bad"][2] == "error" and "boom" in by_name["bad"][4]


def test_previous_fire_walks_back_to_the_last_matching_day():
    daily = Schedule(hour=3, minute=0)
    # Tuesday 02:00 -> most recent 03:00 fire was Monday
    assert daily.previous_fire(datetime(2026, 7, 14, 2, 0)) == datetime(2026, 7, 13, 3, 0)
    # Tuesday 04:00 -> today 03:00
    assert daily.previous_fire(datetime(2026, 7, 14, 4, 0)) == datetime(2026, 7, 14, 3, 0)
    # weekday schedule on a Sunday -> walks back to Friday
    wd = Schedule(hour=3, minute=0, weekdays=frozenset({0, 1, 2, 3, 4}))
    assert wd.previous_fire(datetime(2026, 7, 19, 4, 0)) == datetime(2026, 7, 17, 3, 0)


def test_catch_up_selects_only_missed_recent_jobs():
    now = datetime(2026, 7, 14, 6, 0, tzinfo=UTC)  # Tuesday 06:00
    jobs = {
        "missed": Schedule(hour=3, minute=0),    # fired 03:00 today
        "ran": Schedule(hour=3, minute=0),       # fired 03:00 today, and it ran
        "future": Schedule(hour=22, minute=0),   # today's fire is later -> prev=yesterday
    }
    last_success = {
        "missed": now - timedelta(days=2),                       # stale -> catch up
        "ran": datetime(2026, 7, 14, 3, 1, tzinfo=UTC),          # ran after prev fire
        "future": datetime(2026, 7, 13, 22, 1, tzinfo=UTC),      # ran yesterday's fire
    }
    assert catch_up(now, last_success, jobs) == ["missed"]


def test_catch_up_ignores_fires_older_than_lookback():
    now = datetime(2026, 7, 14, 6, 0, tzinfo=UTC)
    jobs = {"weekly": Schedule(hour=3, minute=0, weekdays=frozenset({6}))}  # last Sun
    # never ran, but the previous fire (Sunday) is >24h ago -> not caught up
    assert catch_up(now, {"weekly": None}, jobs) == []


def test_catch_up_runs_a_weekly_job_whose_sunday_fire_was_missed_days_ago():
    now = datetime(2026, 11, 9, 22, 40, tzinfo=UTC)  # Monday, 29.7h after Sunday 17:00
    jobs = {"weekly": Schedule(hour=17, minute=0, weekdays=frozenset({6})),
            "daily": Schedule(hour=3, minute=0)}
    last = {"weekly": datetime(2026, 10, 26, 12, 56, tzinfo=UTC),
            "daily": datetime(2026, 11, 7, 3, 1, tzinfo=UTC)}
    assert catch_up(now, last, jobs) == ["weekly", "daily"]
    # and not again once the week's run is in
    last["weekly"] = datetime(2026, 11, 9, 23, 0, tzinfo=UTC)
    assert catch_up(now + timedelta(hours=1), last, jobs) == ["daily"]


def test_the_minute_pollers_have_a_lane_of_their_own():
    """A long job in the main loop must not hold back the earnings poll."""
    from src.scheduler import FAST_LANE, JOBS, bulk_lane, split_lanes
    slow, fast = split_lanes()
    bulk = bulk_lane()
    assert set(fast) == {"ingest:earnings-flash", "ingest:realtime"} == set(FAST_LANE)
    assert not set(slow) & set(fast) and not set(slow) & set(bulk)
    assert set(slow) | set(fast) | set(bulk) == set(JOBS)


def test_the_iex_download_has_a_lane_of_its_own():
    """After the Mac slept 23 Nov - 2 Dec 2026 the catch-up reached iex-hist:
    five sessions of 10-24 GB each, a day on that link, and load:all, the
    metrics, the 8-Ks and guidance were all queued behind it."""
    from src.scheduler import bulk_lane, split_lanes

    slow, _ = split_lanes()
    assert set(bulk_lane()) == {"ingest:iex-hist"}
    assert "ingest:iex-hist" not in slow and "compute:market-snapshot" in slow


def test_a_bulk_run_that_loaded_sessions_prices_the_snapshot_after_it():
    """In its own lane the download can still be running at the snapshot's
    13:00; a run that loaded new sessions prices the snapshot itself."""
    from src.scheduler import chain_snapshot

    calls = []
    runners = {"ingest:iex-hist": lambda: calls.append("iex") or 9_902,
               "compute:market-snapshot": lambda: calls.append("snap") or 1}
    chained = chain_snapshot(runners)
    assert chained["ingest:iex-hist"]() == 9_902 and calls == ["iex", "snap"]
    calls.clear()
    runners["ingest:iex-hist"] = lambda: calls.append("iex") or 0
    chain_snapshot(runners)["ingest:iex-hist"]()
    assert calls == ["iex"], "nothing new loaded, nothing to reprice"


def test_a_sleep_runs_the_jobs_its_minutes_held_once_each():
    """2 Oct: the machine slept 05:31-10:00 UTC and the settle, load and
    metrics jobs inside that gap never ran."""
    from src.scheduler import missed_between

    jobs = {
        "settle": Schedule(hour=5, minute=45),
        "load": Schedule(hour=7, minute=0),
        "poll": Schedule(hour=0, every_minutes=5, until_hour=24),
        "later": Schedule(hour=11, minute=0),
        "at_wake": Schedule(hour=10, minute=0),
    }
    prev = datetime(2026, 10, 2, 5, 31, tzinfo=UTC)
    now = datetime(2026, 10, 2, 10, 0, tzinfo=UTC)
    got = missed_between(prev, now, jobs)
    assert set(got) == {"settle", "load", "poll"}
    assert got.count("poll") == 1  # an interval poller runs once, not 53 times
    # The minute it wakes in is the ordinary tick's, not the gap's.
    assert "at_wake" not in got


def test_a_gap_is_filled_no_further_back_than_a_day():
    from src.scheduler import missed_between

    jobs = {"old": Schedule(hour=1, minute=0)}
    prev = datetime(2026, 9, 28, 0, 0, tzinfo=UTC)
    now = datetime(2026, 10, 2, 0, 30, tzinfo=UTC)
    assert missed_between(prev, now, jobs) == ["old"]  # once, for the last day


def test_a_sleep_through_sunday_still_owes_the_weekly_jobs():
    """22-23 Nov and 29 Nov-2 Dec 2026: the Mac slept through Sunday and woke
    more than a day later. The 24-hour gap fill dropped every Sunday job, so
    ops:archive-bronze, ingest:symbols and the weekly bulk loads went two
    weeks without running, though a restart would have caught them up."""
    from src.scheduler import missed_between

    weekly = frozenset({6})
    jobs = {
        "symbols": Schedule(hour=6, minute=0, weekdays=weekly),
        "archive": Schedule(hour=14, minute=0, weekdays=weekly),
        "daily": Schedule(hour=19, minute=0),
    }
    prev = datetime(2026, 11, 21, 15, 30, tzinfo=UTC)  # Saturday
    now = datetime(2026, 11, 23, 22, 0, tzinfo=UTC)    # Monday, 32 h after
    got = missed_between(prev, now, jobs)
    # The weekly jobs first, in the order they were due, then the last day's.
    assert got == ["symbols", "archive", "daily"]


def test_a_weekly_job_is_owed_only_a_fire_inside_the_gap_and_the_week():
    from src.scheduler import missed_between

    jobs = {"archive": Schedule(hour=14, minute=0, weekdays=frozenset({6}))}
    # Ran on Sunday before the sleep began: nothing owed.
    assert missed_between(datetime(2026, 11, 22, 14, 5, tzinfo=UTC),
                          datetime(2026, 11, 24, 9, 0, tzinfo=UTC), jobs) == []
    # Asleep since well before a Sunday more than a week ago: that fire is
    # past the window, and the latest Sunday is still owed once.
    assert missed_between(datetime(2026, 11, 1, 0, 0, tzinfo=UTC),
                          datetime(2026, 11, 24, 9, 0, tzinfo=UTC), jobs) == ["archive"]
    assert missed_between(datetime(2026, 11, 1, 0, 0, tzinfo=UTC),
                          datetime(2026, 12, 1, 9, 0, tzinfo=UTC), jobs) == ["archive"]


def test_market_fear_greed_runs_after_the_load_on_the_mornings_after_a_session():
    from src.api.health import SLA_MINUTES
    from src.scheduler import JOBS

    j, load = JOBS["compute:market-fear-greed"], JOBS["load:all"]
    assert (j.hour, j.minute) > (load.hour, load.minute)
    assert j.weekdays == frozenset({1, 2, 3, 4, 5})
    # Saturday's run to Tuesday's is 72 hours: a weekend must not read as stale.
    assert SLA_MINUTES["compute:market-fear-greed"] >= 72 * 60


def test_news_filings_jobs_are_scheduled_wired_and_watched():
    from src.api.health import SLA_MINUTES
    from src.runtime import default_runners
    from src.scheduler import JOBS, WEEKDAYS

    live, sweep = JOBS["news:filings"], JOBS["news:filings-sweep"]
    assert (live.hour, live.every_minutes, live.until_hour, live.weekdays) == (10, 10, 24, WEEKDAYS)
    assert (sweep.hour, sweep.minute, sweep.every_minutes) == (7, 30, None)
    assert SLA_MINUTES["news:filings-sweep"] == 36 * 60
    runners = default_runners(ch_client=object())
    assert "news:filings" in runners and "news:filings-sweep" in runners


def test_news_macro_jobs_are_scheduled_wired_and_watched():
    from src.api.health import SLA_MINUTES
    from src.runtime import default_runners
    from src.scheduler import JOBS, WEEKDAYS

    live, cal = JOBS["news:macro"], JOBS["news:macro-calendar"]
    assert (live.hour, live.every_minutes, live.until_hour, live.weekdays) == (12, 5, 21, WEEKDAYS)
    assert (cal.hour, cal.minute, cal.every_minutes) == (6, 0, None)
    assert SLA_MINUTES["news:macro-calendar"] == 36 * 60
    # weekdays only: Friday evening to Monday midday is ~63h, so neither reads stale
    assert SLA_MINUTES["news:macro"] == 96 * 60 and SLA_MINUTES["news:filings"] == 96 * 60
    runners = default_runners(ch_client=object())
    assert "news:macro" in runners and "news:macro-calendar" in runners


def test_news_gdelt_job_is_scheduled_wired_and_watched():
    from src.api.health import SLA_MINUTES
    from src.runtime import default_runners
    from src.scheduler import JOBS

    j = JOBS["news:gdelt"]
    assert (j.hour, j.every_minutes, j.until_hour, j.weekdays) == (0, 15, 24, None)   # every 15 min, every day
    assert SLA_MINUTES["news:gdelt"] == 3 * 60
    assert "news:gdelt" in default_runners(ch_client=object())


def test_scheduler_has_no_earnings_comment_job():
    from src.api.health import SLA_MINUTES
    from src.runtime import default_runners
    from src.scheduler import JOBS

    assert "news:earnings-comment" not in JOBS
    assert "news:earnings-comment" not in SLA_MINUTES
    assert "news:earnings-comment" not in default_runners(ch_client=object())


def test_news_why_jobs_are_scheduled_wired_and_watched():
    from src.api.health import SLA_MINUTES
    from src.runtime import default_runners
    from src.scheduler import JOBS, WEEKDAYS

    close, pre = JOBS["news:why"], JOBS["news:why-premarket"]
    assert (close.hour, close.minute, close.every_minutes, close.weekdays) == (8, 30, None,
                                                                               frozenset({1, 2, 3, 4, 5}))
    assert (pre.hour, pre.minute, pre.every_minutes, pre.weekdays) == (12, 15, None, WEEKDAYS)
    assert SLA_MINUTES["news:why"] == 96 * 60 and SLA_MINUTES["news:why-premarket"] == 96 * 60
    runners = default_runners(ch_client=object())
    assert "news:why" in runners and "news:why-premarket" in runners


def _fires_on(job: str, day: datetime) -> list[datetime]:
    from src.scheduler import JOBS
    start = day.replace(hour=0, minute=0)
    return [start + timedelta(minutes=i) for i in range(24 * 60)
            if JOBS[job].matches(start + timedelta(minutes=i))]


def test_news_jobs_that_read_loaded_rows_fire_after_load_all_the_same_day():
    """eod_bars and eightk_events reach ClickHouse at load:all: why-it-moved and the filings
    sweep read them, so each fires after load:all on the same UTC day."""
    for day in (datetime(2026, 10, 20), datetime(2026, 10, 24)):      # a Tuesday, a Saturday
        load = _fires_on("load:all", day)
        assert len(load) == 1
        for job in ("news:why", "news:filings-sweep"):
            fires = _fires_on(job, day)
            assert len(fires) == 1 and fires[0] > load[0], job
    assert _fires_on("news:why", datetime(2026, 10, 19)) == []          # Monday: no session since Friday's


def test_jobs_due_during_a_long_catch_up_are_not_skipped(monkeypatch):
    """The startup catch-up can run for hours. The loop then has to know where
    it started, or its first tick sees no gap and every job scheduled while the
    catch-up ran is lost."""
    from src import scheduler

    start = datetime(2026, 7, 14, 5, 0, tzinfo=UTC)
    jobs = {"daily": Schedule(hour=4, minute=0), "every5": Schedule(hour=0, every_minutes=5)}
    ran: list[str] = []
    seen = {}

    def fake_loop(runners, record, jobs, last=None):
        seen["last"] = last
        # The catch-up took until 07:00; the loop's first tick is then.
        now = datetime(2026, 7, 14, 7, 0, tzinfo=UTC)
        assert "every5" in scheduler.missed_between(last, now, jobs)

    monkeypatch.setattr(scheduler, "_loop", fake_loop)
    runners = {"daily": lambda: ran.append("daily"), "every5": lambda: ran.append("every5")}
    scheduler.run_forever(runners, lambda *a: None, {"daily": None, "every5": None}, jobs, now=start)
    assert seen["last"] == start, "the loop starts from the catch-up's minute"
    assert ran == ["daily", "every5"], "the catch-up and the start minute's own jobs, once each"


def test_a_job_that_calls_sys_exit_is_recorded_and_the_rest_still_run():
    """A job's SystemExit ended the scheduler with code 0 and no traceback."""
    from datetime import UTC, datetime

    from src.scheduler import run_jobs

    seen = []

    def bail():
        raise SystemExit(0)

    ran = run_jobs(["a", "b"], datetime(2026, 11, 11, tzinfo=UTC),
                   {"a": bail, "b": lambda: 3},
                   lambda name, d, status, rows, msg: seen.append((name, status, rows, msg)))
    assert ran == ["a", "b"]
    assert seen == [("a", "error", None, "SystemExit(0)"), ("b", "ok", 3, None)]

