"""Materialization plan: assign every registry metric to its producer and emit
the build in dependency order. The capstone that ties registry -> auto-compiler /
executors / scoring engine into one runnable pipeline, and proves full coverage.

Producers:
  auto      compile_sql inlines pure arithmetic over the fact-wide relation.
  executor  a hand-written window/ASOF/grid query in executors.py.
  score     scores.py cross-sectional percentile / avg blend.

Pipeline stages (each reads the prior stage's output):
  0  financials_std (normalization) -> financials_q/_a + fundamentals_snapshot
  1  auto + executor metrics        -> metric_values
  2  percentile scores (metric_values) -> scores_wide
  3  compounder (avg over scores_wide)

Run:  python metrics/engine/plan.py          # manifest + coverage assertion
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import registry as R  # noqa: E402
import scores as SC  # noqa: E402
from compile_sql import is_compilable  # noqa: E402
from executors import EXECUTORS  # noqa: E402
from price_executors import PRICE_EXECUTORS  # noqa: E402


def classify(reg: R.Registry) -> dict[str, dict]:
    cache: dict[str, bool] = {}
    scored = set(SC.score_ids(reg))
    plan: dict[str, dict] = {}
    for mid, m in reg.metrics.items():
        if mid in scored:
            producer, stage = "score", (3 if m.raw.get("kind") == "avg" else 2)
        elif mid in EXECUTORS:
            producer, stage = "executor", 1
        elif mid in PRICE_EXECUTORS:
            producer, stage = "price", 1  # window SQL over the daily `prices` series
        elif is_compilable(mid, reg, cache):
            producer, stage = "auto", 1
        else:
            producer, stage = "UNASSIGNED", -1
        plan[mid] = {"producer": producer, "stage": stage}
    return plan


def ordered(reg: R.Registry) -> list[str]:
    return R.topo_order(reg)


def main() -> int:
    reg = R.load()
    plan = classify(reg)
    order = ordered(reg)

    counts: dict[str, int] = {}
    for meta in plan.values():
        counts[meta["producer"]] = counts.get(meta["producer"], 0) + 1
    print("producers:", ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))

    unassigned = [m for m, meta in plan.items() if meta["producer"] == "UNASSIGNED"]
    print(f"coverage: {len(reg.metrics) - len(unassigned)}/{len(reg.metrics)}")

    print("\n# build order (dependency-sorted):")
    for stage in (1, 2, 3):
        stage_ms = [m for m in order if plan[m]["stage"] == stage]
        label = {1: "metric_values (auto+executor)", 2: "scores_wide (percentile)",
                 3: "compounder (avg)"}[stage]
        print(f"  stage {stage} -> {label}: {len(stage_ms)} metrics")

    if unassigned:
        print("\nUNASSIGNED:", unassigned)
        return 1
    print("\nOK: every metric has exactly one producer.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
