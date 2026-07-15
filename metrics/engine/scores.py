"""Cross-sectional scoring engine: compile the opinionated composite scores to
ClickHouse SQL.

Two kinds (declared in metrics/registry/scores.yaml):

- percentile: each component metric is percentile-ranked WITHIN the universe for
  each snapshot date, oriented by weight sign (negative weight => 1 - percentile,
  i.e. the factor is bad), then combined with ABS weights. Present weights are
  renormalized so a company missing a component isn't unfairly penalized. Reads
  the long `metric_values(symbol, metric, dt, value)` store.
- avg: a weighted average of other scores (already 0..100), read from a
  `scores_wide(symbol, dt, <score columns>)` relation. A second pass.

Run:  python metrics/engine/scores.py                 # financial_health_score
      python metrics/engine/scores.py compounder_score
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import registry as R  # noqa: E402


def _quote_list(items: list[str]) -> str:
    return ", ".join(f"'{i}'" for i in items)


def _multiif_weights(weights: dict[str, float]) -> str:
    arms = "".join(f"metric = '{m}', {abs(w)}, " for m, w in weights.items())
    return f"multiIf({arms}0)"


def _multiif_orient(weights: dict[str, float]) -> str:
    neg = [m for m, w in weights.items() if w < 0]
    if not neg:
        return "pctile"
    return f"multiIf(metric IN ({_quote_list(neg)}), 1 - pctile, pctile)"


def _percentile_score(score_id: str, weights: dict[str, float]) -> str:
    metrics = list(weights)
    return (
        f"-- {score_id}: cross-sectional percentile blend (0..100)\n"
        f"WITH ranked AS (\n"
        f"    SELECT symbol, dt, metric, value,\n"
        f"        (rank() OVER (PARTITION BY metric, dt ORDER BY value ASC) - 1)\n"
        f"          / nullIf(count() OVER (PARTITION BY metric, dt) - 1, 0) AS pctile\n"
        f"    FROM metric_values\n"
        f"    WHERE value IS NOT NULL AND metric IN ({_quote_list(metrics)})\n"
        f")\n"
        f"SELECT symbol, dt,\n"
        f"    round(100 * sum(w * p) / nullIf(sum(w), 0), 1) AS {score_id}\n"
        f"FROM (\n"
        f"    SELECT symbol, dt, {_multiif_weights(weights)} AS w, {_multiif_orient(weights)} AS p\n"
        f"    FROM ranked\n"
        f")\n"
        f"GROUP BY symbol, dt\n"
        f"ORDER BY symbol, dt"
    )


def _avg_score(score_id: str, weights: dict[str, float]) -> str:
    terms = " + ".join(f"{w} * {m}" for m, w in weights.items())
    return (
        f"-- {score_id}: weighted average of sub-scores (0..100)\n"
        f"SELECT symbol, dt,\n"
        f"    round({terms}, 1) AS {score_id}\n"
        f"FROM scores_wide\n"
        f"ORDER BY symbol, dt"
    )


def render_score(score_id: str, reg: R.Registry | None = None) -> str:
    reg = reg or R.load()
    m = reg.metrics[score_id]
    weights = m.raw.get("weights") or {}
    kind = m.raw.get("kind", "percentile")
    if not weights:
        raise ValueError(f"{score_id}: missing `weights`")
    return _avg_score(score_id, weights) if kind == "avg" else _percentile_score(score_id, weights)


def score_ids(reg: R.Registry | None = None) -> list[str]:
    reg = reg or R.load()
    return [mid for mid, m in reg.metrics.items() if m.category == "scores"]


if __name__ == "__main__":
    sid = sys.argv[1] if len(sys.argv) > 1 else "financial_health_score"
    print(f"# score ids: {', '.join(score_ids())}\n")
    print(render_score(sid))
