"""ClickHouse rebuild-from-silver: partition discovery."""
from __future__ import annotations

from src.load import rebuild


def test_partitions_discovers_dt_dirs_in_order(tmp_path):
    for dt in ("2026-07-15", "2026-07-14"):
        d = tmp_path / "silver" / "eod" / f"dt={dt}"
        d.mkdir(parents=True)
        (d / "data.parquet").write_text("x")
    assert rebuild.partitions(str(tmp_path), "eod") == ["2026-07-14", "2026-07-15"]
    assert rebuild.partitions(str(tmp_path), "fx") == []   # dataset absent -> none


def test_partition_requires_the_parquet_file(tmp_path):
    (tmp_path / "silver" / "eod" / "dt=2026-07-15").mkdir(parents=True)  # no data.parquet
    assert rebuild.partitions(str(tmp_path), "eod") == []
