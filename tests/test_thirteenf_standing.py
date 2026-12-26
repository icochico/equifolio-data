"""Which 13F report stands for a manager's quarter, kept where every load sees it.

A restatement replaces the whole earlier report. Dropping the replaced rows
once was not enough: silver still held them, and on 22 December 2026 the
night's reloads put 10,824 back, some $65bn of positions restated away."""
from __future__ import annotations

import types

import pytest

pl = pytest.importorskip("polars")

from src.ingest import thirteenf_standing as standing  # noqa: E402
from src.load import clickhouse  # noqa: E402


def _f(cik, period, filed, amendment="", acc=None):
    return {"cik": cik, "period_end": period, "filed": filed, "amendment": amendment,
            "accession": acc or f"{cik}-{filed}"}


def test_the_latest_original_or_restatement_stands(tmp_path):
    standing.record(tmp_path, [
        _f(1, "2026-03-31", "2026-05-15"), _f(1, "2026-03-31", "2026-05-20", "RESTATEMENT"),
        _f(1, "2026-03-31", "2026-06-01", "NEW HOLDINGS"), _f(2, "2026-03-31", "2026-05-01")])
    assert standing.read(tmp_path) == {(1, "2026-03-31"): "2026-05-20", (2, "2026-03-31"): "2026-05-01"}


def test_a_later_source_moves_it_on_and_an_older_one_does_not_move_it_back(tmp_path):
    standing.record(tmp_path, [_f(1, "2026-03-31", "2026-05-20", "RESTATEMENT")])
    standing.record(tmp_path, [_f(1, "2026-03-31", "2026-05-15")])
    assert standing.read(tmp_path) == {(1, "2026-03-31"): "2026-05-20"}


def test_what_is_already_known_is_not_written_again(tmp_path):
    fs = [_f(1, "2026-03-31", "2026-05-15")]
    assert standing.record(tmp_path, fs) == 1
    assert standing.record(tmp_path, fs) == 0
    assert len(list((tmp_path / "reference" / "thirteenf_standing").iterdir())) == 1


def test_nothing_recorded_is_an_empty_map(tmp_path):
    assert standing.read(tmp_path) == {}


class _Ch:
    def __init__(self):
        self.rows = []

    def query(self, sql):
        return types.SimpleNamespace(result_rows=[
            ("holder_cik", "UInt64"), ("symbol", "String"), ("period_end", "Date"),
            ("shares", "Float64"), ("filed", "Date")])

    def insert(self, table, rows, column_names, settings=None):
        self.rows += [dict(zip(column_names, r, strict=True)) for r in rows]


@pytest.mark.parametrize("dataset", ["institutional_holdings", "institutional_option_positions"])
def test_a_load_leaves_out_what_a_restatement_replaced(tmp_path, dataset):
    part = tmp_path / "silver" / dataset / "dt=2026-09-02"
    part.mkdir(parents=True)
    pl.DataFrame([{"holder_cik": c, "symbol": s, "period_end": "2026-03-31", "shares": 1.0,
                   "filed": f} for c, s, f in (
        (1, "SOLD", "2026-05-15"), (1, "HELD", "2026-05-20"), (1, "ADDED", "2026-06-01"),
        (2, "OTHER", "2026-05-01"))]).write_parquet(part / "data.parquet")
    standing.record(tmp_path, [_f(1, "2026-03-31", "2026-05-20", "RESTATEMENT")])
    ch = _Ch()
    assert clickhouse.load(ch, dataset, "2026-09-02", str(tmp_path)) == 3
    assert [r["symbol"] for r in ch.rows] == ["HELD", "ADDED", "OTHER"]


def test_the_bulk_reader_records_the_filings_of_every_window(tmp_path, monkeypatch):
    """An original in one SEC window and its restatement in the next each stood
    in their own; only a record across windows sees the second replace the first."""
    import zipfile

    from src.ingest import thirteenf_bulk as bulk

    def tsv(rows):
        cols = list(rows[0])
        return "\n".join(["\t".join(cols), *("\t".join(r[c] for c in cols) for r in rows)]) + "\n"

    bdir = tmp_path / "bronze"
    bdir.mkdir()
    for name, acc, filed, amended, kind in (
            ("a", "acc-1", "15-FEB-2026", "N", ""), ("b", "acc-2", "10-MAR-2026", "Y", "RESTATEMENT")):
        with zipfile.ZipFile(bdir / f"{name}_form13f.zip", "w") as z:
            z.writestr("SUBMISSION.tsv", tsv([{
                "ACCESSION_NUMBER": acc, "FILING_DATE": filed, "SUBMISSIONTYPE": "13F-HR",
                "CIK": "7", "PERIODOFREPORT": "31-DEC-2025"}]))
            z.writestr("COVERPAGE.tsv", tsv([{
                "ACCESSION_NUMBER": acc, "FILINGMANAGER_NAME": "M", "ISAMENDMENT": amended,
                "AMENDMENTTYPE": kind}]))
            z.writestr("SUMMARYPAGE.tsv", tsv([{
                "ACCESSION_NUMBER": acc, "TABLEENTRYTOTAL": "1", "TABLEVALUETOTAL": "10"}]))
            z.writestr("INFOTABLE.tsv", tsv([{
                "ACCESSION_NUMBER": acc, "NAMEOFISSUER": "X", "CUSIP": "037833100", "VALUE": "10",
                "SSHPRNAMT": "1", "SSHPRNAMTTYPE": "SH", "PUTCALL": ""}]))
    scraper = bulk.ThirteenFBulkScraper([(2025, 4)], cusip_map={}, data_dir=tmp_path)
    scraper.parse(bdir)
    assert standing.read(tmp_path) == {(7, "2025-12-31"): "2026-03-10"}


def test_the_filing_crawl_records_what_it_reads(tmp_path, monkeypatch):
    from src.ingest import submission, thirteenf

    monkeypatch.setattr(thirteenf.sec, "full_submission", lambda cik, acc: "sub")
    monkeypatch.setattr(submission, "infotable_xml", lambda s: "<x/>")
    monkeypatch.setattr(submission, "cover_summary",
                        lambda s: {"amendment": "RESTATEMENT", "entries": None, "value": None})
    monkeypatch.setattr(submission, "period_of_report", lambda s: "2026-09-30")
    monkeypatch.setattr(thirteenf, "parse_13f_infotable", lambda x: [])
    thirteenf.ingest_institutional_filings(
        [{"cik": "9", "accession": "a", "filed": "2026-11-19", "company": "C"}],
        as_of="2026-11-19", data_dir=tmp_path)
    assert standing.read(tmp_path) == {(9, "2026-09-30"): "2026-11-19"}


def test_a_compact_date_is_recorded_as_the_iso_date_it_is(tmp_path):
    """Two October 2026 repairs wrote `filed` as 20260721. Compared as text
    that is later than every ISO date, and would hold back all that follow."""
    standing.record(tmp_path, [_f(1, "20260331", "20260721", "RESTATEMENT")])
    assert standing.read(tmp_path) == {(1, "2026-03-31"): "2026-07-21"}


def _part(tmp_path, date, symbols):
    part = tmp_path / "silver" / "institutional_holdings" / f"dt={date}"
    part.mkdir(parents=True)
    pl.DataFrame([{"holder_cik": 1, "symbol": s, "period_end": "2026-06-30", "shares": 1.0,
                   "filed": "2026-08-14"} for s in symbols]).write_parquet(part / "data.parquet")


def test_a_report_replaced_the_day_it_was_filed_stays_out(tmp_path):
    """Sixth Street, 14 August 2026: Schwab's $751bn table that morning, its own
    nine positions that afternoon. Same date, so the date let both in."""
    _part(tmp_path, "2026-08-14", ["AAPL", "NVDA"])
    fs = [_f(1, "2026-06-30", "2026-08-14", acc="a"), _f(1, "2026-06-30", "2026-08-14", "RESTATEMENT", "b")]
    assert standing.record_same_day(tmp_path, fs) == 1
    assert standing.record_same_day(tmp_path, fs) == 0, "the first reading's time stands"
    _part(tmp_path, "2026-08-15", ["BATRK"])
    ch = _Ch()
    clickhouse.load(ch, "institutional_holdings", "2026-08-14", str(tmp_path))
    clickhouse.load(ch, "institutional_holdings", "2026-08-15", str(tmp_path))
    assert [r["symbol"] for r in ch.rows] == ["BATRK"]


def test_one_report_and_its_added_holdings_are_not_a_replacement(tmp_path):
    fs = [_f(1, "2026-06-30", "2026-08-14", acc="a"), _f(1, "2026-06-30", "2026-08-14", "NEW HOLDINGS", "b"),
          _f(2, "2026-06-30", "2026-08-14", acc="c"), _f(2, "2026-06-30", "2026-08-15", "RESTATEMENT", "d")]
    assert standing.record_same_day(tmp_path, fs) == 0
    assert standing.read_same_day(tmp_path) == {}
