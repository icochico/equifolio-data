"""Re-stamping symbols on already-ingested ownership silver."""
from __future__ import annotations

import pytest

from src.api import queries
from src.transform.remap import fill_symbols

pl = pytest.importorskip("polars")

from src.transform.remap import distinct_issuers, remap_dataset, remap_file  # noqa: E402


def test_blank_symbols_are_filled_from_the_cusip_map():
    rows = [{"symbol": "", "cusip": "037833100"}, {"symbol": "", "cusip": "594918104"}]
    out, filled = fill_symbols(rows, {"037833100": "AAPL", "594918104": "MSFT"})
    assert filled == 2
    assert [r["symbol"] for r in out] == ["AAPL", "MSFT"]


def test_an_existing_symbol_is_never_overwritten():
    """A later ingest may have resolved it against a better map; this job is not
    the authority on a row that already has an answer."""
    rows = [{"symbol": "GOOGL", "cusip": "02079K305"}]
    out, filled = fill_symbols(rows, {"02079K305": "GOOG"})
    assert filled == 0 and out[0]["symbol"] == "GOOGL"


def test_an_unmapped_cusip_stays_blank_rather_than_guessing():
    rows = [{"symbol": "", "cusip": "999999999"}]
    out, filled = fill_symbols(rows, {"037833100": "AAPL"})
    assert filled == 0 and out[0]["symbol"] == ""


def _write(tmp_path, dataset, dt, rows):
    part = tmp_path / "silver" / dataset / f"dt={dt}"
    part.mkdir(parents=True)
    pl.DataFrame(rows).write_parquet(part / "data.parquet")
    return part / "data.parquet"


def test_remap_file_rewrites_only_the_blank_rows(tmp_path):
    path = _write(tmp_path, "institutional_holdings", "2026-06-30", [
        {"symbol": "", "cusip": "037833100", "shares": 10.0},
        {"symbol": "MSFT", "cusip": "594918104", "shares": 20.0},
        {"symbol": "", "cusip": "999999999", "shares": 30.0},
    ])
    assert remap_file(path, {"037833100": "AAPL", "594918104": "OTHER"}) == 1

    out = pl.read_parquet(path)
    assert out["symbol"].to_list() == ["AAPL", "MSFT", ""]
    assert out["shares"].to_list() == [10.0, 20.0, 30.0], "other columns are untouched"


def test_remap_is_idempotent(tmp_path):
    path = _write(tmp_path, "institutional_holdings", "2026-06-30",
                  [{"symbol": "", "cusip": "037833100", "shares": 1.0}])
    cmap = {"037833100": "AAPL"}
    assert remap_file(path, cmap) == 1
    assert remap_file(path, cmap) == 0, "a second pass has nothing left to fill"


def test_a_dry_run_reports_without_writing(tmp_path):
    path = _write(tmp_path, "institutional_holdings", "2026-06-30",
                  [{"symbol": "", "cusip": "037833100", "shares": 1.0}])
    assert remap_file(path, {"037833100": "AAPL"}, dry_run=True) == 1
    assert pl.read_parquet(path)["symbol"].to_list() == [""], "dry run left the file alone"


def test_remap_dataset_returns_only_the_partitions_it_changed(tmp_path):
    _write(tmp_path, "institutional_holdings", "2026-03-31",
           [{"symbol": "", "cusip": "037833100", "shares": 1.0}])
    _write(tmp_path, "institutional_holdings", "2026-06-30",
           [{"symbol": "MSFT", "cusip": "594918104", "shares": 2.0}])

    touched = remap_dataset(str(tmp_path), "institutional_holdings", {"037833100": "AAPL"})
    assert touched == {"2026-03-31": 1}, "an unchanged partition needs no reload"


def test_distinct_issuers_feeds_the_cusip_bootstrap(tmp_path):
    _write(tmp_path, "institutional_holdings", "2026-06-30", [
        {"symbol": "", "cusip": "037833100", "issuer": "APPLE INC"},
        {"symbol": "", "cusip": "037833100", "issuer": "APPLE INC"},
        {"symbol": "", "cusip": "594918104", "issuer": ""},
    ])
    out = distinct_issuers(str(tmp_path), "institutional_holdings")
    assert out == [{"cusip": "037833100", "issuer": "APPLE INC"}], "deduped, blanks dropped"


def test_metric_series_can_pin_one_grid():
    """A metric is computed on several grids; without a filter the series
    interleaves a company's quarters with its fiscal years."""
    sql, params = queries.metric_series("aapl", "net_margin", period_type="annual")
    assert "period_type = {ptype:String}" in sql
    assert params["ptype"] == "annual" and params["symbol"] == "AAPL"

    sql, params = queries.metric_series("AAPL", "net_margin")
    assert "period_type = {ptype" not in sql, "unfiltered stays the default"
    assert "AS value, period_type FROM" in sql, "the grid is always reported"


def test_repeated_position_lines_are_summed_in_the_same_pass(tmp_path):
    """Unsummed lines are not just verbose — the serving table's sort key keeps
    one of them and silently drops the rest."""
    path = _write(tmp_path, "institutional_holdings", "2026-06-30", [
        {"holder_cik": 1, "holder_name": "F", "symbol": "", "cusip": "882508104",
         "issuer": "TEXAS INSTRUMENTS", "period_end": "2026-06-30",
         "shares": 100.0, "value": 1000.0, "filed": "2026-08-14"},
        {"holder_cik": 1, "holder_name": "F", "symbol": "", "cusip": "882508104",
         "issuer": "TEXAS INSTRUMENTS", "period_end": "2026-06-30",
         "shares": 250.0, "value": 2500.0, "filed": "2026-08-14"},
        {"holder_cik": 2, "holder_name": "G", "symbol": "", "cusip": "882508104",
         "issuer": "TEXAS INSTRUMENTS", "period_end": "2026-06-30",
         "shares": 7.0, "value": 70.0, "filed": "2026-08-14"},
    ])
    remap_file(path, {"882508104": "TXN"})

    out = pl.read_parquet(path).sort("holder_cik")
    assert len(out) == 2, "one row per filer per security"
    assert out["shares"].to_list() == [350.0, 7.0]
    assert out["value"].to_list() == [3500.0, 70.0]
    assert out["symbol"].to_list() == ["TXN", "TXN"]


def test_two_filers_holding_the_same_security_are_not_merged(tmp_path):
    path = _write(tmp_path, "institutional_holdings", "2026-06-30", [
        {"holder_cik": 1, "holder_name": "F", "symbol": "", "cusip": "037833100",
         "issuer": "APPLE INC", "period_end": "2026-06-30",
         "shares": 10.0, "value": 100.0, "filed": "2026-08-14"},
        {"holder_cik": 2, "holder_name": "G", "symbol": "", "cusip": "037833100",
         "issuer": "APPLE INC", "period_end": "2026-06-30",
         "shares": 20.0, "value": 200.0, "filed": "2026-08-14"},
    ])
    remap_file(path, {"037833100": "AAPL"})
    assert len(pl.read_parquet(path)) == 2


def test_one_securitys_quarters_stay_separate(tmp_path):
    path = _write(tmp_path, "institutional_holdings", "2026-06-30", [
        {"holder_cik": 1, "holder_name": "F", "symbol": "", "cusip": "037833100",
         "issuer": "APPLE INC", "period_end": "2026-03-31",
         "shares": 10.0, "value": 100.0, "filed": "2026-05-14"},
        {"holder_cik": 1, "holder_name": "F", "symbol": "", "cusip": "037833100",
         "issuer": "APPLE INC", "period_end": "2026-06-30",
         "shares": 20.0, "value": 200.0, "filed": "2026-08-14"},
    ])
    remap_file(path, {"037833100": "AAPL"})
    assert len(pl.read_parquet(path)) == 2, "a position history is not a duplicate"


def test_a_remapped_part_keeps_its_place_in_write_order(tmp_path):
    """A rebuild reloads parts by write time (`rebuild.parts`). A remap that
    stamped the rewrite as now put an August 13F after September's
    restatement of it, and the superseded rows won. Its loaded marker goes,
    so a load that skips loaded parts still inserts the corrected rows."""
    import os
    path = _write(tmp_path, "institutional_holdings", "2026-08-14", [
        {"symbol": "", "cusip": "037833100", "shares": 10.0}])
    os.utime(path, (1_000, 1_000))
    marker = f"{path}.loaded"
    open(marker, "w").close()
    os.utime(marker, (1_000, 1_000))
    assert remap_file(path, {"037833100": "AAPL"}) == 1
    assert os.path.getmtime(path) == 1_000
    assert not os.path.exists(marker)


def test_an_untouched_part_is_checked_without_reading_it_whole(tmp_path, monkeypatch):
    """Most parts have nothing to fill. Reading and grouping each in full took
    3.2 GB for the largest, near all the scheduler's container has."""
    path = _write(tmp_path, "institutional_holdings", "2026-08-01", [
        {"symbol": "AAPL", "cusip": "037833100", "holder_cik": 1, "period_end": "2026-06-30",
         "filed": "2026-08-01", "shares": 10.0, "value": 5.0}])
    monkeypatch.setattr(pl, "read_parquet", lambda *a, **k: pytest.fail("read the part whole"))
    assert remap_file(path, {"037833100": "AAPL"}) == 0


def test_a_part_with_no_repeated_lines_is_filled_without_regrouping_it(tmp_path, monkeypatch):
    """Grouping nine million rows to sum lines that do not repeat took the
    rewrite of the largest part to 3.5 GB."""
    from src.transform import remap

    path = _write(tmp_path, "institutional_holdings", "2026-08-02", [
        {"symbol": s, "cusip": c, "holder_cik": 1, "period_end": "2026-06-30",
         "filed": "2026-08-01", "shares": 10.0, "value": 5.0}
        for s, c in (("", "037833100"), ("MSFT", "594918104"))])
    monkeypatch.setattr(remap, "consolidate", lambda df: pytest.fail("regrouped"))
    assert remap_file(path, {"037833100": "AAPL"}) == 1
    assert pl.read_parquet(path)["symbol"].to_list() == ["AAPL", "MSFT"]
    assert pl.read_parquet(f"{path}.remap-pending")["symbol"].to_list() == ["AAPL"]
