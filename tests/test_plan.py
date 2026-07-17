"""Materialization plan covers every metric with exactly one producer."""
from __future__ import annotations

import plan as P
import registry as R


def test_every_metric_has_one_producer() -> None:
    reg = R.load()
    plan = P.classify(reg)
    assert set(plan) == set(reg.metrics)
    assert all(meta["producer"] != "UNASSIGNED" for meta in plan.values())


def test_producers_partition_the_registry() -> None:
    reg = R.load()
    plan = P.classify(reg)
    counts: dict[str, int] = {}
    for meta in plan.values():
        counts[meta["producer"]] = counts.get(meta["producer"], 0) + 1
    # 8 scores; every other metric has exactly one non-score producer
    # (auto arithmetic, fundamental executor, or price executor).
    assert counts["score"] == 8
    non_score = counts["auto"] + counts["executor"] + counts["price"]
    assert non_score == len(reg.metrics) - 8
    assert "UNASSIGNED" not in counts


def test_dependencies_precede_dependents() -> None:
    reg = R.load()
    order = P.ordered(reg)
    pos = {m: i for i, m in enumerate(order)}
    for mid, m in reg.metrics.items():
        for dep in m.metric_deps():
            assert pos[dep] < pos[mid]
