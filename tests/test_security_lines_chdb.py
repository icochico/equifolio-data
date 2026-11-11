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
    "CREATE TABLE eod_bars (symbol String, dt Date, close Float64) "
    "ENGINE=MergeTree ORDER BY (symbol, dt)",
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

# Lines whose holders differ by quarter: (symbol, cik, {quarter: holders},
# days since its last bar or None, cover-listed class). From the live
# database, 2026-11-10: each of these issuers' only priced line had been
# classed non-common, so it lost its market cap.
_Q2, _Q3 = "2026-06-30", "2026-09-30"
_HISTORY = [
    # Two Harbors' new ticker TWOD: the old TWO keeps its June holders, unpriced.
    ("TWO", 1465740, {_Q2: 235, _Q3: 2}, 78, False), ("TWOD", 1465740, {}, 4, False),
    ("TWO-PA", 1465740, {}, 4, False),
    # A SPAC's priced shares beside its old name's unit, warrant and right;
    # the cover parser read the unit as its Class A shares (2026-07-23 10-Q).
    ("ATLQ", 2128739, {_Q3: 7}, 1, False), ("JABRU", 2128739, {_Q2: 38, _Q3: 3}, None, True),
    ("JABRW", 2128739, {}, None, False), ("ATLQW", 2128739, {}, 1, False),
    ("ATLQU", 2128739, {}, None, False),
    ("NCO", 2116230, {_Q3: 2}, 1, False), ("NCOOU", 2116230, {_Q3: 3}, None, False),
    ("NCOOR", 2116230, {}, 1, False),
    # A warrant in the Nasdaq fifth-letter notation with more holders.
    ("CDT", 1896212, {_Q2: 8}, 1, False), ("CDTTW", 1896212, {_Q2: 14, _Q3: 3}, None, False),
    # An OTC foreign line, the only one priced, beside its unpriced ADR ticker.
    ("WILC", 1030997, {_Q2: 20}, 60, False), ("WILCF", 1030997, {}, 2, False),
    # An issuer listing only preferreds: neither is its common stock.
    ("SNUS-PH", 811830, {}, 1, False), ("SNUS-PI", 811830, {_Q3: 4}, None, False),
    ("AILLP", 18654, {}, 1, False), ("AILLI", 18654, {}, 1, False),     # Ameren Illinois
    # Two priced lines: June's holders favour one, September's the other.
    ("OLDH", 900001, {_Q2: 50, _Q3: 1}, 1, False), ("NEWH", 900001, {_Q3: 10}, 1, False),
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
    lines = [(y, c, {_Q3: n} if n else {}, 1 if recent else 90, cls)
             for y, c, n, recent, cls in _LINES] + _HISTORY
    s.query("INSERT INTO company_profiles VALUES "
            + ",".join(f"('{y}',{c})" for y, c, *_ in lines))
    s.query("INSERT INTO snap_13f_holder_counts VALUES "
            + ",".join(f"('{y}','{q}',{n})" for y, _, held, *_ in lines for q, n in held.items()))
    # Every line has a June bar; the bars' newest day is today.
    s.query("INSERT INTO eod_bars VALUES ('ZZZZ', today(), 1),"
            + ",".join(f"('{y}','2026-06-30',1)" for y, *_ in lines))
    s.query("INSERT INTO eod_bars VALUES "
            + ",".join(f"('{y}',today() - {ago},1)"
                       for y, _, _, ago, _ in lines if ago is not None))
    s.query("INSERT INTO class_shares VALUES "
            + ",".join(f"('{y}',{c})" for y, c, _, _, cls in lines if cls))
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


def test_a_renamed_issuer_s_priced_ticker_is_its_common_stock(non_common):
    """TWO's 235 June holders, unpriced since August, outranked TWOD."""
    assert "TWOD" not in non_common and {"TWO", "TWO-PA"} <= non_common


def test_units_and_warrants_never_beat_the_priced_shares(non_common):
    assert not {"ATLQ", "NCO", "CDT"} & non_common
    assert {"JABRU", "JABRW", "ATLQW", "ATLQU", "NCOOU", "NCOOR", "CDTTW"} <= non_common


def test_the_only_priced_line_of_a_foreign_issuer_is_common(non_common):
    assert "WILCF" not in non_common and "WILC" in non_common


def test_holders_count_in_the_latest_settled_quarter_only(non_common):
    assert "NEWH" not in non_common and "OLDH" in non_common


def test_an_issuer_of_preferreds_only_has_no_common_line(non_common):
    assert {"SNUS-PH", "SNUS-PI", "AILLP", "AILLI"} <= non_common
