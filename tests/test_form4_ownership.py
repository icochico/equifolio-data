"""Form 4 keeps direct/indirect ownership and the accession, so two trades with
the same figures (one direct, one through a spouse) stay two rows."""
from __future__ import annotations

from pathlib import Path

import pytest

from src.ingest.form4 import _SCHEMA, _write_silver, insider_rows, parse_form4

XML = (Path(__file__).parent / "fixtures/form4/ant_liddell_0001221820-26-000005.xml").read_text()
ACC = "0001221820-26-000005"


def test_parser_reads_ownership_nature():
    got = [(r["shares"], r["ownership"]) for r in parse_form4(XML)]
    assert got == [(18072.0, "D"), (18072.0, "I"), (24096.0, "I")]


def test_missing_ownership_nature_is_blank_not_direct():
    xml = XML.replace("<directOrIndirectOwnership><value>D</value></directOrIndirectOwnership>", "")
    assert [r["ownership"] for r in parse_form4(xml)][0] == ""


def test_liddell_makes_three_silver_rows():
    rows = insider_rows(XML, filed="2026-11-23", accession=ACC)
    assert len(rows) == 3
    assert [(r["shares"], r["ownership"]) for r in rows] == [
        (18072.0, "D"), (18072.0, "I"), (24096.0, "I")]
    assert {r["accession"] for r in rows} == {ACC}
    assert {(r["symbol"], r["code"], r["price"], r["txn_date"]) for r in rows} == {
        ("ANT", "P", 83.0, "2026-11-20")}
    assert set(rows[0]) == set(_SCHEMA)


def test_silver_file_carries_the_new_columns(tmp_path):
    pl = pytest.importorskip("polars")
    rows = insider_rows(XML, filed="2026-11-23", accession=ACC)
    _write_silver(rows, tmp_path, "2026-11-23")
    df = pl.read_parquet(next((tmp_path / "silver/insider_transactions").rglob("*.parquet")))
    assert df["ownership"].to_list() == ["D", "I", "I"]
    assert df["accession"].to_list() == [ACC] * 3
