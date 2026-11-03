"""ClickHouse rebuild-from-silver: partition discovery."""
from __future__ import annotations

import os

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


def _part(base, dt, name, mtime):
    d = base / f"dt={dt}"
    d.mkdir(parents=True, exist_ok=True)
    p = d / name
    p.write_text("x")
    os.utime(p, (mtime, mtime))
    return str(p)


def test_parts_reload_in_the_order_they_were_written(tmp_path):
    """The serving tables keep the row with the newest `ingested_at`, which a
    reload stamps in insert order. Loaded by partition name, `dt=rebuild-…`,
    `dt=backfill-…` and `dt=2026-10-01-due` sort after every dated partition,
    so a re-normalize from before a day's ingest outranked it; parts written
    later into an older partition lost to it."""
    base = tmp_path / "silver" / "financials_std"
    early = _part(base, "2026-10-01", "part-0000.parquet", 1_000)
    rebuild_ = _part(base, "rebuild-bankdebt-202611030127", "part-0000.parquet", 2_000)
    day = _part(base, "2026-10-02", "data.parquet", 3_000)
    late = _part(base, "2026-10-01", "part-0001.parquet", 4_000)
    (base / "dt=2026-10-01" / "part-0001.parquet.loaded").write_text("")
    assert rebuild.parts(str(tmp_path), "financials_std") == [
        ("2026-10-01", early), ("rebuild-bankdebt-202611030127", rebuild_),
        ("2026-10-02", day), ("2026-10-01", late)]
    assert rebuild.parts(str(tmp_path), "fx") == []


def test_parts_written_in_the_same_instant_keep_name_order(tmp_path):
    base = tmp_path / "silver" / "eod"
    b = _part(base, "2026-10-02", "data.parquet", 1_000)
    a = _part(base, "2026-10-01", "data.parquet", 1_000)
    assert rebuild.parts(str(tmp_path), "eod") == [("2026-10-01", a), ("2026-10-02", b)]


def test_datasets_sharing_a_table_interleave_by_write_time(tmp_path):
    """`fund_holdings_edgar` and `etf_holdings` both load into etf_holdings:
    an EDGAR part read ahead of the bulk set must not outrank it."""
    edgar = _part(tmp_path / "silver" / "fund_holdings_edgar", "2026-10-01", "data.parquet", 1_000)
    bulk = _part(tmp_path / "silver" / "etf_holdings", "2026-10-05", "data.parquet", 2_000)
    order = rebuild.table_parts(str(tmp_path))["etf_holdings"]
    assert order == [("fund_holdings_edgar", "2026-10-01", edgar), ("etf_holdings", "2026-10-05", bulk)]
