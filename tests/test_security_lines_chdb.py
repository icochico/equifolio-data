"""Which of an issuer's tickers is its common stock (security_lines), in chdb.

Cases from the 2026-11-10 audit: Soluna's preferred SLNHP was valued at
$2.69bn on the common's share count, and peer lists showed it in SLNH's place.
"""
from __future__ import annotations

import pytest

chdb = pytest.importorskip("chdb")

from src.transform import security_lines as L  # noqa: E402

_DDL = [
    "CREATE TABLE company_profiles (symbol String, cik UInt32) ENGINE=MergeTree ORDER BY symbol",
    "CREATE TABLE class_shares (symbol String, cik UInt64) ENGINE=MergeTree ORDER BY symbol",
    "CREATE TABLE snap_13f_holder_counts (symbol String, period_end Date, n UInt64) "
    "ENGINE=MergeTree ORDER BY symbol",
    "CREATE TABLE snap_market_cap (symbol String, mcap Float64, last_dt Date) "
    "ENGINE=MergeTree ORDER BY symbol",
]

# (symbol, cik, 13F holders in the settled quarters, priced lately, cover-listed class)
_LINES = [
    ("SLNH", 64463, 101, True, False), ("SLNHP", 64463, 3, True, False),     # common, preferred
    ("BRKR", 1109354, 421, True, False), ("BRKRP", 1109354, 35, True, False),
    ("INVU", 862651, 0, False, False), ("INVUP", 862651, 0, False, False),   # neither held
    # Alphabet: two common classes on the cover, and two notes.
    ("GOOG", 1652044, 5235, True, True), ("GOOGL", 1652044, 5782, True, True),
    ("GOOGN", 1652044, 0, True, False), ("GOOGM", 1652044, 0, True, False),
    # Teva: the OTC line outnumbers the ADR in the newest quarter only (a
    # CUSIP glitch) and is not priced lately.
    ("TEVA", 818686, 679, True, False), ("TEVJF", 818686, 295, False, False),
    # A SPAC's warrants can have more holders than its shares.
    ("AERT", 1853044, 4, True, False), ("AERTW", 1853044, 17, True, False),
    # JPMorgan's preferred in the dash notation, more widely held in a fixture.
    ("JPM", 19617, 5, True, False), ("JPM-PC", 19617, 9, True, False),
    ("CRWV", 1769628, 900, True, True),                                     # one line
]


@pytest.fixture(scope="module")
def non_common():
    from chdb import session
    s = session.Session()
    s.query("DROP DATABASE IF EXISTS seclines")
    s.query("CREATE DATABASE seclines ENGINE = Atomic")
    s.query("USE seclines")
    for ddl in _DDL:
        s.query(ddl)
    s.query("INSERT INTO company_profiles VALUES "
            + ",".join(f"('{y}',{c})" for y, c, *_ in _LINES))
    s.query("INSERT INTO snap_13f_holder_counts VALUES "
            + ",".join(f"('{y}','2026-06-30',{n})" for y, _, n, *_ in _LINES if n))
    s.query("INSERT INTO snap_market_cap VALUES "
            + ",".join(f"('{y}',1e9,today() - {1 if recent else 90})"
                       for y, _, _, recent, _ in _LINES))
    s.query("INSERT INTO class_shares VALUES "
            + ",".join(f"('{y}',{c})" for y, c, _, _, cls in _LINES if cls))
    out = str(s.query(f"SELECT symbol FROM ({L.NON_COMMON_SQL}) ORDER BY symbol", "CSV"))
    return {line.strip('"') for line in out.split()}


def test_a_preferred_is_not_common_stock(non_common):
    assert {"SLNHP", "BRKRP", "INVUP", "JPM-PC"} <= non_common
    assert not {"SLNH", "BRKR", "INVU", "JPM"} & non_common


def test_every_common_class_the_cover_lists_stays_and_the_notes_go(non_common):
    assert not {"GOOG", "GOOGL"} & non_common
    assert {"GOOGN", "GOOGM"} <= non_common


def test_a_line_not_priced_lately_is_not_the_main_one(non_common):
    assert "TEVA" not in non_common and "TEVJF" in non_common


def test_warrants_never_displace_the_shares(non_common):
    assert "AERT" not in non_common and "AERTW" in non_common


def test_a_single_line_issuer_is_untouched(non_common):
    assert "CRWV" not in non_common
