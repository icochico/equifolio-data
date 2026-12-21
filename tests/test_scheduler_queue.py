"""The queue behind the sequential lanes: order, retries, the late-feed reload."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from src.scheduler import (
    JOBS,
    LOAD_CHAIN,
    LaneQueue,
    Schedule,
    catch_up,
    live_lane,
    price_lane,
    split_lanes,
)

SUN = frozenset({6})


def at(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=UTC)  # 20 December 2026 is a Sunday


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


def _queue(jobs, runners, now, **kw):
    log = []
    clock = Clock(now)
    q = LaneQueue(jobs, runners, lambda *a: log.append((a[0], a[2])), clock=clock, **kw)
    return q, clock, log


def _drain(q):
    ran = []
    while (name := q.step()) is not None:
        ran.append(name)
    return ran


def test_interval_jobs_never_wait_on_a_sequential_lane():
    """From 10 November to 21 December 2026 the slow lane never got through its
    startup catch-up, so the news pollers and the health check in it never ran."""
    slow, fast = split_lanes()
    assert not [n for n, s in {**slow, **price_lane()}.items() if s.every_minutes]
    assert set(live_lane()) == {"news:filings", "news:macro", "news:gdelt", "ops:health"}
    assert set(price_lane()) == {"ingest:eod", "ingest:eod-settle"}
    assert not set(live_lane()) & set(fast)


def test_catch_up_runs_in_the_order_the_jobs_were_due():
    """load:all sits before ingest:8k in JOBS; run in that order the load
    missed the 8-Ks fetched right after it."""
    jobs = {"load:all": Schedule(hour=7), "ingest:8k": Schedule(hour=2),
            "ingest:edgar": Schedule(hour=3), "evening": Schedule(hour=22)}
    q, _, _ = _queue(jobs, {n: lambda: 1 for n in jobs}, at(21, 15))
    q.seed({n: at(1, 0) for n in jobs})
    assert _drain(q) == ["evening", "ingest:8k", "ingest:edgar", "load:all"]


def test_a_daily_job_due_mid_catch_up_goes_ahead_of_the_weekly_backlog():
    jobs = {"w1": Schedule(hour=6, weekdays=SUN), "w2": Schedule(hour=7, weekdays=SUN),
            "daily": Schedule(hour=16)}
    q, clock, _ = _queue(jobs, {n: lambda: 1 for n in jobs}, at(21, 15))
    q.seed({"w1": at(1, 0), "w2": at(1, 0), "daily": at(20, 16, 5)})
    assert q.step() == "w1"
    clock.now = at(21, 18)          # w1 took three hours
    assert _drain(q) == ["daily", "w2"]


def test_a_long_sleep_owes_each_job_once():
    jobs = {"daily": Schedule(hour=4)}
    q, clock, _ = _queue(jobs, {"daily": lambda: 1}, at(14, 5))
    q.seed({"daily": at(14, 4, 1)})
    assert q.step() is None
    clock.now = at(18, 9)
    assert _drain(q) == ["daily"]


def test_a_failed_daily_job_is_retried_with_backoff_then_given_up_until_its_next_fire():
    jobs = {"d": Schedule(hour=4)}
    q, clock, log = _queue(jobs, {"d": lambda: 1 / 0}, at(21, 4))
    q.seed({"d": at(20, 4, 1)})
    assert _drain(q) == ["d"]
    clock.now += timedelta(minutes=29)
    assert q.step() is None
    clock.now += timedelta(minutes=1)
    assert q.step() == "d"
    clock.now += timedelta(hours=2)
    assert q.step() == "d"
    clock.now += timedelta(hours=12)
    assert q.step() is None, "three runs, then its next fire"
    clock.now = at(22, 4)
    assert q.step() == "d"
    assert log == [("d", "error")] * 4


def test_a_failed_friday_job_is_owed_on_monday():
    """DNS failed ingest:fx on a Friday; the 24-hour window forgot it by Monday."""
    jobs = {"fx": Schedule(hour=16, weekdays=frozenset({0, 1, 2, 3, 4}))}
    now = at(21, 9)                                        # Monday
    assert catch_up(now, {"fx": at(17, 16, 1)}, jobs) == ["fx"]
    assert catch_up(now, {"fx": at(18, 16, 1)}, jobs) == []
    assert catch_up(now, {"fx": None}, jobs) == []


def test_a_feed_that_lands_after_the_load_has_run_queues_the_load_again():
    jobs = {n: JOBS[n] for n in ("ingest:8k", *LOAD_CHAIN)}
    fail = [True]

    def eightk():
        if fail.pop() if fail else False:
            raise OSError("Name or service not known")
        return 5

    runners = {n: (lambda: 1) for n in jobs} | {"ingest:8k": eightk}
    q, clock, _ = _queue(jobs, runners, at(22, 9))
    q.seed({n: at(21, 9) for n in jobs})
    assert _drain(q) == ["ingest:8k", *LOAD_CHAIN]
    clock.now += timedelta(minutes=30)
    assert _drain(q) == ["ingest:8k", *LOAD_CHAIN]


def test_a_feed_on_time_does_not_load_twice():
    jobs = {n: JOBS[n] for n in ("ingest:8k", *LOAD_CHAIN)}
    q, clock, _ = _queue(jobs, {n: lambda: 1 for n in jobs}, at(22, 2))
    q.seed({"ingest:8k": at(21, 3), **{n: at(21, 9) for n in LOAD_CHAIN}})
    assert _drain(q) == ["ingest:8k"]
    clock.now = at(22, 9)
    assert _drain(q) == list(LOAD_CHAIN)


def test_the_price_lane_hands_a_late_run_to_the_lane_that_loads():
    slow, _, _ = _queue({n: JOBS[n] for n in LOAD_CHAIN},
                        {n: lambda: 1 for n in LOAD_CHAIN}, at(22, 12))
    slow.seed({n: at(22, 9) for n in LOAD_CHAIN})
    assert slow.step() is None
    price, _, _ = _queue({"ingest:eod-settle": JOBS["ingest:eod-settle"]},
                         {"ingest:eod-settle": lambda: 9}, at(22, 12), loader=slow)
    price.seed({"ingest:eod-settle": at(19, 6)})
    assert price.step() == "ingest:eod-settle"
    assert _drain(slow) == list(LOAD_CHAIN)
    price.owe("ingest:eod-settle", at(22, 5))
    slow.seed({n: at(20, 9) for n in LOAD_CHAIN})
    price.step()
    assert _drain(slow) == list(LOAD_CHAIN), "already owed: queued once"


def test_an_unwired_job_is_dropped_not_looped_on():
    q, _, log = _queue({"x": Schedule(hour=4)}, {}, at(21, 5))
    q.seed({"x": at(19, 4)})
    assert q.step() is None and log == []
