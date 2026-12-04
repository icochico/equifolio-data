"""Rebuild the ClickHouse serving layer from the silver Parquet lake.

ClickHouse is disposable: the Parquet lake is the source of truth. This drops the
ingested tables, re-applies DDL, and reloads every silver part in write order — so a wiped
or corrupted serving DB is one command away from whole. (Derived metric/score
tables are recomputed by the metric engine, not loaded here.)

Partition discovery is pure and tested; `rebuild` needs a live ClickHouse client.

CLI:  findata rebuild-clickhouse
"""
from __future__ import annotations

import glob
import os

from src.load import clickhouse, migrate


def partitions(data_dir: str, dataset: str) -> list[str]:
    """Sorted dt= partition dates present in silver for a dataset: any with a
    Parquet file, a single `data.parquet` or chunked `part-NNNN.parquet` files
    (`clickhouse.silver_files`, which `load` reads)."""
    base = os.path.join(data_dir, "silver", dataset)
    return sorted({os.path.basename(os.path.dirname(p)).split("=", 1)[1]
                   for p in glob.glob(os.path.join(base, "dt=*", "*.parquet"))})


def parts(data_dir: str, dataset: str) -> list[tuple[str, str]]:
    """Every silver part of a dataset as (partition, path), in the order the
    parts were written.

    The serving tables are replacing merge trees that keep the row with the
    newest `ingested_at`, and a reload stamps it in insert order. Loaded by
    partition name, `dt=rebuild-…`, `dt=backfill-…` and `dt=2026-10-01-due`
    sort after every dated partition, so a re-normalize from before a day's
    ingest outranked that day; a part written later into an older partition
    lost to it. Write time puts each part where its first load put it. Parts
    written in the same instant keep name order. Restoring the lake from a
    backup must keep modification times (rclone does by default)."""
    base = os.path.join(data_dir, "silver", dataset)
    found = []
    for p in glob.glob(os.path.join(base, "dt=*", "*.parquet")):
        dt = os.path.basename(os.path.dirname(p)).split("=", 1)[1]
        found.append((os.path.getmtime(p), dt, p))
    return [(dt, p) for _, dt, p in sorted(found)]


def table_parts(data_dir: str) -> dict[str, list[tuple[str, str, str]]]:
    """Every silver part as (dataset, partition, path), grouped by the table it
    loads into, in write order across datasets. `fund_holdings_edgar` and
    `etf_holdings` both fill etf_holdings: an EDGAR part read ahead of the bulk
    set must not outrank it because its dataset loaded second."""
    by_table: dict[str, list[tuple[float, str, str, str]]] = {}
    for dataset, table in clickhouse.DATASET_TABLE.items():
        for dt, path in parts(data_dir, dataset):
            by_table.setdefault(table, []).append((os.path.getmtime(path), path, dataset, dt))
    return {table: [(ds, dt, p) for _, p, ds, dt in sorted(found)]
            for table, found in by_table.items()}


#: Datasets whose every run is the whole truth: its load deletes the table's
#: older rows (`clickhouse.replace_older`), so a rebuild loads the newest run
#: and not every week of them — reloaded week by week, a split re-dated from a
#: period end to its effective day stood at both dates and was applied twice.
#: The value is the share of the stored rows a run must find to replace them
#: (`runtime._ingest_splits`: a failed archive read must not wipe the table).
SNAPSHOT: dict[str, float] = {"listings": 0.0, "ticker_epochs": 0.0, "corporate_actions": 0.5}
#: Datasets whose run replaces the older rows of the symbols it rebuilt only.
SNAPSHOT_BY_SYMBOL = ("segment_financials", "segment_peers", "prospectus_financials")

#: One load of a rebuild: (dataset, partition, path, symbols to keep or None for all).
Load = tuple[str, str, str, "set[str] | None"]


def _rows(path: str) -> int:
    import pyarrow.parquet as pq

    return pq.read_metadata(path).num_rows


def _snapshot(found: list[tuple[str, str, str]], keep_share: float) -> list[Load]:
    """The parts a whole-truth dataset holds after its runs, oldest first. A
    run with rows replaces what came before when it found at least
    `keep_share` of it; one with none deletes nothing."""
    state: list[tuple[str, str, str, int]] = []
    for dataset, dt, path in found:
        n = _rows(path)
        if n <= 0:
            continue
        if n >= keep_share * sum(x[3] for x in state):
            state = []
        state.append((dataset, dt, path, n))
    return [(ds, dt, p, None) for ds, dt, p, _ in state]


def _by_symbol(found: list[tuple[str, str, str]]) -> list[Load]:
    """Each part with the symbols whose newest run it is."""
    import pyarrow.parquet as pq

    newest: dict[str, int] = {}
    for i, (_, _, path) in enumerate(found):
        for s in set(pq.read_table(path, columns=["symbol"]).column("symbol").to_pylist()):
            newest[s] = i
    out: list[Load] = []
    for i, (dataset, dt, path) in enumerate(found):
        keep = {s for s, j in newest.items() if j == i}
        if keep:
            out.append((dataset, dt, path, keep))
    return out


def table_plan(data_dir: str) -> dict[str, list[Load]]:
    """What a rebuild loads into each table, in order: every part, except
    for the snapshot datasets, which load what their runs left standing."""
    plan: dict[str, list[Load]] = {}
    for table, found in table_parts(data_dir).items():
        datasets = {ds for ds, _, _ in found}
        only = next(iter(datasets)) if len(datasets) == 1 else None
        if only in SNAPSHOT:
            plan[table] = _snapshot(found, SNAPSHOT[only])
        elif only in SNAPSHOT_BY_SYMBOL:
            plan[table] = _by_symbol(found)
        else:
            plan[table] = [(ds, dt, p, None) for ds, dt, p in found]
    return plan


def _load_kept(client, dataset: str, dt: str, path: str, keep: set[str] | None,
               data_dir: str) -> int:  # pragma: no cover - needs CH
    if keep is None:
        return clickhouse.load(client, dataset, dt, data_dir, files=[path],
                               supersede=False)
    import tempfile

    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    tbl = pq.read_table(path)
    tbl = tbl.filter(pc.is_in(tbl.column("symbol"), value_set=pa.array(sorted(keep))))
    with tempfile.TemporaryDirectory() as tmp:
        sub = os.path.join(tmp, "kept.parquet")
        pq.write_table(tbl, sub)
        return clickhouse.load(client, dataset, dt, data_dir, files=[sub],
                               supersede=False)


def rebuild(client, data_dir: str | None = None) -> int:  # pragma: no cover - needs CH
    """Drop ingested tables, re-apply DDL, reload silver (`table_plan`). Returns rows."""
    data_dir = data_dir or os.environ.get("DATA_DIR", "./data")
    for table in set(clickhouse.DATASET_TABLE.values()):
        client.command(f"DROP TABLE IF EXISTS {table}")
    migrate.apply(client)
    total = 0
    for plan in table_plan(data_dir).values():
        for dataset, dt, path, keep in plan:
            total += _load_kept(client, dataset, dt, path, keep, data_dir)
    # Silver still holds legacy insider rows (old bulk files, crawl parts kept
    # because bronze could not re-derive them) beside the same trades with an
    # ownership; each load skipped the supersede, so it runs once, here.
    clickhouse.supersede_insider(client)
    return total
