"""The news command line: argument parsing and dispatch, with the runners and the
ClickHouse client replaced. Nothing here touches a database or the network."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from src.news import __main__ as cli
from src.news import earnings_comment, filings, macro, moves

TODAY = date(2026, 10, 22)


@pytest.fixture(autouse=True)
def stub(monkeypatch):
    monkeypatch.setattr(cli, "_ch_client", lambda: "CH")
    monkeypatch.setattr(cli, "_today", lambda: TODAY)


def test_backfill_filings_runs_nine_ten_day_chunks(monkeypatch):
    calls = []
    monkeypatch.setattr(filings, "run", lambda ch, since, **kw: calls.append((ch, since, kw)) or 3)
    assert cli.main(["backfill", "filings", "--days", "90"]) == 0
    assert len(calls) == 9
    assert calls[0][1] == TODAY - timedelta(days=90)
    sinces = [c[1] for c in calls]
    untils = [c[2]["until"] for c in calls]
    assert untils[:-1] == sinces[1:] and untils[-1] is None        # contiguous; the last runs to today
    assert all(c[0] == "CH" and c[2]["retry_empty"] is True for c in calls)


def test_backfill_filings_default_is_90_days(monkeypatch):
    calls = []
    monkeypatch.setattr(filings, "run", lambda ch, since, **kw: calls.append(since) or 0)
    cli.main(["backfill", "filings"])
    assert len(calls) == 9


def test_backfill_macro_months(monkeypatch):
    calls = []
    monkeypatch.setattr(macro, "backfill", lambda ch, start, end, **kw: calls.append((ch, start, end)) or 5)
    assert cli.main(["backfill", "macro", "--months", "12"]) == 0
    assert calls == [("CH", date(2025, 10, 22), TODAY)]


def test_backfill_earnings_comments_has_no_call_cap(monkeypatch):
    calls = []
    monkeypatch.setattr(earnings_comment, "run", lambda ch, today, **kw: calls.append((ch, today, kw)) or 7)
    assert cli.main(["backfill", "earnings-comments"]) == 0
    ch, today, kw = calls[0]
    assert (ch, today) == ("CH", TODAY)
    assert kw["symbols"] is None and kw["max_calls"] is None


def test_why_runs_close_mode_after_that_sessions_close(monkeypatch):
    calls = []
    monkeypatch.setattr(moves, "run", lambda ch, now, mode, **kw: calls.append((ch, now, mode)) or 4)
    assert cli.main(["why", "--session", "2026-10-20"]) == 0
    ch, now, mode = calls[0]
    assert mode == "close" and now == datetime(2026, 10, 20, 23, 15, tzinfo=timezone.utc)


def test_there_is_no_gdelt_backfill_and_bad_args_exit():
    with pytest.raises(SystemExit):
        cli.main(["backfill", "gdelt"])
    with pytest.raises(SystemExit):
        cli.main(["why", "--session", "not-a-date"])
    with pytest.raises(SystemExit):
        cli.main([])


def test_cli_silences_httpx_request_lines(monkeypatch):
    import logging
    monkeypatch.setattr(earnings_comment, "run", lambda *a, **kw: 0)
    logging.getLogger("httpx").setLevel(logging.NOTSET)
    logging.getLogger("httpcore").setLevel(logging.NOTSET)
    assert cli.main(["backfill", "earnings-comments"]) == 0
    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING
    assert logging.getLogger("httpcore").getEffectiveLevel() >= logging.WARNING
