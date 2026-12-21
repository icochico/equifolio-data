"""The price run: one session per folder, biggest names first, short runs fail."""
from __future__ import annotations

from datetime import UTC, datetime

import pytest

from src import runtime
from src.ingest import eod


def _provider(fetch):
    return eod.EodProvider("fake", False, "", fetch,
                           lambda text, sym: [{"symbol": sym, "dt": text, "open": 1.0, "high": 1.0,
                                               "low": 1.0, "close": 1.0, "volume": 1,
                                               "adj_close": 1.0, "source": "fake"}], ext="txt")


@pytest.fixture
def wired(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setattr(runtime, "eod_universe", lambda pg: [f"S{i:03d}" for i in range(100)])
    monkeypatch.setattr(runtime, "_by_dollar_volume", lambda: ["S099", "S050"])
    calls: list[tuple[str, str]] = []
    state = {"down_after": None}

    def fetch(sym, day, full):
        if state["down_after"] is not None and len(calls) >= state["down_after"]:
            raise OSError("Name or service not known")
        calls.append((sym, day))
        return "2026-12-18"

    monkeypatch.setattr(eod, "get_provider", lambda p=None: _provider(fetch))
    now = [datetime(2026, 12, 18, 22, 30, tzinfo=UTC)]      # Friday, after the close
    monkeypatch.setattr(eod, "_utcnow", lambda: now[0])
    # Files are stamped by the real clock, so the skip rule's cutoff is pinned.
    monkeypatch.setattr(eod, "latest_close", lambda n: datetime(2020, 1, 1, tzinfo=UTC))
    monkeypatch.setattr(eod, "session_date", lambda n: "2026-12-18")
    return calls, state, tmp_path


def test_the_session_a_run_belongs_to_is_new_yorks_not_utcs():
    """The 05:00 UTC settle run was dated the new UTC day, so it re-fetched
    every symbol into a new folder instead of finishing the evening's."""
    assert eod.session_date(datetime(2026, 12, 18, 22, 30, tzinfo=UTC)) == "2026-12-18"
    assert eod.session_date(datetime(2026, 12, 19, 5, 0, tzinfo=UTC)) == "2026-12-18"
    assert eod.session_date(datetime(2026, 12, 21, 15, 0, tzinfo=UTC)) == "2026-12-18"


def test_the_most_traded_symbols_are_priced_first(wired):
    calls, _, _ = wired
    runtime._ingest_eod(None)
    assert [s for s, _ in calls[:3]] == ["S099", "S050", "S000"] and len(calls) == 100


def test_a_run_cut_short_keeps_its_prices_fails_and_is_finished_by_the_next(wired):
    """18 December 2026: the network dropped at IDX, 3,498 of ~14,500 symbols
    were written and the run was recorded ok."""
    calls, state, root = wired
    state["down_after"] = 40
    with pytest.raises(RuntimeError, match="40 of 100"):
        runtime._ingest_eod(None)
    assert (root / "silver" / "eod" / "dt=2026-12-18" / "data.parquet").exists()
    state["down_after"] = None
    assert runtime._ingest_eod(None) == 100
    assert len(calls) == 100, "only the sixty it never reached were fetched"


def test_an_unparsed_earlier_day_is_written_from_disk_without_fetching(wired):
    calls, _, root = wired
    old = root / "bronze" / "fake" / "eod" / "dt=2026-12-16"
    old.mkdir(parents=True)
    (old / "ZZZ.txt").write_text("2026-12-16")
    runtime._ingest_eod(None)
    assert (root / "silver" / "eod" / "dt=2026-12-16" / "data.parquet").exists()
    assert {d for _, d in calls} == {"2026-12-18"}
