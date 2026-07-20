"""Load silver Parquet into ClickHouse (disposable serving layer).

ClickHouse reads Parquet natively; we stream the silver file for a (dataset, date)
into the target MergeTree. Re-loading is safe (ReplacingMergeTree dedups on the
ORDER BY key). Needs clickhouse-connect + a live server, so it isn't unit-tested
here; the pure bits (path resolution) come from BaseScraper.
"""
from __future__ import annotations

import os
from pathlib import Path

# silver dataset -> ClickHouse table
DATASET_TABLE = {
    "eod": "eod_bars",
    "financials_std": "financials_std",
    "institutional_holdings": "institutional_holdings",
    "insider_transactions": "insider_transactions",
    "activist_positions": "activist_positions",
    "crypto_ohlcv": "crypto_ohlcv",
    "fx": "fx_rates",
}


def silver_file(data_dir: str, dataset: str, date: str) -> Path:
    return Path(data_dir) / "silver" / dataset / f"dt={date}" / "data.parquet"


def load(client, dataset: str, date: str, data_dir: str | None = None) -> int:  # pragma: no cover
    """Insert a silver Parquet file into its ClickHouse table. Returns row count."""
    data_dir = data_dir or os.environ.get("DATA_DIR", "./data")
    table = DATASET_TABLE[dataset]
    path = silver_file(data_dir, dataset, date)
    if not path.exists():
        raise FileNotFoundError(path)
    import pyarrow.parquet as pq

    tbl = pq.read_table(path)
    client.insert_arrow(table, tbl)
    return tbl.num_rows
