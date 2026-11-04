"""The superseded-row purge: a face-value debt total the re-ingest dropped."""
from __future__ import annotations

import importlib.util
import os

import pytest

chdb = pytest.importorskip("chdb")

_PATH = os.path.join(os.path.dirname(__file__), "..", "scripts", "purge_superseded_rows.py")
_spec = importlib.util.spec_from_file_location("purge_superseded_rows", _PATH)
purge = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(purge)

_FIN = ("CREATE TABLE financials_std (symbol String, cik UInt64, statement String, period_end Date, "
        "period_type String, fy UInt16, fp String, field String, value Float64, filed Date, "
        "map_version UInt32 DEFAULT 1, ingested_at DateTime, tag String DEFAULT '', "
        "first_filed Date) ENGINE=MergeTree ORDER BY (symbol, period_end, field, filed)")
_OLD, _SINCE, _NEW = "2026-11-01 00:00:00", "2026-11-04 12:00:00", "2026-11-04 13:00:00"


def _r(sym, pe, field, v, tag, ingested, ptype="annual"):
    return (f"('{sym}',1,'x','{pe}','{ptype}',2025,'FY','{field}',{v},'2026-04-30',1,"
            f"'{ingested}','{tag}','2026-04-30')")


@pytest.fixture(scope="module")
def rows():
    from chdb import session
    s = session.Session()
    s.query("DROP DATABASE IF EXISTS purgeface")
    s.query("CREATE DATABASE purgeface ENGINE = Atomic")
    s.query("USE purgeface")
    s.query(_FIN)
    vals = [
        # NBIS, 31 Dec 2025: $4,836.8M face value beside a $650.4M discount and
        # $4,127.7M of balance-sheet lines. The re-ingest writes the lines and
        # the discount, and no total.
        _r("NBIS", "2025-12-31", "debt_total", 4836.8e6, "DebtInstrumentCarryingAmount", _OLD),
        _r("NBIS", "2025-12-31", "debt_noncurrent", 4127.7e6, "LongTermDebtNoncurrent", _OLD),
        _r("NBIS", "2025-12-31", "debt_noncurrent", 4127.7e6, "LongTermDebtNoncurrent", _NEW),
        _r("NBIS", "2025-12-31", "debt_discount", 650.4e6, "DebtInstrumentUnamortizedDiscount", _NEW),
        # A filer whose footnote total the discount does not explain: the
        # re-ingest keeps writing it.
        _r("KEEP", "2025-12-31", "debt_total", 900e6, "DebtInstrumentCarryingAmount", _OLD),
        _r("KEEP", "2025-12-31", "debt_total", 900e6, "DebtInstrumentCarryingAmount", _NEW),
        _r("KEEP", "2025-12-31", "debt_discount", 10e6, "DebtInstrumentUnamortizedDiscount", _NEW),
        # A company the re-ingest did not re-read: no discount row, so untouched.
        _r("SKIP", "2025-12-31", "debt_total", 500e6, "DebtInstrumentCarryingAmount", _OLD),
        # A total from another tag is not a face-value footnote.
        _r("OTHR", "2025-12-31", "debt_total", 700e6, "LongTermDebt", _OLD),
        _r("OTHR", "2025-12-31", "debt_discount", 5e6, "DebtInstrumentUnamortizedDiscount", _NEW),
    ]
    s.query("INSERT INTO financials_std VALUES " + ", ".join(vals))
    out = s.query(purge.dropped_face_value_sql(_SINCE), "CSV").bytes().decode()
    yield [line.replace('"', "").split(",") for line in out.splitlines()]
    s.query("DROP DATABASE IF EXISTS purgeface")


def test_a_face_value_total_the_reingest_dropped_is_purged(rows):
    assert [(r[0], r[2], r[3], r[4]) for r in rows] == [
        ("NBIS", "debt_total", "2025-12-31", "annual")]


def test_the_purged_row_is_keyed_by_its_filing_date(rows):
    assert rows[0][5] == "2026-04-30"
