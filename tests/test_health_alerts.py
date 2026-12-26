"""Pipeline health SLAs + alert dispatch (state-change only)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from src.api import alerts, health

NOW = datetime(2026, 8, 3, 12, 0, tzinfo=UTC)


def _row(job, status="ok", message=None):
    return {"job": job, "last_status": status, "last_rows": 1,
            "last_finished": "x", "message": message}


def test_realtime_poller_goes_stale_far_sooner_than_nightly_jobs():
    rows = [_row("ingest:realtime"), _row("ingest:edgar")]
    # both last succeeded 45 minutes ago
    succ = {"ingest:realtime": NOW - timedelta(minutes=45),
            "ingest:edgar": NOW - timedelta(minutes=45)}
    rep = health.evaluate(rows, succ, now=NOW)
    by_job = {c["job"]: c for c in rep["checks"]}

    # 45m breaches the poller's 30m budget but is fine for a nightly job
    assert by_job["ingest:realtime"]["state"] == "stale"
    assert by_job["ingest:edgar"]["state"] == "ok"
    assert rep["healthy"] is False and rep["status"] == "degraded"


def test_failing_job_outranks_stale_and_sets_status():
    rows = [_row("ingest:eod", status="error", message="boom"), _row("ingest:realtime")]
    succ = {"ingest:eod": NOW - timedelta(minutes=5),
            "ingest:realtime": NOW - timedelta(hours=3)}
    rep = health.evaluate(rows, succ, now=NOW)

    assert rep["status"] == "failing"
    assert rep["checks"][0]["job"] == "ingest:eod"      # most severe first
    assert rep["checks"][0]["detail"] == "boom"
    assert {c["job"] for c in rep["problems"]} == {"ingest:eod", "ingest:realtime"}


def test_never_run_is_unknown_and_healthy_when_all_ok():
    rep = health.evaluate([_row("ingest:fx")], {}, now=NOW)
    assert rep["checks"][0]["state"] == "unknown"

    ok = health.evaluate([_row("ingest:fx")], {"ingest:fx": NOW}, now=NOW)
    assert ok["healthy"] is True and ok["status"] == "ok" and ok["problems"] == []


def test_expected_jobs_with_no_history_are_reported_not_omitted():
    # a scheduler that never started records nothing -> must NOT look healthy
    rep = health.evaluate([], {}, now=NOW,
                          expected=["ingest:realtime", "compute:metrics"])
    assert rep["healthy"] is False
    assert {c["job"] for c in rep["checks"]} == {"ingest:realtime", "compute:metrics"}
    assert all(c["state"] == "unknown" for c in rep["checks"])

    # a job that HAS run isn't duplicated by the expected list
    rep2 = health.evaluate([_row("ingest:fx")], {"ingest:fx": NOW}, now=NOW,
                           expected=["ingest:fx"])
    assert len(rep2["checks"]) == 1 and rep2["healthy"] is True


def test_retired_job_history_is_not_a_problem_when_expected_is_given():
    rows = [_row("ingest:fx"), _row("news:earnings-comment", status="error", message="boom"),
            _row("news:retired-old")]
    succ = {"ingest:fx": NOW, "news:earnings-comment": NOW - timedelta(days=30),
            "news:retired-old": NOW - timedelta(days=30)}
    rep = health.evaluate(rows, succ, now=NOW, expected=["ingest:fx"])
    assert [c["job"] for c in rep["checks"]] == ["ingest:fx"]
    assert rep["healthy"] is True and rep["status"] == "ok" and rep["problems"] == []


def test_the_ended_options_feed_is_not_asked_and_does_not_mark_health_red():
    """Cboe has refused the job since 18 November 2026: three failed runs a
    weekday, each a failing check, for data that is not coming back."""
    from src.scheduler import JOBS

    job = "ingest:options-sentiment"
    assert job not in JOBS
    rep = health.evaluate([_row(job, "error", "HTTP Error 403: Forbidden")],
                          {job: NOW - timedelta(days=38)}, now=NOW, expected=list(JOBS))
    assert job not in {c["job"] for c in rep["checks"]}


def test_changed_states_only_reports_transitions():
    checks = [{"job": "a", "state": "failing"}, {"job": "b", "state": "ok"}]
    # 'a' was already failing -> not re-reported; 'b' recovered -> reported
    changed = alerts.changed_states(checks, {"a": "failing", "b": "stale"})
    assert [c["job"] for c in changed] == ["b"]
    # first sighting of both
    assert len(alerts.changed_states(checks, {})) == 2


def test_format_alert_wording():
    assert ":rotating_light:" in alerts.format_alert({"job": "x", "state": "failing",
                                                      "detail": "boom"})
    assert ":warning:" in alerts.format_alert({"job": "x", "state": "stale",
                                               "detail": "old"})
    assert "recovered" in alerts.format_alert({"job": "x", "state": "ok"})


def test_dispatch_alerts_on_change_and_suppresses_repeats(monkeypatch):
    sent: list[str] = []
    monkeypatch.setattr(alerts, "post_webhook", lambda text, url=None, timeout=10:
                        (sent.append(text) or True))
    alerts.save_state({})   # clean slate (in-memory: no REDIS_URL under test)

    report = {"checks": [{"job": "ingest:realtime", "state": "stale", "detail": "old"}]}
    assert len(alerts.dispatch(report)) == 1        # new incident -> alert
    assert len(alerts.dispatch(report)) == 0        # unchanged -> silent

    recovered = {"checks": [{"job": "ingest:realtime", "state": "ok"}]}
    msgs = alerts.dispatch(recovered)
    assert len(msgs) == 1 and "recovered" in msgs[0]


def test_dispatch_skips_recovery_for_never_alerted_job(monkeypatch):
    monkeypatch.setattr(alerts, "post_webhook", lambda *a, **k: True)
    alerts.save_state({})
    assert alerts.dispatch({"checks": [{"job": "fresh", "state": "ok"}]}) == []


def test_post_webhook_noop_without_url(monkeypatch):
    monkeypatch.delenv("ALERT_WEBHOOK_URL", raising=False)
    assert alerts.post_webhook("hi") is False


def test_health_endpoint_admin_gated(monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from src.api import deps
    from src.api.main import app

    monkeypatch.setenv("ADMIN_TOKEN", "s3cret")
    monkeypatch.setattr("src.db.pg.job_status", lambda conn: [_row("ingest:realtime")])
    monkeypatch.setattr("src.db.pg.last_success_map",
                        lambda conn: {"ingest:realtime": datetime.now(UTC)})
    client = TestClient(app)
    assert client.get("/v1/admin/health").status_code == 401

    app.dependency_overrides[deps.get_pg] = lambda: object()
    try:
        r = client.get("/v1/admin/health", headers={"X-Admin-Token": "s3cret"})
    finally:
        app.dependency_overrides.pop(deps.get_pg, None)
    assert r.status_code == 200
    d = r.json()
    # the poller that ran is ok; the other scheduled jobs have no history yet
    by_job = {c["job"]: c["state"] for c in d["checks"]}
    assert by_job["ingest:realtime"] == "ok"
    assert d["healthy"] is False and set(d["counts"]) <= {"ok", "unknown"}


def test_a_weekly_job_is_not_stale_between_its_runs():
    from datetime import UTC, datetime

    from src.api.health import evaluate

    def state(now, ok):
        rep = evaluate([{"job": "ingest:narrative", "status": "ok"}], {"ingest:narrative": ok}, now=now)
        return rep["checks"][0]["state"]

    sunday = datetime(2026, 12, 20, 15, 0, tzinfo=UTC)
    assert state(datetime(2026, 12, 25, 12, 0, tzinfo=UTC), sunday) == "ok"        # Friday
    assert state(datetime(2026, 12, 27, 20, 0, tzinfo=UTC), sunday) == "ok"        # due today, still running
    assert state(datetime(2026, 12, 29, 12, 0, tzinfo=UTC), sunday) == "stale"     # Sunday's run was missed


def test_an_alert_that_did_not_go_out_is_sent_again(monkeypatch):
    up = [False]
    sent = []
    monkeypatch.setenv("ALERT_WEBHOOK_URL", "https://hooks.example/x")
    monkeypatch.setattr(alerts, "post_webhook", lambda text, url=None, timeout=10: up[0] and (sent.append(text) or True))
    alerts.save_state({"ingest:eod": "ok"})
    report = {"checks": [{"job": "ingest:eod", "state": "failing", "detail": "x"}]}
    assert alerts.dispatch(report) == []
    up[0] = True
    assert len(alerts.dispatch(report)) == 1 and alerts.dispatch(report) == []
