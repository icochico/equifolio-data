"""Historical backfill: date range, ownership orchestration, crypto full-history."""
from __future__ import annotations

from datetime import date

from src import backfill


def test_date_range_inclusive_and_empty_when_reversed():
    assert backfill.date_range("2026-07-01", "2026-07-03") == [
        date(2026, 7, 1), date(2026, 7, 2), date(2026, 7, 3)]
    assert backfill.date_range("2026-07-03", "2026-07-01") == []
    assert backfill.date_range("2026-07-05", "2026-07-05") == [date(2026, 7, 5)]


def _index_row(form, cik, acc):
    return {"form": form, "company": f"CO {cik}", "cik": cik,
            "accession": acc, "date": "20260702"}


def test_backfill_ownership_iterates_dates_filters_forms_and_loads(monkeypatch):
    # daily index: filings only on 2026-07-02 (07-01 is an empty/non-filing day)
    def fake_index(d):
        if d == date(2026, 7, 2):
            return [_index_row("4", "1", "a-1"), _index_row("13F-HR", "2", "b-2"),
                    _index_row("10-K", "9", "z-9")]  # 10-K ignored
        return []
    monkeypatch.setattr("src.ingest.daily_index.fetch_daily_index", fake_index)

    seen = {"form4": [], "13f": [], "loaded": []}
    monkeypatch.setattr("src.ingest.form4.ingest_insider_filings",
                        lambda filings, as_of=None, data_dir=None: (seen["form4"].append((as_of, filings)) or len(filings)))
    monkeypatch.setattr("src.ingest.thirteenf.ingest_institutional_filings",
                        lambda filings, cusip_map=None, as_of=None, data_dir=None, restated=None: (seen["13f"].append((as_of, filings)) or len(filings)))
    monkeypatch.setattr("src.ingest.activist.ingest_activist_filings",
                        lambda filings, cusip_map=None, as_of=None, data_dir=None: 0)
    monkeypatch.setattr("src.load.clickhouse.load",
                        lambda client, dataset, dt: seen["loaded"].append((dataset, dt)))

    results = backfill.backfill_ownership(pg_conn=None, ch_client=object(),
                                          start="2026-07-01", end="2026-07-02")

    # both dates present; 07-01 empty, 07-02 has the filings
    assert results["2026-07-01"] == {"insider_transactions": 0,
                                     "institutional_holdings": 0, "activist_positions": 0}
    assert results["2026-07-02"]["insider_transactions"] == 1
    assert results["2026-07-02"]["institutional_holdings"] == 1

    # accession-driven filings carried the right form; loaded only non-empty datasets
    assert seen["form4"][0][1][0]["accession"] == "a-1"
    assert ("insider_transactions", "2026-07-02") in seen["loaded"]
    assert ("institutional_holdings", "2026-07-02") in seen["loaded"]
    assert all(dt == "2026-07-02" for _, dt in seen["loaded"])  # nothing loaded for 07-01


def test_backfill_ownership_caps_filings_not_index_rows(monkeypatch):
    """The index lists a Form 4 under its issuer and under its owner."""
    monkeypatch.setattr("src.ingest.daily_index.fetch_daily_index",
                        lambda d: [_index_row("4", cik, acc) for acc in ("a", "b", "c") for cik in ("1", "2")])
    got = []
    monkeypatch.setattr("src.ingest.form4.ingest_insider_filings",
                        lambda filings, as_of=None, data_dir=None: got.extend(filings) or len(filings))
    backfill.backfill_ownership(None, None, "2026-07-02", "2026-07-02",
                                datasets=["insider_transactions"], cap=3)
    assert [f["accession"] for f in got] == ["a", "b", "c"]


def test_backfill_ownership_respects_dataset_subset(monkeypatch):
    monkeypatch.setattr("src.ingest.daily_index.fetch_daily_index",
                        lambda d: [_index_row("13F-HR", "2", "b-2")])
    hits = []
    monkeypatch.setattr("src.ingest.thirteenf.ingest_institutional_filings",
                        lambda filings, cusip_map=None, as_of=None, data_dir=None, restated=None: (hits.append(as_of) or 1))

    r = backfill.backfill_ownership(pg_conn=None, ch_client=None, start="2026-07-02",
                                    end="2026-07-02", datasets=["institutional_holdings"])
    assert list(r["2026-07-02"]) == ["institutional_holdings"] and hits == ["2026-07-02"]


def test_backfill_crypto_full_history_loads(monkeypatch, tmp_path):
    import types

    class _FakeScraper:
        def __init__(self, pairs, provider=None, full_history=False, data_dir=None):
            assert full_history is True
            self.p = tmp_path / "s.parquet"

        def run(self, as_of):
            import pyarrow as pa, pyarrow.parquet as pq
            pq.write_table(pa.table({"x": [1, 2, 3]}), self.p)
            return self.p

    monkeypatch.setattr("src.ingest.crypto.CryptoScraper", _FakeScraper)
    monkeypatch.setattr("src.ingest.crypto.DEFAULT_PAIRS", ["BTC/USD"])
    loaded = []
    monkeypatch.setattr("src.load.clickhouse.load",
                        lambda client, dataset, dt: loaded.append(dataset))

    n = backfill.backfill_crypto(ch_client=object())
    assert n == 3 and loaded == ["crypto_ohlcv"]
