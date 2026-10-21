"""Reused tickers, told from re-papered securities by the gap between them."""
from __future__ import annotations

from datetime import date

import pytest

from src.transform.ticker_epochs import drop_before, security_since

pl = pytest.importorskip("polars")


def test_a_ticker_taken_over_after_a_silence_is_a_new_security():
    rows = [("SPCX", "19423L672", date(2026, 4, 7), "COLLABORATIVE INVT SER TR SPAC"),
            ("SPCX", "19423L672", date(2021, 3, 1), "COLLABORATIVE INVT SER TR SPAC"),
            ("SPCX", "84615Q103", date(2026, 6, 15), "SPACE EXPL TECHNOLOGIES CORP C"),
            ("SPCX", "84615Q103", date(2026, 9, 30), "SPACE EXPL TECHNOLOGIES CORP C")]
    got = security_since(rows)["SPCX"]
    assert got["since"] == date(2026, 6, 15)
    assert got["prior_issuer"].startswith("COLLABORATIVE")


def test_a_redomicile_keeps_its_history():
    """Atlassian moved from a UK plc to a Delaware corporation in October 2022,
    a new CUSIP the next day: the same shares, re-papered."""
    rows = [("TEAM", "G06242104", date(2022, 10, 3), "ATLASSIAN CORP PLC CLA (GBR)"),
            ("TEAM", "049468101", date(2022, 10, 4), "ATLASSIAN CORP CL A(DE)")]
    assert security_since(rows) == {}


def test_marks_from_before_the_current_security_are_dropped():
    since = {"SPCX": {"since": date(2026, 6, 15), "issuer": "", "prior_issuer": ""}}
    marks = pl.DataFrame({"symbol": ["SPCX", "SPCX", "SPCX", "AAPL"],
                          "dt": [date(2026, 4, 6), date(2026, 6, 12), date(2026, 9, 30),
                                 date(2020, 1, 2)],
                          "close": [22.65, 140.0, 150.86, 75.0]})
    out = drop_before(marks, since)
    # The first session (12 June) settles its fail on the 15th and is kept.
    assert out.sort("dt")["close"].to_list() == [75.0, 140.0, 150.86]
