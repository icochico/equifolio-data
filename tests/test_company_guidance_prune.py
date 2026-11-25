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


def _cached_release(root, accession, text):
    d = root / "bronze" / "release_text"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{accession}.txt").write_text(text)


def test_two_runs_on_one_day_both_keep_their_rows(tmp_path):
    # The earnings-flash poll reads one company at a time, every two minutes,
    # into the day's partition. Each run rewrote data.parquet, so on 2 November
    # 2026 Fabrinet's guidance survived only in ClickHouse, and a reload from
    # silver (the prune tool's last step) would have lost it.
    from src.ingest.company_guidance import ingest_filings, reads_path
    from src.load.clickhouse import silver_files

    fn = {"symbol": "FN", "cik": 1408710, "accession": "0001408710-26-000034",
          "filed": "2026-11-02", "fye": "0626"}
    rklb = {"symbol": "RKLB", "cik": 1819994, "accession": "0001819994-26-000050",
            "filed": "2026-08-10", "fye": "1231"}
    _cached_release(tmp_path, fn["accession"], "Fabrinet expects second quarter revenue to be "
                    "in the range of $1.6 billion to $1.65 billion.")
    _cached_release(tmp_path, rklb["accession"], "For the third quarter of 2026, Rocket Lab "
                    "expects: • Revenue between $250 million and $265 million.")
    ingest_filings([fn], as_of="2026-11-02", data_dir=str(tmp_path))
    ingest_filings([rklb], as_of="2026-11-02", data_dir=str(tmp_path))

    parts = silver_files(str(tmp_path), "company_guidance", "2026-11-02")
    got = pl.concat([pl.read_parquet(p) for p in parts])
    assert sorted(got["symbol"].to_list()) == ["FN", "RKLB"]
    reads = reads_path(tmp_path, "company_guidance", "2026-11-02").read_text().split()
    assert sorted(reads) == sorted([fn["accession"], rklb["accession"]])


def test_the_prune_reads_every_part_of_a_partition(tmp_path, monkeypatch, capsys):
    from src.ingest.company_guidance import reads_path
    from src.ingest.company_guidance_prune import main

    silver = tmp_path / "silver" / "company_guidance"
    old, new = silver / "dt=2026-11-02", silver / "dt=redate"
    old.mkdir(parents=True)
    new.mkdir(parents=True)
    a1, a2 = "0001408710-26-000034", "0000004127-26-000052"
    _rows((a1, "revenue", "2026-12-31")).write_parquet(old / "data.parquet")
    _rows((a2, "revenue", "2026-12-31")).write_parquet(old / "part-1.parquet")
    _rows((a1, "revenue", "2026-12-25"), (a2, "revenue", "2026-12-26")).write_parquet(
        new / "part-2.parquet")
    reads = reads_path(tmp_path, "company_guidance", "redate")
    reads.parent.mkdir(parents=True)
    reads.write_text(f"{a1}\n{a2}")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    main("redate", apply=False)
    assert "2 row(s) superseded in 2 part(s)" in capsys.readouterr().out


def test_a_fourth_quarter_and_its_year_are_superseded_apart():
    """Both end on 31 December. A re-read that keeps the year but no longer
    reads the quarter drops the quarter; keyed on the date alone it was kept."""
    def rows(*scopes):
        return pl.DataFrame([{"accession": "A1", "metric": "revenue", "basis": "", "scope": s,
                              "period_end": "2026-12-31"} for s in scopes])
    drop = superseded(rows("quarter", "year"), rows("year"), reread={"A1"})
    assert drop["scope"].to_list() == ["quarter"]
