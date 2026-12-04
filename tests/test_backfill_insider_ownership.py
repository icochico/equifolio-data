"""Re-deriving ownership and accession from bronze Form 4 XMLs, loose or archived."""
from __future__ import annotations

import importlib.util
import shutil
from pathlib import Path

import pytest

pl = pytest.importorskip("polars")
zstandard = pytest.importorskip("zstandard")

ROOT = Path(__file__).parent.parent
spec = importlib.util.spec_from_file_location(
    "bf_own", ROOT / "scripts/backfill_insider_ownership.py")
bf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bf)

from src.load import bronze_archive as ba  # noqa: E402

FIXTURE = ROOT / "tests/fixtures/form4/ant_liddell_0001221820-26-000005.xml"
ACC = "0001221820-26-000005"
DT = "2026-11-23"
BASE = {"symbol": "ANT", "insider_name": "Liddell Christopher", "insider_role": "Director",
        "txn_date": "2026-11-20", "code": "P", "price": 83.0, "filed": "2026-11-23"}


def _store(tmp_path, shares=(18072.0, 24096.0), dt=DT):
    """Bronze with Liddell's Form 4 and the silver the old code wrote for it:
    the direct and indirect 18,072 already collapsed into one row."""
    b = tmp_path / "bronze/edgar/insider_transactions" / f"dt={dt}"
    b.mkdir(parents=True)
    shutil.copy(FIXTURE, b / f"0001221820__{ACC}.xml")
    s = tmp_path / "silver/insider_transactions" / f"dt={dt}"
    s.mkdir(parents=True)
    rows = [{**BASE, "shares": sh, "value": sh * 83.0} for sh in shares]
    pl.DataFrame(rows).write_parquet(s / "part-1.parquet")
    return s


def _quiet(*_):
    pass


def test_rederive_restores_the_three_rows(tmp_path):
    _store(tmp_path)
    (dt, entries), = bf.bronze_partitions(tmp_path, "2026-11-01")
    rows = bf.rederive(entries, dt, {})
    assert [(r["shares"], r["ownership"], r["accession"]) for r in rows] == [
        (18072.0, "D", ACC), (18072.0, "I", ACC), (24096.0, "I", ACC)]


def test_partitions_before_the_start_date_are_left_out(tmp_path):
    _store(tmp_path)
    assert bf.bronze_partitions(tmp_path, "2026-11-24") == []


def test_an_archived_partition_is_read_like_a_loose_one(tmp_path):
    """ops:archive-bronze packs partitions older than 14 days into dt=*.tar.zst
    and deletes the folder; the backfill must still reach them."""
    s = _store(tmp_path, dt="2026-09-04")
    ba.archive_partition(tmp_path / "bronze/edgar/insider_transactions/dt=2026-09-04")
    base = tmp_path / "bronze/edgar/insider_transactions"
    assert not (base / "dt=2026-09-04").exists()
    assert (base / "dt=2026-09-04.tar.zst").exists()
    (dt, entries), = bf.bronze_partitions(tmp_path, "2026-09-01")
    assert dt == "2026-09-04" and [e[0] for e in entries] == [f"0001221820__{ACC}"]
    new = bf.backfill_partition(tmp_path, dt, entries, out=_quiet)
    assert pl.read_parquet(new)["ownership"].to_list() == ["D", "I", "I"]
    assert (s / "part-1.parquet.pre-ownership").exists()


def test_a_partition_that_is_not_a_run_date_is_reported(tmp_path):
    _store(tmp_path)
    (tmp_path / "bronze/edgar/insider_transactions/dt=rebuild-20260930b").mkdir()
    lines: list[str] = []
    assert len(bf.bronze_partitions(tmp_path, "2026-01-01", out=lines.append)) == 1
    assert any("dt=rebuild-20260930b" in x and "skipped" in x for x in lines)


def test_backfill_writes_the_new_part_keeps_filed_and_sets_old_aside(tmp_path):
    s = _store(tmp_path)
    (dt, entries), = bf.bronze_partitions(tmp_path, "2026-11-01")
    new = bf.backfill_partition(tmp_path, dt, entries, out=_quiet)
    df = pl.read_parquet(new)
    assert df.height == 3 and df["ownership"].to_list() == ["D", "I", "I"]
    assert set(df["filed"]) == {"2026-11-23"}
    assert (s / "part-1.parquet.pre-ownership").exists()
    assert not (s / "part-1.parquet").exists()
    # A rerun finds nothing in the old format, and says so.
    lines: list[str] = []
    assert bf.backfill_partition(tmp_path, dt, entries, out=lines.append) is None
    assert "skipped" in lines[0]


def test_dry_run_writes_nothing(tmp_path):
    s = _store(tmp_path)
    (dt, entries), = bf.bronze_partitions(tmp_path, "2026-11-01")
    assert bf.backfill_partition(tmp_path, dt, entries, dry_run=True, out=_quiet) is None
    assert [p.name for p in s.glob("*")] == ["part-1.parquet"]


def test_an_old_row_without_bronze_keeps_the_partition_untouched(tmp_path):
    """Three rows from bronze would outnumber the two old ones, but one old row
    (another insider's) has no filing: moving the old part aside would lose it."""
    s = _store(tmp_path)
    old = pl.read_parquet(s / "part-1.parquet")
    extra = old.head(1).with_columns(pl.lit("Other Insider").alias("insider_name"))
    pl.concat([old, extra]).write_parquet(s / "part-1.parquet")
    (dt, entries), = bf.bronze_partitions(tmp_path, "2026-11-01")
    lines: list[str] = []
    assert bf.backfill_partition(tmp_path, dt, entries, out=lines.append) is None
    assert sorted(p.name for p in s.glob("*")) == ["part-1.parquet"]
    assert "Other Insider" in lines[0] and "nothing written" in lines[0]
