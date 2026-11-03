"""Rebuild the ClickHouse serving layer from the silver Parquet lake.

ClickHouse is disposable: the Parquet lake is the source of truth. This drops the
ingested tables, re-applies DDL, and reloads every silver partition — so a wiped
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


def rebuild(client, data_dir: str | None = None) -> int:  # pragma: no cover - needs CH
    """Drop ingested tables, re-apply DDL, reload all silver partitions. Returns rows."""
    data_dir = data_dir or os.environ.get("DATA_DIR", "./data")
    for table in set(clickhouse.DATASET_TABLE.values()):
        client.command(f"DROP TABLE IF EXISTS {table}")
    migrate.apply(client)
    total = 0
    for dataset in clickhouse.DATASET_TABLE:
        for dt in partitions(data_dir, dataset):
            total += clickhouse.load(client, dataset, dt)
    return total
