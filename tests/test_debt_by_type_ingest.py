"""Per-kind debt (filing_xbrl.add_debt_by_type) inside the fundamentals ingest.

From the 2026-11-10 review: TeraWulf's June and September 10-Qs were already
in the ingest watermark, so the per-kind debt read from them was computed and
thrown away by change detection; and a truncated cache file raised out of
`ingest_fundamentals`, so no company after it was normalized, on every run.
"""
from __future__ import annotations

import json

import pytest

from src.ingest import filing_xbrl as X
from src.ingest.edgar import ingest_fundamentals

ACCN = "0001083301-26-000166"
_META = {"accn": ACCN, "filed": "2026-08-05", "form": "10-Q", "fp": "Q2", "fy": 2026}
_K10 = {"accn": "0001083301-26-000031", "filed": "2026-02-27", "form": "10-K", "fp": "FY",
        "fy": 2025}


def _wulf_cf() -> dict:
    """companyfacts for TeraWulf's June 2026 10-Q: the only undimensioned
    debt fact is the convertibles."""
    rev = [{"start": "2026-04-01", "end": "2026-06-30", "val": 47.6e6, **_META}]
    return {"cik": 1083301, "facts": {"us-gaap": {
        "Revenues": {"units": {"USD": rev}},
        "Assets": {"units": {"USD": [{"end": "2026-06-30", "val": 7.4e9, **_META},
                                     {"end": "2025-12-31", "val": 6558182000, **_K10}]}},
        "ConvertibleDebt": {"units": {"USD": [{"end": "2026-06-30", "val": 1101976000, **_META},
                                              {"end": "2025-12-31", "val": 1582788000, **_K10}]}},
        "LongTermDebtNoncurrent": {"units": {"USD": [
            {"end": "2025-12-31", "val": 3052240000, **_K10}]}},
    }}}


def _doc(accn=ACCN, filed="2026-08-05"):
    return {"facts": {"us-gaap": {"LongTermDebtNoncurrent": {"units": {"USD": [
        {"end": "2026-06-30", "val": 4020400000, "accn": accn, "filed": filed, "form": "10-Q",
         "fp": "Q2", "fy": 2026, "by_type": True}]}}}}}


def _ingest(tmp_path, state, cfs=None):
    cfs = cfs or {"0001083301": _wulf_cf()}
    symbols = [{"cik": int(c), "ticker": t} for c, t in
               (("0001083301", "WULF"), ("0000000002", "BBB")) if c in cfs]
    return ingest_fundamentals(symbols, "2026-11-10", state=state, data_dir=tmp_path,
                               keep_bronze=False, fetch=lambda cik: cfs[cik])


def test_per_kind_debt_read_for_the_first_time_is_a_change(tmp_path, monkeypatch):
    calls = []

    def fetch(cik, accn, filed):
        calls.append(accn)
        return _doc(accn, filed)
    monkeypatch.setattr(X, "_fetch_debt_by_type", fetch)
    # Nothing filed since the watermark: before, the new lines were dropped.
    _, changed, _ = _ingest(tmp_path, {"WULF": "2026-08-05"})
    assert changed == ["WULF"] and calls == [ACCN]
    # Read from the cache on the next run, it is no change.
    _, changed, _ = _ingest(tmp_path, {"WULF": "2026-08-05"})
    assert changed == [] and calls == [ACCN]


def test_a_new_extraction_version_reads_the_filing_again_and_is_a_change(tmp_path, monkeypatch):
    cache = tmp_path / "bronze" / "edgar" / "debt_by_type"
    cache.mkdir(parents=True)
    (cache / f"{ACCN}.json").write_text(json.dumps({**_doc(), "v": X.DEBT_BY_TYPE_VERSION - 1}))
    monkeypatch.setattr(X, "_fetch_debt_by_type", lambda cik, accn, filed: _doc(accn, filed))
    _, changed, _ = _ingest(tmp_path, {"WULF": "2026-08-05"})
    assert changed == ["WULF"]
    assert json.loads((cache / f"{ACCN}.json").read_text())["v"] == X.DEBT_BY_TYPE_VERSION


def test_a_truncated_cache_file_is_read_again(tmp_path):
    (tmp_path / f"{ACCN}.json").write_text('{"facts": {"us-gaap": {"LongTer')
    calls = []

    def fetch(cik, accn, filed):
        calls.append(accn)
        return _doc(accn, filed)
    got = X.add_debt_by_type(_wulf_cf(), 1083301, tmp_path, fetch=fetch, since="2024-01-01")
    assert (got.points, got.fresh) == (1, 1) and calls == [ACCN]
    assert json.loads((tmp_path / f"{ACCN}.json").read_text())["facts"]


def test_the_cache_file_is_written_whole_or_not_at_all(tmp_path, monkeypatch):
    def interrupted(src, dst):
        raise OSError("disk full")
    monkeypatch.setattr(X.os, "replace", interrupted)
    with pytest.raises(OSError):
        X.add_debt_by_type(_wulf_cf(), 1083301, tmp_path, fetch=lambda c, a, f: _doc(a, f),
                           since="2024-01-01")
    assert not (tmp_path / f"{ACCN}.json").exists()


def test_a_per_kind_failure_never_stops_the_ingest(tmp_path, monkeypatch, capsys):
    def broken(*a, **k):
        raise PermissionError("cache unreadable")
    monkeypatch.setattr(X, "add_debt_by_type", broken)
    other = _wulf_cf()
    other["cik"] = 2
    _, changed, _ = _ingest(tmp_path, {}, {"0001083301": _wulf_cf(), "0000000002": other})
    assert changed == ["WULF", "BBB"]
    assert "per-kind debt skipped" in capsys.readouterr().out


def test_a_filing_with_no_single_instance_is_remembered(tmp_path, monkeypatch):
    """Several .xml files and no `_htm.xml`: asked again on every run before."""
    index = {"directory": {"item": [{"name": "a.xml"}, {"name": "b.xml"}]}}
    asked = []

    def get_text(url):
        asked.append(url)
        return json.dumps(index)
    monkeypatch.setattr(X.sec, "get_text", get_text)
    for _ in range(2):
        got = X.add_debt_by_type(_wulf_cf(), 1083301, tmp_path, since="2024-01-01")
        assert got.points == 0
    assert len(asked) == 1


def test_a_network_failure_is_tried_again(tmp_path, monkeypatch):
    asked = []

    def get_text(url):
        asked.append(url)
        raise ConnectionError("SEC down")
    monkeypatch.setattr(X.sec, "get_text", get_text)
    for _ in range(2):
        X.add_debt_by_type(_wulf_cf(), 1083301, tmp_path, since="2024-01-01")
    assert len(asked) == 2 and not list(tmp_path.glob("*.json"))
