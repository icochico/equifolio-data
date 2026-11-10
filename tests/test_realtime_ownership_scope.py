"""The real-time poller refreshes the ownership family a poll's filings feed,
and the 13F family at most once per INSTITUTIONAL_REFRESH_S.

Any Form 4 used to recompute every ownership metric over the universe,
13F flows included: ~240 runs a week of 50-60 s and up to 4 GiB each."""
from __future__ import annotations

import pytest

from src import runtime
from src.load import compute


def _family(dataset: str) -> set[str]:
    return set(compute.ownership_metric_ids(datasets=[dataset]))


def test_each_ownership_dataset_feeds_its_own_family():
    insider, inst, activist = (_family(d) for d in runtime.OWNERSHIP_DATASETS)
    assert "insider_buy_sell_ratio" in insider and "institutional_net_flow" in inst
    assert "activist_ownership_pct" in activist
    assert not (insider & inst or insider & activist or inst & activist)
    assert insider | inst | activist == set(compute.ownership_metric_ids())


class _Runs(list):
    clock: dict


@pytest.fixture
def runs(monkeypatch):
    """The metrics each materialize was asked for; every one is produced."""
    out = _Runs()

    def fake(client, as_of=None, metrics=None, produced=None, **kw):
        out.append(set(metrics))
        if produced is not None:
            produced.update(metrics)
        return len(metrics)

    monkeypatch.setattr("src.load.compute.materialize", fake)
    monkeypatch.setattr(runtime, "_institutional", {"at": None, "pending": False})
    clock = {"t": 10_000.0}
    monkeypatch.setattr(runtime.time, "monotonic", lambda: clock["t"])
    out.clock = clock
    return out


def test_a_form_4_refreshes_the_insider_family_only(runs):
    runtime._refresh_ownership(object(), "2026-11-09", ["insider_transactions"])
    assert runs == [_family("insider_transactions")]


def test_a_13d_refreshes_the_activist_family_only(runs):
    runtime._refresh_ownership(object(), "2026-11-09", ["activist_positions", "financials_std"])
    assert runs == [_family("activist_positions")]


def test_fundamentals_alone_refresh_no_ownership_metric(runs):
    runtime._refresh_ownership(object(), "2026-11-09", ["financials_std", "proforma_revenue"])
    assert runs == []


def test_13f_refreshes_at_most_once_per_interval_and_never_drops_one(runs):
    inst = _family("institutional_holdings")
    runtime._refresh_ownership(object(), "2026-11-09", ["institutional_holdings"])
    assert runs == [inst], "the first 13F after a start runs at once"

    runs.clock["t"] += 300
    runtime._refresh_ownership(object(), "2026-11-09",
                               ["institutional_holdings", "insider_transactions"])
    assert runs[-1] == _family("insider_transactions"), "the 13F waits; the Form 4 does not"
    assert runtime._institutional["pending"]

    runs.clock["t"] += runtime.INSTITUTIONAL_REFRESH_S
    runtime._refresh_ownership(object(), "2026-11-09", [])
    assert runs[-1] == inst, "the waiting 13F runs on the first poll after the interval"
    assert not runtime._institutional["pending"]

    runs.clock["t"] += runtime.INSTITUTIONAL_REFRESH_S
    runtime._refresh_ownership(object(), "2026-11-09", [])
    assert len(runs) == 3, "nothing waiting, nothing run"


def test_a_failed_13f_metric_keeps_the_refresh_pending(runs, monkeypatch):
    def partial(client, as_of=None, metrics=None, produced=None, **kw):
        produced.update(set(metrics) - {"institutional_net_flow"})
        return len(metrics) - 1

    monkeypatch.setattr("src.load.compute.materialize", partial)
    runtime._refresh_ownership(object(), "2026-11-09", ["institutional_holdings"])
    assert runtime._institutional["pending"]


def test_a_quiet_poll_runs_a_13f_refresh_that_came_due(runs, monkeypatch):
    monkeypatch.setenv("REALTIME_FORMS", "13F-HR")
    monkeypatch.setattr("src.ingest.realtime.fetch_current", lambda form, count, start=0: [])
    monkeypatch.setattr(runtime, "_institutional", {"at": 0.0, "pending": True})
    assert runtime._ingest_realtime(object(), "2026-11-09", ch_client=object()) == 0
    assert runs == [_family("institutional_holdings")]
