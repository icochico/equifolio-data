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

Tier-2 valuation metrics ASOF-join eod_bars to a `fundamentals_snapshot`
(latest-filed fundamentals per price date); both they and the price-analytics
metrics materialize once eod_bars is populated by an equity price feed.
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


def _in_clause(symbols) -> str:
    """`symbol IN (...)` filter, or '' for all. Symbols come from our own DB."""
    if not symbols:
        return ""
    return " WHERE symbol IN (" + ", ".join(f"'{s}'" for s in symbols) + ")"


def _facts_wide_sql(reg: R.Registry, symbols=None) -> str:
    facts = list(reg.facts)
    # anyIfOrNull, NOT anyIf: with no matching row anyIf returns the type default
    # (0.0), which silently turns a MISSING fact into a ZERO fact — breaking
    # coalesce chains (`gross_profit ?? revenue - cost_of_revenue` picks the 0) and
    # reporting unknowns as real values. OrNull yields NULL so the metric is NULL.
    cols = ",\n".join(f"    anyIfOrNull(v, field = '{f}') AS {f}" for f in facts)
    return (
        "SELECT symbol, period_end, period_type,\n" + cols + "\n"
        "FROM (\n"
        "    SELECT symbol, period_end, period_type, field, argMax(value, filed) AS v\n"
        f"    FROM financials_std{_in_clause(symbols)}\n"
        "    GROUP BY symbol, period_end, period_type, field\n"
        ")\n"
        "GROUP BY symbol, period_end, period_type\n"
        # drop phantom quarters (dei cover-page dates with no income statement),
        # which otherwise pollute the latest-value pick with mismatched ratios.
        "HAVING revenue IS NOT NULL"
    )


#: How far back price-derived metrics are computed, in years.
#:
#: eod_bars holds full history (some symbols reach 1970) because charts want it
#: and 8.6M rows is cheap. Metrics are different: the registry emits one row per
#: metric per symbol per price date, so an unbounded window multiplies decades of
#: daily bars by ~109 metrics and produced 128M+ rows — enough to exhaust the
#: server mid-rebuild. A P/E from 1974 has no analytical use; ten years does.
METRIC_HISTORY_YEARS = int(os.environ.get("METRIC_HISTORY_YEARS", "10"))

#: Sampling frequency for price-derived metrics: 'daily', 'weekly' or 'monthly'.
#:
#: Valuation ratios move slowly, so a daily grid is mostly redundant detail at
#: ~5x (weekly) or ~21x (monthly) the storage. The most recent bar always
#: survives sampling — whichever bucket it falls in, it is that bucket's last —
#: so the latest value stays exact.
METRIC_PRICE_FREQUENCY = os.environ.get("METRIC_PRICE_FREQUENCY", "weekly")

_FREQ_BUCKETS = {
    "daily": None,
    "weekly": "toMonday(dt)",
    "monthly": "toStartOfMonth(dt)",
}


def _prices_sql(symbols=None, years: int | None = None, frequency: str | None = None) -> str:
    """The `prices` relation the price executors read, windowed and downsampled."""
    years = METRIC_HISTORY_YEARS if years is None else years
    frequency = (frequency or METRIC_PRICE_FREQUENCY).lower()
    if frequency not in _FREQ_BUCKETS:
        raise ValueError(
            f"unknown METRIC_PRICE_FREQUENCY {frequency!r}; "
            f"expected one of {sorted(_FREQ_BUCKETS)}"
        )

    where = _in_clause(symbols)
    if years > 0:
        floor = f"dt >= subtractYears(today(), {years})"
        where = f"{where} AND {floor}" if where else f" WHERE {floor}"

    cols = "symbol, dt, close, adj_close, high, low, volume"
    bucket = _FREQ_BUCKETS[frequency]
    if bucket is None:
        return f"SELECT {cols} FROM eod_bars{where}"
    # Keep only the last bar of each bucket, selected by membership rather than
    # by aggregation.
    #
    # The obvious formulation — SELECT argMax(dt, dt) AS dt ... GROUP BY bucket —
    # cannot be used, even wrapped in a subquery. Executors filter and ASOF-join
    # on `dt`, ClickHouse pushes those predicates down into the subquery, and
    # every one of them fails with "Aggregate function argMax(dt, dt) AS dt is
    # found in WHERE" (ILLEGAL_AGGREGATION). Selecting whole rows by an IN set
    # leaves `dt` an ordinary column, so pushdown is harmless.
    keys = (
        f"SELECT symbol, max(dt) FROM eod_bars{where} "
        f"GROUP BY symbol, {bucket}"
    )
    membership = f"(symbol, dt) IN ({keys})"
    outer_where = f"{where} AND {membership}" if where else f" WHERE {membership}"
    return f"SELECT {cols} FROM eod_bars{outer_where}"


def build_views(client, reg: R.Registry, symbols=None) -> None:
    """Base relations, optionally scoped to a symbol batch (bounded-memory compute)."""
    client.command(f"CREATE OR REPLACE VIEW facts_wide AS {_facts_wide_sql(reg, symbols)}")
    client.command("CREATE OR REPLACE VIEW financials_q AS "
                   "SELECT * FROM facts_wide WHERE period_type = 'quarterly'")
    client.command("CREATE OR REPLACE VIEW financials_a AS "
                   "SELECT * FROM facts_wide WHERE period_type = 'annual'")
    client.command(f"CREATE OR REPLACE VIEW prices AS {_prices_sql(symbols)}")


# fundamentals_snapshot(symbol, filed, ...): one row per filed quarter, with the
# balance-sheet instants and trailing-twelve-month flows the Tier-2 valuation
# executors ASOF-join to each price date (filed <= dt = the look-ahead guard).
_SNAP_TTM = {
    "ttm_eps": "eps_diluted", "ttm_revenue": "revenue",
    "ttm_ebitda": "operating_income + depreciation_amortization",
    "ttm_ebit": "pretax_income + interest_expense",
    "ttm_fcf": "operating_cash_flow - capex", "ttm_dividends": "dividends_paid",
}
_SNAP_Q_FIELDS = ["shares_diluted", "debt_current", "debt_noncurrent", "cash_and_equivalents",
                  "stockholders_equity", "total_assets", "total_liabilities",
                  "retained_earnings", "current_assets", "current_liabilities",
                  "eps_diluted", "revenue", "operating_income", "depreciation_amortization",
                  "pretax_income", "interest_expense", "operating_cash_flow", "capex",
                  "dividends_paid"]


def _fundamentals_snapshot_sql() -> str:
    q_cols = ",\n".join(f"    anyIfOrNull(v, field = '{f}') AS {f}" for f in _SNAP_Q_FIELDS)
    ttm = ",\n".join(f"    sum({expr}) OVER w4 AS {name}" for name, expr in _SNAP_TTM.items())
    return (
        "SELECT symbol, filed, period_end,\n"
        "    shares_diluted AS shares_outstanding,\n"
        "    (debt_current + debt_noncurrent - cash_and_equivalents) AS net_debt,\n"
        "    stockholders_equity, total_assets, total_liabilities, retained_earnings,\n"
        "    (current_assets - current_liabilities) AS working_capital,\n"
        f"{ttm}\n"
        "FROM (\n"
        "    SELECT symbol, period_end, max(field_filed) AS filed,\n"
        f"{q_cols}\n"
        "    FROM (\n"
        "        SELECT symbol, period_end, field, argMax(value, filed) AS v, "
        "max(filed) AS field_filed\n"
        "        FROM financials_std WHERE period_type = 'quarterly'\n"
        "        GROUP BY symbol, period_end, field\n"
        "    )\n"
        "    GROUP BY symbol, period_end\n"
        "    HAVING revenue IS NOT NULL\n"
        ")\n"
        "WINDOW w4 AS (PARTITION BY symbol ORDER BY period_end "
        "ROWS BETWEEN 3 PRECEDING AND CURRENT ROW)"
    )


def build_valuation_grid(client) -> None:
    """Full-universe fundamentals_snapshot view (not symbol-scoped — valuation
    executors read eod_bars + this directly, once)."""
    client.command(f"CREATE OR REPLACE VIEW fundamentals_snapshot AS {_fundamentals_snapshot_sql()}")


def _metric_select(mid: str, reg: R.Registry, producer: str, as_of: str) -> str | None:
    """The SELECT that yields one metric's rows in metric_values column order.

    Kept separate from the INSERT so many metrics can share a single insert: one
    INSERT per metric meant ~6,400 tiny inserts for a universe compute, and the
    resulting thousands of parts produced a merge too large to complete."""
    ins = _insert_metric(mid, reg, producer, as_of)
    if ins is None:
        return None
    body = ins.split("\n", 1)[1]                     # drop the INSERT INTO ... line
    return body.replace(_INSERT_SETTINGS, "")        # settings belong on the insert


def _combined_insert(selects: list[str]) -> str:
    """One INSERT feeding many metric SELECTs via UNION ALL — far fewer parts."""
    return ("INSERT INTO metric_values (symbol, metric, dt, period_type, value)\n"
            + "\nUNION ALL\n".join(f"SELECT * FROM (\n{s}\n)" for s in selects)
            + _INSERT_SETTINGS)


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
        if "fundamentals_snapshot" in sql:  # Tier-2 valuation: daily price grid
            date, ptype = "dt", "'daily'"
        else:
            date = "period_end"
            ptype = "'annual'" if "financials_a" in sql else "'quarterly'"
    elif producer == "auto":
        sql = (f"SELECT symbol, period_end, period_type, "
               f"round({C.inline(mid, reg)}, 4) AS {mid} FROM facts_wide AS f")
        date, ptype = "period_end", "period_type"
    else:
        return None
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
    # OrNull so a company missing a sub-score doesn't get a phantom 0 averaged in
    cols = ",\n".join(f"    anyIfOrNull(value, metric = '{s}') AS {s}" for s in pctile_scores)
    ids = ", ".join(f"'{s}'" for s in pctile_scores)
    return (f"SELECT symbol, dt,\n{cols}\nFROM metric_values "
            f"WHERE metric IN ({ids})\nGROUP BY symbol, dt")


def _distinct_symbols(client) -> list[str]:
    try:
        rows = client.query(
            "SELECT DISTINCT symbol FROM financials_std WHERE symbol != ''").result_rows
        return sorted(r[0] for r in rows)
    except Exception:  # noqa: BLE001
        return []


def _chunks(seq: list, n: int):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def ownership_metric_ids(reg: R.Registry | None = None) -> list[str]:
    """Metrics derived from the ownership gold tables (13F / Form 4 / 13D-G)."""
    reg = reg or R.load()
    return sorted(m for m, meta in reg.metrics.items() if meta.source_inputs())


def materialize(client, reg: R.Registry | None = None, as_of: str | None = None,
                *, symbols=None, metrics=None, batch_size: int = 400,
                metrics_per_insert: int = 25) -> int:
    """(Re)compute metrics + scores into metric_values.

    Scope, narrowest first:
      metrics=[...]  refresh only those metric ids (their rows are deleted and
                     rebuilt) — used by the real-time poller for ownership, so a
                     5-minute job never touches the rest of the table.
      symbols=[...]  refresh only those symbols.
      neither        FULL rebuild: TRUNCATE + everything.

    NOTE the full path truncates, so the serving table is briefly empty while it
    rebuilds — only run it as a deliberate batch job, never on a frequent trigger.
    Per-symbol metrics run in symbol batches so memory stays bounded. Returns the
    count of distinct metrics/scores materialized."""
    from datetime import UTC, datetime

    reg = reg or R.load()
    as_of = as_of or datetime.now(UTC).date().isoformat()
    plan = classify(reg)
    order = R.topo_order(reg)
    score_ids = set(SC.score_ids(reg))
    pctile = [s for s in score_ids if reg.metrics[s].raw.get("kind") != "avg"]
    avg = [s for s in score_ids if reg.metrics[s].raw.get("kind") == "avg"]

    metric_filter = set(metrics) if metrics else None
    if metric_filter:
        order = [m for m in order if m in metric_filter]
        pctile = [s for s in pctile if s in metric_filter]
        avg = [s for s in avg if s in metric_filter]

    targets = sorted(symbols) if symbols is not None else _distinct_symbols(client)
    if metric_filter:
        ids = ", ".join(f"'{m}'" for m in sorted(metric_filter))
        client.command(f"ALTER TABLE metric_values DELETE WHERE metric IN ({ids}) "
                       "SETTINGS mutations_sync = 1")
    elif symbols is None:
        client.command("TRUNCATE TABLE metric_values")
    elif targets:
        ids = ", ".join(f"'{s}'" for s in targets)
        client.command(f"ALTER TABLE metric_values DELETE WHERE symbol IN ({ids}) "
                       "SETTINGS mutations_sync = 1")

    produced: set[str] = set()
    failures: list[tuple[str, str]] = []

    def _run(mid: str, sql: str) -> None:
        try:
            client.command(sql)
            produced.add(mid)
        except Exception as exc:  # noqa: BLE001 - isolate one metric's failure
            failures.append((mid, str(exc).splitlines()[0][:120]))

    def _run_group(mids: list[str]) -> None:
        """Insert a group of metrics in ONE statement. On failure, retry them
        individually so a single bad metric doesn't cost the whole group."""
        pairs = [(m, _metric_select(m, reg, plan[m]["producer"], as_of)) for m in mids]
        pairs = [(m, s) for m, s in pairs if s is not None]
        if not pairs:
            return
        try:
            client.command(_combined_insert([s for _, s in pairs]))
            produced.update(m for m, _ in pairs)
        except Exception:  # noqa: BLE001 - fall back to per-metric isolation
            for m, _ in pairs:
                ins = _insert_metric(m, reg, plan[m]["producer"], as_of)
                if ins is not None:
                    _run(m, ins)

    # Metrics that read a shared table directly (not the symbol-scoped views) run
    # once, over the whole universe: ownership gold tables, and Tier-2 valuation
    # (eod_bars ASOF fundamentals_snapshot). Everything else is batched by symbol.
    def _runs_once(mid: str) -> bool:
        m = reg.metrics[mid]
        return bool(m.source_inputs()) or m.raw.get("category") == "valuation"

    batched = [m for m in order if m not in score_ids and not _runs_once(m)]
    once = [m for m in order if m not in score_ids and _runs_once(m)]

    # per-symbol metrics, one symbol batch at a time (bounded memory), and within a
    # batch grouped into few large inserts (bounded PART COUNT — thousands of tiny
    # inserts created merges too big to complete).
    for batch in _chunks(targets, batch_size):
        build_views(client, reg, symbols=batch)
        for group in _chunks(batched, metrics_per_insert):
            _run_group(group)

    # once-metrics read shared tables directly -> full-universe views, run once
    build_valuation_grid(client)
    for group in _chunks(once, metrics_per_insert):
        _run_group(group)

    # cross-sectional scores over the full metric_values
    for sid in pctile:
        _run(sid, _insert_score(sid, reg))
    client.command(f"CREATE OR REPLACE VIEW scores_wide AS {_scores_wide_sql(pctile)}")
    for sid in avg:
        _run(sid, _insert_score(sid, reg))

    if failures:
        print(f"[compute] {len(failures)} metric(s) failed: "
              + "; ".join(f"{m}: {e}" for m, e in failures))
    return len(produced)
