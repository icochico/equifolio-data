"""Heavy jobs run in a child process: their memory goes back to the OS when
they exit, and job_runs records them exactly as it records any other job."""
from __future__ import annotations

import os
import signal
from datetime import UTC, datetime

import pytest

from src import runtime
from src.scheduler import run_jobs

# Child targets: module-level, so a spawned process can import them.


def _rows(name, send):
    send.send(("ok", 42))
    send.close()


def _fails(name, send):
    try:
        raise ValueError(f"{name}: no ratings fitted")
    except Exception as exc:  # noqa: BLE001 - as runtime._isolated_job reports it
        send.send(("error", str(exc)))
    send.close()


def _killed(name, send):
    os.kill(os.getpid(), signal.SIGKILL)


def test_a_child_returns_its_row_count():
    assert runtime.run_isolated("compute:ratings", target=_rows) == 42


def test_a_child_error_is_recorded_with_its_own_text():
    rec = []
    runners = {"compute:ratings": lambda: runtime.run_isolated("compute:ratings", target=_fails)}
    run_jobs(["compute:ratings"], datetime(2026, 11, 9, 8, 30, tzinfo=UTC), runners,
             lambda *a: rec.append(a))
    assert rec[0][2:] == ("error", None, "compute:ratings: no ratings fitted")


def test_a_child_killed_for_memory_fails_the_job_and_says_so():
    with pytest.raises(RuntimeError, match=r"exited with code -9 .*out of memory"):
        runtime.run_isolated("compute:ratings", target=_killed)


def test_isolate_wraps_only_the_named_jobs(monkeypatch):
    def heavy():
        return 1

    def light():
        return 2

    monkeypatch.delenv("SCHEDULER_ISOLATED_JOBS", raising=False)
    out = runtime.isolate({"compute:ratings": heavy, "ops:health": light})
    assert out["ops:health"] is light
    assert out["compute:ratings"].func is runtime.run_isolated
    assert out["compute:ratings"].args == ("compute:ratings",)


def test_the_isolated_list_is_configurable(monkeypatch):
    monkeypatch.setenv("SCHEDULER_ISOLATED_JOBS", " compute:ratings, ")
    assert runtime.isolated_jobs() == ["compute:ratings"]
    monkeypatch.setenv("SCHEDULER_ISOLATED_JOBS", "")
    assert runtime.isolated_jobs() == []
    runners = {"compute:ratings": lambda: 1}
    assert runtime.isolate(runners) == runners


def test_the_price_marks_build_runs_in_a_process_of_its_own():
    """Killed for memory in the scheduler's own process, it took the scheduler
    with it, unrecorded: the catch-up owed its Sunday fire for a week and
    restarted into it about once a minute (75 times on 11 November 2026)."""
    assert "derive:price-marks" in runtime.isolated_jobs()


def test_every_default_isolated_job_is_a_wired_scheduled_job():
    wired = runtime.default_runners(pg_conn=object(), ch_client=object())
    assert set(runtime.isolated_jobs()) <= set(wired)


def test_the_real_child_builds_its_own_runners_and_reports_back(monkeypatch):
    """A name the child cannot wire comes back as that job's error."""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="nope:job: not runnable in a child process"):
        runtime.run_isolated("nope:job")


def test_only_the_polling_lanes_run_in_the_schedulers_own_process(monkeypatch):
    """On 22 December 2026 backfill:ownership-symbols, last run in September,
    passed 4 GB inside the scheduler: the kill took the scheduler with it, and
    each restart caught up straight into the same job. Any job but a poll can
    grow into that, so none of them runs here."""
    from src.scheduler import FAST_LANE, JOBS, LIVE_LANE

    monkeypatch.delenv("SCHEDULER_ISOLATED_JOBS", raising=False)
    assert set(JOBS) - set(runtime.isolated_jobs()) == set(FAST_LANE | LIVE_LANE)


def test_a_child_offers_itself_to_the_oom_killer_before_the_scheduler(tmp_path):
    at = tmp_path / "oom_score_adj"
    at.write_text("0")
    runtime.volunteer_for_oom_kill(str(at))
    assert at.read_text() == "1000"
    runtime.volunteer_for_oom_kill(str(tmp_path / "no" / "such"))  # macOS: no /proc


def test_the_real_child_volunteers_before_it_runs_its_job(monkeypatch):
    order = []

    class Pipe:
        def send(self, outcome):
            order.append(outcome[0])

        def close(self):
            pass

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(runtime, "volunteer_for_oom_kill", lambda: order.append("volunteer"))
    monkeypatch.setattr(runtime, "default_runners", lambda **k: {"x": lambda: 1})
    runtime._isolated_job("x", Pipe())
    assert order == ["volunteer", "ok"]
