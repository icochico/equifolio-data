"""Cross-sectional scoring engine: compile the opinionated composite scores to
ClickHouse SQL.

Two kinds (declared in metrics/registry/scores.yaml):

- percentile: each component metric is percentile-ranked WITHIN the universe for
  each snapshot QUARTER (fiscal ends are shifted 45 days and truncated, so a
  31 July year-end ranks beside 30 June ones rather than against the four other
  companies sharing its exact date), oriented by weight sign (negative weight => 1 - percentile,
  i.e. the factor is bad), then combined with ABS weights. Present weights are
  renormalized so a company missing a component isn't unfairly penalized. Reads
  the long `metric_values(symbol, metric, dt, period_type, value)` store: one
  value a metric and date, and at a company's newest date the prior quarter's
  for a component its earnings release does not give.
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


#: A metric is stored on up to three grids at one date (a fiscal year end has
#: its quarter, its trailing year and its year). Each was ranked and weighed, so
#: margins counted up to three times against a metric kept on one grid, as ROIC is.
_GRID = "multiIf(period_type = 'ttm', 0, period_type = 'annual', 1, 2)"


def _components(metrics: list[str], source: str) -> str:
    """CTE `one`: each component's value, once a symbol and date."""
    ids = _quote_list(metrics)
    return (
        f"held AS (\n"
        f"    SELECT symbol, metric, dt, argMin(value, {_GRID}) AS v\n"
        # isFinite, not IS NOT NULL: a not-meaningful period is stored as NaN
        # (compute._insert_metric) and must not take a rank.
        f"    FROM {source} WHERE isFinite(value) AND metric IN ({ids})\n"
        f"    GROUP BY symbol, metric, dt\n"
        f"),\n"
        # An earnings release has no cash flow and often no debt, so until the
        # 10-Q its quarter lacks ROIC: NVIDIA's moat fell from 80.7 to 75.5 on a
        # record quarter. The quarter before stands in. A component stored as
        # NaN is known not to mean anything, and nothing stands in for it.
        f"one AS (\n"
        f"    SELECT symbol, metric, dt, v AS value FROM held\n"
        f"    UNION ALL\n"
        f"    SELECT symbol, metric, newest AS dt, last AS value\n"
        f"    FROM (\n"
        f"        SELECT symbol, metric, max(dt) AS seen, argMax(value, (dt, -{_GRID})) AS last\n"
        f"        FROM {source} WHERE metric IN ({ids}) GROUP BY symbol, metric\n"
        f"    ) AS l\n"
        f"    INNER JOIN (SELECT symbol, max(dt) AS newest FROM held GROUP BY symbol) AS n USING symbol\n"
        f"    WHERE seen < newest AND seen >= newest - 100 AND isFinite(last)\n"
        f"),\n"
    )


def _percentile_score(score_id: str, weights: dict[str, float],
                      source: str = "metric_values") -> str:
    metrics = list(weights)
    return (
        f"-- {score_id}: cross-sectional percentile blend (0..100)\n"
        f"WITH {_components(metrics, source)}"
        f"ranked AS (\n"
        f"    SELECT symbol, dt, metric, value,\n"
        f"        toStartOfQuarter(dt + INTERVAL 45 DAY) AS bucket,\n"
        # Ranked within a QUARTER BUCKET, not an exact date.
        #
        # Partitioning on `dt` alone ranked a company only against others whose
        # fiscal period ended on precisely the same day. Most filers use a
        # calendar quarter-end, so they landed in cohorts of thousands — but
        # anyone with an unusual year-end was ranked against a handful, where
        # `(rank-1)/(count-1)` can only return 0 or 1. NVIDIA's period ends
        # 25 January and was scored against TWO other companies, so its growth
        # percentile was a coin flip; it scored 70 while Lumentum, growing
        # revenue a fifth as fast with EPS shrinking 48% a year, scored 100.
        #
        # Shifting by 45 days before truncating groups each fiscal end with the
        # calendar quarter it actually reports on: 31 July and 27 June both join
        # the 30 June cohort, and 25 January joins 31 December.
        f"        (rank() OVER (PARTITION BY metric, bucket ORDER BY value ASC) - 1)\n"
        f"          / nullIf(count() OVER (PARTITION BY metric, bucket) - 1, 0) AS pctile\n"
        f"    FROM one\n"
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


def _avg_score(score_id: str, weights: dict[str, float], wide: str = "scores_wide") -> str:
    terms = " + ".join(f"{w} * {m}" for m, w in weights.items())
    return (
        f"-- {score_id}: weighted average of sub-scores (0..100)\n"
        f"SELECT symbol, dt,\n"
        f"    round({terms}, 1) AS {score_id}\n"
        f"FROM {wide}\n"
        f"ORDER BY symbol, dt"
    )


def render_score(score_id: str, reg: R.Registry | None = None, *,
                 source: str = "metric_values", wide: str = "scores_wide") -> str:
    """`source` is the table percentile scores rank, `wide` the relation
    average scores read (a table or a parenthesised subquery): a staged
    rebuild scores its build table before it is swapped in."""
    reg = reg or R.load()
    m = reg.metrics[score_id]
    weights = m.raw.get("weights") or {}
    kind = m.raw.get("kind", "percentile")
    if not weights:
        raise ValueError(f"{score_id}: missing `weights`")
    return (_avg_score(score_id, weights, wide) if kind == "avg"
            else _percentile_score(score_id, weights, source))


def score_ids(reg: R.Registry | None = None) -> list[str]:
    reg = reg or R.load()
    return [mid for mid, m in reg.metrics.items() if m.category == "scores"]


if __name__ == "__main__":
    sid = sys.argv[1] if len(sys.argv) > 1 else "financial_health_score"
    print(f"# score ids: {', '.join(score_ids())}\n")
    print(render_score(sid))
