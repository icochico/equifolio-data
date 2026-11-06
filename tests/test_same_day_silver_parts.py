"""A second run on the same day adds a silver part; it does not overwrite the
first run's rows, which would then live only in ClickHouse and be lost to a
rebuild from silver."""
from __future__ import annotations

import types
from datetime import date

import pytest

pl = pytest.importorskip("polars")

from src.load.clickhouse import silver_files  # noqa: E402


def _symbols(root, dataset, dt):
    parts = silver_files(str(root), dataset, dt)
    return sorted(pl.concat([pl.read_parquet(p) for p in parts])["symbol"].to_list())


def _release(root, accession, text):
    d = root / "bronze" / "release_text"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{accession}.txt").write_text(text)
    return d


def test_eps_guidance_runs_on_one_day_both_keep_their_rows(tmp_path):
    from src.ingest import eps_guidance

    a = {"symbol": "AAA", "cik": 1, "accession": "0000000001-26-000001", "filed": "2026-11-02"}
    b = {"symbol": "BBB", "cik": 2, "accession": "0000000002-26-000001", "filed": "2026-11-02"}
    text = ("For the fourth quarter, the Company expects non-GAAP diluted earnings per share "
            "of $1.20 to $1.30. Fourth quarter diluted earnings per share was $1.10.")
    cache = _release(tmp_path, a["accession"], text)
    _release(tmp_path, b["accession"], text)
    for f in (a, b):
        eps_guidance.ingest_filings([f], as_of="2026-11-02", data_dir=str(tmp_path),
                                    cache_dir=cache)
    assert _symbols(tmp_path, "eps_guidance", "2026-11-02") == ["AAA", "BBB"]


def test_deal_runs_on_one_day_both_keep_their_rows(tmp_path, monkeypatch):
    from src.ingest import deals

    batches = iter([[("AAA", 1, "A Corp", "acc-1", "2026-11-02", "u1")],
                    [("BBB", 2, "B Corp", "acc-2", "2026-11-02", "u2")]])
    monkeypatch.setattr(deals, "candidates", lambda ch, since, symbols: next(batches))
    monkeypatch.setattr(deals, "filing_text", lambda url, acc, cache: "text")
    monkeypatch.setattr(deals, "parse_deal", lambda text, company: {"target": company})
    for _ in range(2):
        deals.ingest(None, since="2026-10-23", as_of="2026-11-02", data_dir=str(tmp_path))
    assert _symbols(tmp_path, "corporate_deals", "2026-11-02") == ["AAA", "BBB"]


def test_sixk_runs_on_one_day_both_keep_their_rows(tmp_path, monkeypatch):
    """The second run of a company's 6-K writes only the fields the first did
    not (they are on file by then); written over part-0, the first run's rows
    left silver."""
    from src.ingest import sixk_results
    from src.load import clickhouse

    q = date(2026, 9, 30)
    runs = iter([{"revenue": 10.0}, {"net_income": 2.0}])

    def company(ch, fx, symbol, cik, data_dir=None):
        vals = next(runs)
        return {q: vals}, "USD", {(q, f): ("acc", date(2026, 11, 2)) for f in vals}

    class Ch:
        def query(self, sql, parameters=None):
            rows = [(date(2025, 12, 31),)] if "max(period_end)" in sql else []
            return types.SimpleNamespace(result_rows=rows)

    loaded: list[list] = []
    monkeypatch.setattr(sixk_results, "company", company)
    monkeypatch.setattr(clickhouse, "load", lambda ch, ds, dt, data_dir=None, **kw:
                        loaded.append(kw.get("files")) or 1)
    fx = types.SimpleNamespace(to_usd=lambda v, ccy, end, start: (v,))
    for _ in range(2):
        sixk_results.ingest(Ch(), fx, "AAA", 7, str(tmp_path), "2026-11-02")
    parts = silver_files(str(tmp_path), "financials_std", "2026-11-02-sixk-7")
    got = pl.concat([pl.read_parquet(p) for p in parts])
    assert sorted(got["field"].to_list()) == ["net_income", "revenue"]
    assert all(f is not None and len(f) == 1 for f in loaded), "each run loads its own part"
