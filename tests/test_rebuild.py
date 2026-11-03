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


def test_a_chunked_partition_is_rebuilt_too(tmp_path):
    """A universe-scale ingest (financials_std's EDGAR runs and rebuilds) writes
    part-NNNN.parquet files and no data.parquet; the rebuild skipped them all,
    so `rebuild-clickhouse` came back without financials_std. A part's
    `.loaded` marker is not a partition."""
    base = tmp_path / "silver" / "financials_std"
    (base / "dt=2026-10-24").mkdir(parents=True)
    (base / "dt=2026-10-24" / "part-145941-0000.parquet").write_text("x")
    (base / "dt=2026-10-24" / "part-145941-0000.parquet.loaded").write_text("")
    (base / "dt=2026-10-25").mkdir()
    (base / "dt=2026-10-25" / "data.parquet").write_text("x")
    (base / "dt=2026-10-26").mkdir()
    (base / "dt=2026-10-26" / "part-1.parquet.loaded").write_text("")   # marker only
    assert rebuild.partitions(str(tmp_path), "financials_std") == ["2026-10-24", "2026-10-25"]
