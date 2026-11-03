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


def reload(client, data_dir: str, dataset: str) -> int:  # pragma: no cover - needs CH
    """Insert every silver part of a dataset, oldest written first. Returns rows."""
    total = 0
    for dt, path in parts(data_dir, dataset):
        total += clickhouse.load(client, dataset, dt, data_dir, files=[path])
    return total


def rebuild(client, data_dir: str | None = None) -> int:  # pragma: no cover - needs CH
    """Drop ingested tables, re-apply DDL, reload all silver parts. Returns rows."""
    data_dir = data_dir or os.environ.get("DATA_DIR", "./data")
    for table in set(clickhouse.DATASET_TABLE.values()):
        client.command(f"DROP TABLE IF EXISTS {table}")
    migrate.apply(client)
    return sum(reload(client, data_dir, dataset) for dataset in clickhouse.DATASET_TABLE)
