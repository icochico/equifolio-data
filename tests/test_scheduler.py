"""Scheduler core: schedule matching, due-selection, tick dispatch + recording."""
from __future__ import annotations

from datetime import datetime

from src.scheduler import Schedule, due, tick

TUE_2230 = datetime(2026, 7, 14, 22, 30)  # a Tuesday
SAT_2230 = datetime(2026, 7, 18, 22, 30)  # a Saturday
SUN_0600 = datetime(2026, 7, 19, 6, 0)    # a Sunday


def test_weekday_schedule_matches_only_on_weekdays():
    eod = Schedule(hour=22, minute=30, weekdays=frozenset({0, 1, 2, 3, 4}))
    assert eod.matches(TUE_2230)
    assert not eod.matches(SAT_2230)   # weekend excluded
    assert not eod.matches(datetime(2026, 7, 14, 22, 31))  # wrong minute


def test_due_selects_the_eod_ingest_on_a_weekday_evening():
    assert due(TUE_2230) == ["ingest:eod"]
    assert due(SAT_2230) == []                     # eod skips weekends
    assert due(SUN_0600) == ["ingest:symbols"]     # weekly symbol refresh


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
