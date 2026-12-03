"""Re-deriving ownership and accession from bronze Form 4 XMLs."""
from __future__ import annotations

import importlib.util
import shutil
from pathlib import Path

import pytest

pl = pytest.importorskip("polars")

ROOT = Path(__file__).parent.parent
spec = importlib.util.spec_from_file_location(
    "bf_own", ROOT / "scripts/backfill_insider_ownership.py")
bf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bf)

FIXTURE = ROOT / "tests/fixtures/form4/ant_liddell_0001221820-26-000005.xml"
ACC = "0001221820-26-000005"
DT = "2026-11-23"


def _store(tmp_path, old_rows=2):
    """Bronze with Liddell's Form 4 and the silver the old code wrote for it:
    the two $83 / 18,072 rows already collapsed to one by the parser's caller."""
    b = tmp_path / "bronze/edgar/insider_transactions" / f"dt={DT}"
    b.mkdir(parents=True)
    shutil.copy(FIXTURE, b / f"0001221820__{ACC}.xml")
    s = tmp_path / "silver/insider_transactions" / f"dt={DT}"
    s.mkdir(parents=True)
    base = {"symbol": "ANT", "insider_name": "Liddell Christopher", "insider_role": "Director",
            "txn_date": "2026-11-20", "code": "P", "price": 83.0, "filed": "2026-11-23"}
    rows = [{**base, "shares": 18072.0, "value": 1499976.0},
            {**base, "shares": 24096.0, "value": 1999968.0}][:old_rows]
    pl.DataFrame(rows).write_parquet(s / "part-1.parquet")
    return s


def test_rederive_restores_the_three_rows(tmp_path):
    _store(tmp_path)
    (dt, xmls), = bf.bronze_partitions(tmp_path, "2026-11-01")
    rows = bf.rederive(xmls, dt, {})
    assert [(r["shares"], r["ownership"], r["accession"]) for r in rows] == [
        (18072.0, "D", ACC), (18072.0, "I", ACC), (24096.0, "I", ACC)]


def test_partitions_before_the_start_date_are_skipped(tmp_path):
    _store(tmp_path)
    assert bf.bronze_partitions(tmp_path, "2026-11-24") == []


def test_backfill_writes_the_new_part_keeps_filed_and_sets_old_aside(tmp_path):
    s = _store(tmp_path)
    (dt, xmls), = bf.bronze_partitions(tmp_path, "2026-11-01")
    new = bf.backfill_partition(tmp_path, dt, xmls, out=lambda *_: None)
    df = pl.read_parquet(new)
    assert df.height == 3 and df["ownership"].to_list() == ["D", "I", "I"]
    assert set(df["filed"]) == {"2026-11-23"}
    assert (s / "part-1.parquet.pre-ownership").exists()
    assert not (s / "part-1.parquet").exists()
    # A rerun finds nothing in the old format.
    assert bf.backfill_partition(tmp_path, dt, xmls, out=lambda *_: None) is None


def test_dry_run_writes_nothing(tmp_path):
    s = _store(tmp_path)
    (dt, xmls), = bf.bronze_partitions(tmp_path, "2026-11-01")
    assert bf.backfill_partition(tmp_path, dt, xmls, dry_run=True, out=lambda *_: None) is None
    assert [p.name for p in s.glob("*")] == ["part-1.parquet"]


def test_old_parts_stay_when_bronze_yields_fewer_rows(tmp_path):
    s = _store(tmp_path)
    extra = pl.read_parquet(s / "part-1.parquet").with_columns(
        pl.lit("Other").alias("insider_name"))
    extra.write_parquet(s / "part-2.parquet")  # 4 old rows against 3 from bronze
    (dt, xmls), = bf.bronze_partitions(tmp_path, "2026-11-01")
    bf.backfill_partition(tmp_path, dt, xmls, out=lambda *_: None)
    assert (s / "part-1.parquet").exists() and (s / "part-2.parquet").exists()


def test_supersede_removes_only_blank_rows_that_now_carry_an_ownership():
    chdb = pytest.importorskip("chdb")  # noqa: F841
    from chdb import session

    from tests.test_migrate_insider_key_chdb import _new_table_ddl

    s = session.Session()
    s.query("DROP DATABASE IF EXISTS bf_sup")
    s.query("CREATE DATABASE bf_sup ENGINE = Atomic")
    s.query("USE bf_sup")
    s.query(_new_table_ddl())
    cols = ("(symbol, insider_name, insider_role, txn_date, code, shares, price, value, "
            "filed, ownership)")
    s.query(f"INSERT INTO insider_transactions {cols} VALUES "
            "('ANT','L','D','2026-11-20','P',18072,83,1,'2026-11-23',''),"      # superseded
            "('ANT','L','D','2026-11-20','P',18072,83,1,'2026-11-23','D'),"
            "('ANT','L','D','2026-11-20','P',18072,83,1,'2026-11-23','I'),"
            "('ANT','X','D','2026-11-19','S',5,80,1,'2026-11-23','')")           # no bronze: kept
    s.query(bf.SUPERSEDE)
    left = str(s.query("SELECT ownership, shares FROM insider_transactions FINAL "
                       "ORDER BY ownership, shares", "TabSeparated")).split("\n")
    assert [x for x in left if x] == ["\t5", "D\t18072", "I\t18072"]
