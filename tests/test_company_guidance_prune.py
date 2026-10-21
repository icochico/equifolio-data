import polars as pl

from src.ingest.company_guidance import superseded

_SCHEMA = {"accession": pl.Utf8, "metric": pl.Utf8, "basis": pl.Utf8, "period_end": pl.Utf8}


def _rows(*t):
    return pl.DataFrame([{"accession": a, "metric": m, "basis": "", "period_end": pe}
                         for a, m, pe in t], schema=_SCHEMA)


def test_a_reread_filings_old_rows_are_superseded_by_its_new_ones():
    old = _rows(("A1", "revenue", "2026-12-31"),   # the half year stored as a year
                ("A2", "revenue", "2026-09-30"))   # a filing the backfill did not re-read
    new = _rows(("A1", "revenue", "2027-06-30"))
    drop = superseded(old, new, reread={"A1"})
    assert drop.select("accession", "period_end").rows() == [("A1", "2026-12-31")]


def test_a_row_the_new_parse_reproduces_is_kept():
    old = _rows(("A1", "revenue", "2027-06-30"))
    assert superseded(old, old, reread={"A1"}).height == 0


def test_a_reread_filing_with_no_figures_now_drops_all_its_rows():
    old = _rows(("A1", "revenue", "2026-12-31"))
    assert superseded(old, _rows(), reread={"A1"}).height == 1


def test_a_frame_without_a_basis_column_still_joins():
    old = _rows(("A1", "revenue", "2026-12-31")).drop("basis")
    new = _rows(("A1", "revenue", "2027-06-30"))
    assert superseded(old, new, reread={"A1"}).height == 1


def test_checked_accessions_keeps_valid_and_ignores_blank_lines():
    from src.ingest.company_guidance_prune import checked_accessions

    got = checked_accessions(["0001234567-26-000012", "", "  ", "0001234567-26-000013\n"])
    assert got == {"0001234567-26-000012", "0001234567-26-000013"}
    assert checked_accessions([]) == set()


def test_checked_accessions_aborts_on_a_malformed_one():
    import pytest

    from src.ingest.company_guidance_prune import checked_accessions

    with pytest.raises(SystemExit, match="bad-accession"):
        checked_accessions(["0001234567-26-000012", "bad-accession"])


def test_reread_accessions_also_in_the_8k_silver_are_counted():
    from src.ingest.company_guidance_prune import reread_in

    parts = [_rows(("A1", "eps", "2026-12-31"), ("B9", "eps", "2026-12-31")),
             _rows(("A1", "eps", "2027-03-31")),
             _rows()]
    assert reread_in(parts, {"A1", "A2"}) == {"A1"}
    assert reread_in([], {"A1"}) == set()


def test_the_reads_file_is_keyed_by_dataset():
    from pathlib import Path

    from src.ingest.company_guidance import reads_path

    assert reads_path(Path("d"), "company_guidance", "backfill-guidance-20261021") == \
        Path("d/bronze/guidance_reads/company_guidance-backfill-guidance-20261021.txt")
    assert reads_path(Path("d"), "company_guidance_8k", "x").name == "company_guidance_8k-x.txt"
