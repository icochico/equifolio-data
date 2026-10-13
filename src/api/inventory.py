"""What the platform actually holds: size, coverage, freshness and licence.

The ops dashboard needs to answer four questions about every dataset without a
human opening ClickHouse: where does it come from, how much of it is there, when
did it last move, and may we sell it. `build_stats` answers the first two for
`metric_values` only; this answers all four for every table.

Two deliberate choices about counting:

* Row counts come from `system.parts`, i.e. rows ON DISK. For a
  ReplacingMergeTree that is not the logical row count until the parts merge —
  an unmerged `eod_bars` once reported 13.3M rows for 8.8M distinct ones. The
  honest fix is to report the physical number, which is what storage actually
  costs, and to carry `parts` alongside so an inflated count is visible rather
  than mysterious. `SELECT count() FINAL` would be the logical number but scans
  the table, and this endpoint fans out over every table at once.
* `symbols` and `max_dt` are computed with real queries because duplicates do
  not affect `uniqExact` or `max`, so they are exact and cheap either way.
"""
from __future__ import annotations

from src.api.licensing import NON_REDISTRIBUTABLE, use_restriction

#: Columns worth reporting when a table happens to have them. Tables here are
#: not uniform — `company_profiles` has no date, `fx_rates` has no symbol — so
#: each table's query is built from the columns it actually declares rather than
#: from an assumption that would make half of them error.
_SYMBOL_COLUMNS = ("symbol", "ticker", "cik")
#: Ordered: the first match wins, so a table carrying both `dt` and something
#: else reports `dt`.
#:
#: `settlement_date` and `ts` are here because a table whose date column is not
#: on this list reports no freshness at all — and this panel exists to spot a
#: feed that has stopped. `short_interest` showed a blank max date while
#: holding FINRA readings current to within a fortnight, which is the one
#: failure mode a provenance panel must not have: a dead feed and an
#: unrecognised column look identical.
#:
#: Deliberately excluded are `ingested_at`, `fetched_at` and `extracted_at`.
#: Those say when we last ran, not how current the data is, and a table
#: refreshed nightly from a source that stopped publishing would report itself
#: perfectly fresh. `company_profiles`, `fund_tickers` and `analyst_placements`
#: have only such columns and so honestly report no data date.
_DATE_COLUMNS = ("dt", "period_end", "filed", "date", "as_of",
                 "settlement_date", "ts")


def _columns(client, table: str) -> set[str]:
    try:
        rows = client.query(
            "SELECT name FROM system.columns WHERE database = currentDatabase() "
            f"AND table = '{table}'"
        ).result_rows
        return {r[0] for r in rows}
    except Exception:  # noqa: BLE001 - a missing table must not break the page
        return set()


def _first(candidates: tuple[str, ...], present: set[str]) -> str | None:
    return next((c for c in candidates if c in present), None)


def _storage(client) -> dict[str, dict]:
    """Bytes and physical rows per table, straight from `system.parts`."""
    out: dict[str, dict] = {}
    try:
        rows = client.query(
            "SELECT table, sum(bytes_on_disk), sum(rows), count() "
            "FROM system.parts WHERE active AND database = currentDatabase() "
            "GROUP BY table"
        ).result_rows
    except Exception:  # noqa: BLE001
        return out
    for table, byts, nrows, parts in rows:
        out[table] = {"bytes": int(byts or 0), "rows": int(nrows or 0), "parts": int(parts or 0)}
    return out


def table_inventory(client) -> list[dict]:
    """One row per ClickHouse table: size, coverage, freshness, licence."""
    storage = _storage(client)
    out: list[dict] = []

    for table in sorted(storage):
        cols = _columns(client, table)
        sym_col = _first(_SYMBOL_COLUMNS, cols)
        date_col = _first(_DATE_COLUMNS, cols)

        symbols = None
        min_dt = max_dt = None
        future_rows = 0
        selects = []
        if sym_col:
            selects.append(f"uniqExact({sym_col})")
        if date_col:
            # `max()` over the raw column is the wrong freshness signal. 47 rows
            # in `financials_std` carry a `period_end` of 2030-2034 — a handful
            # of filings whose cover-page date is a typo — and they dragged the
            # reported "last update" for a 6.3M-row table to 2034-03-05, which
            # reads as absurdly fresh and hides genuine staleness behind it.
            # The bound is the latest date that could actually have happened;
            # the impossible ones are counted separately so the defect stays
            # visible instead of being quietly filtered away.
            selects.append(f"toString(min({date_col}))")
            selects.append(f"toString(max(if({date_col} <= today(), {date_col}, NULL)))")
            selects.append(f"countIf({date_col} > today())")
        if selects:
            try:
                row = client.query(f"SELECT {', '.join(selects)} FROM {table}").result_rows
                vals = list(row[0]) if row else []
                if sym_col and vals:
                    symbols = int(vals.pop(0))
                if date_col and len(vals) >= 3:
                    min_dt, max_dt = vals[0] or None, vals[1] or None
                    future_rows = int(vals[2] or 0)
            except Exception:  # noqa: BLE001 - one odd table is not the report
                pass

        lic = _licence_for(table)
        st = storage[table]
        entry = {
            "table": table,
            "rows": st["rows"],
            "parts": st["parts"],
            "bytes": st["bytes"],
            "symbols": symbols,
            "min_dt": min_dt,
            "max_dt": max_dt,
            "date_column": date_col,
            #: Rows dated after today — impossible values, not fresh ones.
            "future_rows": future_rows,
            "redistributable": lic is None,
            "license": (lic or {}).get("license"),
            "license_reason": (lic or {}).get("reason"),
            #: Conditions under which a withheld dataset may still be shown
            #: inside a paid product (FINRA's bundling clause), else None.
            "bundle": (lic or {}).get("bundle"),
            #: The condition a customer accepts when the dataset is sold
            #: (licensing.USE_RESTRICTED), else None.
            "use_restriction": use_restriction(table),
            "sources": None,
        }

        # A table with a `source` column is not licensed as a unit. `eod_bars`
        # is the case that matters: it holds Yahoo-scraped bars beside
        # filings-derived marks, and only the latter may be resold. Reporting
        # one boolean for the table said "sellable" about 857 MB of data that is
        # display-only, which is precisely the mistake this panel exists to
        # prevent. Per-source rows make the split visible and set
        # `redistributable` to "mixed" when the table straddles the line.
        if "source" in cols:
            entry["sources"] = _source_breakdown(client, table)
            if entry["sources"]:
                sellable = {s["source"] for s in entry["sources"] if s["redistributable"]}
                all_sources = {s["source"] for s in entry["sources"]}
                if lic is not None or not sellable:
                    entry["redistributable"] = False
                elif sellable == all_sources:
                    entry["redistributable"] = True
                else:
                    entry["redistributable"] = "mixed"
                    entry["license"] = entry["license"] or "Mixed: see per-source breakdown"

        out.append(entry)
    return out


#: Tables written by a transform rather than a loader, keyed to the dataset whose
#: licence they carry. `ratings` mixes filings-only rows (growth, quality) with
#: price-derived ones (health, valuation_inputs); the table reports the stricter.
DERIVED_TABLE_DATASET = {"ratings": "ratings_market"}


def _licence_for(table: str) -> dict | None:
    """The non-redistribution entry for a table, if any.

    `NON_REDISTRIBUTABLE` is keyed by DATASET name, and a dataset does not
    always share its table's name (`eod` writes to `eod_bars`). Looking up the
    table name alone silently returned "no restriction" for anything where the
    two differ.
    """
    if table in NON_REDISTRIBUTABLE:
        return NON_REDISTRIBUTABLE[table]
    if DERIVED_TABLE_DATASET.get(table) in NON_REDISTRIBUTABLE:
        return NON_REDISTRIBUTABLE[DERIVED_TABLE_DATASET[table]]
    try:
        from src.load.clickhouse import DATASET_TABLE
    except Exception:  # noqa: BLE001
        return None
    for dataset, mapped in DATASET_TABLE.items():
        if mapped == table and dataset in NON_REDISTRIBUTABLE:
            return NON_REDISTRIBUTABLE[dataset]
    return None


def _source_breakdown(client, table: str) -> list[dict]:
    """Rows per `source` value, each tagged with whether it may be resold."""
    try:
        from src.api.licensing import redistributable_sources

        allowed = set(redistributable_sources())
    except Exception:  # noqa: BLE001
        allowed = set()
    try:
        rows = client.query(
            f"SELECT source, count(), uniqExact(symbol) FROM {table} GROUP BY source"
        ).result_rows
    except Exception:  # noqa: BLE001
        return []
    return sorted(
        (
            {
                "source": str(src),
                "rows": int(n),
                "symbols": int(syms),
                "redistributable": str(src) in allowed,
            }
            for src, n, syms in rows
        ),
        key=lambda r: -r["rows"],
    )


def metric_inventory(client) -> list[dict]:
    """Per-metric coverage across the two metric stores.

    `metric_values` is the redistributable, filings-derived store;
    `price_analytics` is the vendor-derived one. They are reported together but
    never merged, because the whole reason `price_analytics` exists as its own
    table is that mixing the two loses the record of which rows may be sold.
    """
    out: list[dict] = []
    for table, redistributable in (("metric_values", True), ("price_analytics", False)):
        try:
            rows = client.query(
                f"SELECT metric, count(), uniqExact(symbol), toString(max(dt)) "
                f"FROM {table} GROUP BY metric"
            ).result_rows
        except Exception:  # noqa: BLE001
            continue
        for metric, n, syms, mx in rows:
            out.append({
                "metric": metric,
                "table": table,
                "rows": int(n),
                "symbols": int(syms),
                "max_dt": mx or None,
                "redistributable": redistributable,
            })
    out.sort(key=lambda r: (-r["symbols"], r["metric"]))
    return out


#: Operational tables that live in Postgres, not ClickHouse. `symbols` is the
#: one that matters to a consumer: it is the tradable universe behind symbol
#: search and the screener, and a ClickHouse-only inventory reported it as
#: missing entirely rather than as held elsewhere.
_PG_TABLES = ("symbols", "cusip_map", "api_keys", "job_runs")


def postgres_inventory(conn) -> list[dict]:
    """Row counts and freshness for the Postgres side of the platform.

    Everything here is filings- or operationally-derived, so redistributable;
    the symbol universe comes from SEC company tickers and exchange listings.
    """
    out: list[dict] = []
    if conn is None:
        return out
    for table in _PG_TABLES:
        try:
            with conn.cursor() as cur:
                # Identifiers come from the fixed _PG_TABLES list, never from input.
                cur.execute(f"SELECT count(*) FROM {table}")  # nosemgrep
                rows = int(cur.fetchone()[0])
                cur.execute(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = %s", (table,)
                )
                cols = {r[0] for r in cur.fetchall()}
                max_dt = None
                date_col = _first(_DATE_COLUMNS + ("updated_at", "created_at"), cols)
                if date_col:
                    # date_col is one of the fixed _DATE_COLUMNS names present on the table.
                    cur.execute(f"SELECT max({date_col})::text FROM {table}")  # nosemgrep
                    max_dt = cur.fetchone()[0]
                size = None
                cur.execute("SELECT pg_total_relation_size(%s)", (table,))
                size = int(cur.fetchone()[0] or 0)
        except Exception:  # noqa: BLE001 - one table must not break the report
            continue
        out.append({
            "table": table, "rows": rows, "parts": None, "bytes": size,
            "symbols": rows if table == "symbols" else None,
            "min_dt": None, "max_dt": max_dt, "date_column": date_col,
            "redistributable": True, "license": None, "license_reason": None,
            "sources": None, "store": "postgres",
        })
    return out


def build_inventory(client, conn=None) -> dict:
    """The whole picture, in one response."""
    from src.api import catalog

    tables = table_inventory(client)
    for t in tables:
        t["store"] = "clickhouse"
    tables += postgres_inventory(conn)
    metrics = metric_inventory(client)
    cat = catalog.catalog()

    # A catalogued metric with no rows is a real gap: it is advertised and
    # empty. Surfaced explicitly so it cannot hide behind a coverage percentage.
    with_data = {m["metric"] for m in metrics}
    empty = sorted(mid for mid in cat if mid not in with_data)

    # Attach catalog names where we have them; a metric can exist in a table
    # without a registry entry (price analytics are computed, not catalogued).
    for m in metrics:
        entry = cat.get(m["metric"])
        m["name"] = entry["name"] if entry else m["metric"]
        m["category"] = entry["category"] if entry else "price"
        m["catalogued"] = entry is not None

    return {
        "totals": {
            "bytes": sum(t["bytes"] for t in tables),
            "rows": sum(t["rows"] for t in tables),
            "tables": len(tables),
            "metrics_with_data": len(with_data),
            "catalog_total": len(cat),
            "redistributable_bytes": sum(t["bytes"] for t in tables if t["redistributable"]),
        },
        "tables": tables,
        "metrics": metrics,
        "empty_catalog_metrics": empty,
    }
