"""Pins the ban on fetching from press-release wires and FRED."""
from __future__ import annotations

from pathlib import Path

FORBIDDEN = ("businesswire.com", "prnewswire.com", "globenewswire.com",
             "fred.stlouisfed.org", "api.stlouisfed.org")


def test_no_code_fetches_from_excluded_sources():
    hits = [(str(p), h) for p in Path("src").rglob("*.py")
            for h in FORBIDDEN if h in p.read_text()]
    assert hits == []
