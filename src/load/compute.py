"""Materialize the metric registry into the ClickHouse `metric_values` serving
store — the step that turns the engine from "generates SQL" into "serves data".

Pipeline (all server-side INSERT ... SELECT, no data leaves ClickHouse):
  1. Build base relation VIEWs from the loaded silver tables:
       facts_wide      PIT-resolved pivot of financials_std (argMax by filed),
                       one row per (symbol, period_end, period_type) with fact cols
       financials_q/a  facts_wide filtered to quarterly / annual (executors read these)
       prices          eod_bars, for the price-derived executors
  2. For each metric in dependency order, run its producer's SQL and insert the
     result as long rows (symbol, metric, dt, period_type, value):
       auto     -> compile_sql.inline over facts_wide
       executor -> executors.EXECUTORS[id]() over financials_q/a
       price    -> price_executors.PRICE_EXECUTORS[id]() over prices
  3. Percentile scores (read metric_values) -> metric_values.
  4. scores_wide view over those -> average scores (compounder).

Valuation (Tier 2) metrics that need the price×fundamentals grid
(`fundamentals_snapshot`) are skipped until an equity price feed exists.
"""
from __future__ import annotations

import os
import sys

_ENGINE = os.path.join(os.path.dirname(__file__), "..", "..", "metrics", "engine")
sys.path.insert(0, _ENGINE)

import compile_sql as C  # noqa: E402
import registry as R  # noqa: E402
import scores as SC  # noqa: E402
from executors import EXECUTORS  # noqa: E402
from plan import classify  # noqa: E402
from price_executors import PRICE_EXECUTORS  # noqa: E402


def _facts_wide_sql(reg: R.Registry) -> str:
    facts = list(reg.facts)
    cols = ",\n".join(f"    anyIf(v, field = '{f}') AS {f}" for f in facts)
    return (
        "SELECT symbol, period_end, period_type,\n" + cols + "\n"
        "FROM (\n"
        "    SELECT symbol, period_end, period_type, field, argMax(value, filed) AS v\n"
        "    FROM financials_std\n"
        "    GROUP BY symbol, period_end, period_type, field\n"
        ")\n"
        "GROUP BY symbol, period_end, period_type\n"
        # drop phantom quarters (dei cover-page dates with no income statement),
        # which otherwise pollute the latest-value pick with mismatched ratios.
        "HAVING revenue IS NOT NULL"
    )


def build_views(client, reg: R.Registry) -> None:
    client.command(f"CREATE OR REPLACE VIEW facts_wide AS {_facts_wide_sql(reg)}")
    client.command("CREATE OR REPLACE VIEW financials_q AS "
                   "SELECT * FROM facts_wide WHERE period_type = 'quarterly'")
    client.command("CREATE OR REPLACE VIEW financials_a AS "
                   "SELECT * FROM facts_wide WHERE period_type = 'annual'")
    client.command("CREATE OR REPLACE VIEW prices AS "
                   "SELECT symbol, dt, close, adj_close, high, low, volume FROM eod_bars")


def _insert_metric(mid: str, reg: R.Registry, producer: str, as_of: str) -> str | None:
    if reg.metrics[mid].source_inputs():
        # ownership aggregations (13F/Form4/13D-G): PIT-bound to as_of. Institutional
        # metrics carry period_end (a series); insider/activist are as-of snapshots.
        if producer != "executor":
            return None
        sql = EXECUTORS[mid]().replace("{as_of}", f"toDate('{as_of}')")
        if "period_end" in sql:
            date, ptype = "period_end", "'quarterly'"
        else:
            date, ptype = f"toDate('{as_of}')", "'snapshot'"
    elif producer == "price":
        sql, date, ptype = PRICE_EXECUTORS[mid](), "dt", "'daily'"
    elif producer == "executor":
        sql = EXECUTORS[mid]()
        date = "period_end"
        ptype = "'annual'" if "financials_a" in sql else "'quarterly'"
    elif producer == "auto":
        sql = (f"SELECT symbol, period_end, period_type, "
               f"round({C.inline(mid, reg)}, 4) AS {mid} FROM facts_wide AS f")
        date, ptype = "period_end", "period_type"
    else:
        return None
    if "fundamentals_snapshot" in sql:
        return None  # valuation grid not built yet (needs equity price feed)
    return (
        "INSERT INTO metric_values (symbol, metric, dt, period_type, value)\n"
        f"SELECT symbol, '{mid}' AS metric, {date} AS dt, {ptype} AS period_type, "
        f"{mid} AS value\nFROM (\n{sql}\n)\n"
        f"WHERE {mid} IS NOT NULL AND isFinite({mid}){_INSERT_SETTINGS}"
    )


# a metric's history spans >100 monthly partitions of metric_values in one block
_INSERT_SETTINGS = "\nSETTINGS max_partitions_per_insert_block = 100000"


def _insert_score(sid: str, reg: R.Registry) -> str:
    return (
        "INSERT INTO metric_values (symbol, metric, dt, period_type, value)\n"
        f"SELECT symbol, '{sid}' AS metric, dt, 'quarterly' AS period_type, {sid} AS value\n"
        f"FROM (\n{SC.render_score(sid, reg)}\n)\n"
        f"WHERE {sid} IS NOT NULL AND isFinite({sid}){_INSERT_SETTINGS}"
    )


def _scores_wide_sql(pctile_scores: list[str]) -> str:
    cols = ",\n".join(f"    anyIf(value, metric = '{s}') AS {s}" for s in pctile_scores)
    ids = ", ".join(f"'{s}'" for s in pctile_scores)
    return (f"SELECT symbol, dt,\n{cols}\nFROM metric_values "
            f"WHERE metric IN ({ids})\nGROUP BY symbol, dt")


def materialize(client, reg: R.Registry | None = None, as_of: str | None = None) -> int:
    """(Re)compute every producible metric + score into metric_values. Ownership
    metrics are point-in-time as of `as_of` (default today). Returns the number of
    metric/score insert passes run."""
    from datetime import UTC, datetime

    reg = reg or R.load()
    as_of = as_of or datetime.now(UTC).date().isoformat()
    build_views(client, reg)
    client.command("TRUNCATE TABLE metric_values")

    plan = classify(reg)
    order = R.topo_order(reg)
    score_ids = set(SC.score_ids(reg))
    pctile = [s for s in score_ids if reg.metrics[s].raw.get("kind") != "avg"]
    avg = [s for s in score_ids if reg.metrics[s].raw.get("kind") == "avg"]

    passes, failures = 0, []

    def _run(mid: str, sql: str) -> None:
        nonlocal passes
        try:
            client.command(sql)
            passes += 1
        except Exception as exc:  # noqa: BLE001 - isolate one metric's failure
            failures.append((mid, str(exc).splitlines()[0][:120]))

    for mid in order:
        if mid in score_ids:
            continue
        ins = _insert_metric(mid, reg, plan[mid]["producer"], as_of)
        if ins is not None:
            _run(mid, ins)
    for sid in pctile:
        _run(sid, _insert_score(sid, reg))
    client.command(f"CREATE OR REPLACE VIEW scores_wide AS {_scores_wide_sql(pctile)}")
    for sid in avg:
        _run(sid, _insert_score(sid, reg))

    if failures:
        print(f"[compute] {len(failures)} metric(s) failed: "
              + "; ".join(f"{m}: {e}" for m, e in failures))
    return passes
