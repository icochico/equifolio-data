"""Historical valuation across a split: the price is as traded, the share count restated.

A 10-Q filed after a split restates its comparative quarters' share counts onto
the post-split basis, and the snapshot reads each period's latest-filed count.
A pre-split price set beside it inflated market cap by the split ratio and
deflated EPS by it: ServiceNow's 5-for-1 of December 2025 read a $1.0T market
cap and a P/E near 580 from April to November 2025, against $164bn and ~93.
"""
from __future__ import annotations

import pytest

chdb = pytest.importorskip("chdb")

from src.load import compute as C  # noqa: E402
from executors import EXECUTORS  # noqa: E402  (compute puts metrics/engine on sys.path)

_DDL = [
    "CREATE TABLE financials_std (symbol String, period_end Date, period_type String, "
    "field String, value Float64, filed Date, first_filed Date DEFAULT filed, tag String DEFAULT '') "
    "ENGINE=MergeTree ORDER BY (symbol, period_end, field, filed)",
    "CREATE TABLE corporate_actions (symbol String, dt Date, kind String, amount Float64, "
    "ingested_at DateTime DEFAULT now()) ENGINE=ReplacingMergeTree(ingested_at) ORDER BY (symbol, dt, kind)",
    "CREATE TABLE price_marks (symbol String, dt Date, close Float64, filers UInt32, "
    "spread Float64, source String) ENGINE=MergeTree ORDER BY (symbol, dt)",
    "CREATE TABLE adr_ratios (symbol String, ratio Float64, ingested_at DateTime DEFAULT now()) "
    "ENGINE=ReplacingMergeTree(ingested_at) ORDER BY symbol",
]

#: 5-for-1 on 2025-12-15. Quarters before it were filed on 100 shares and
#: restated to 500 in the 10-Q of 2026-05-01; later quarters file 500.
_SPLIT = "2025-12-15"
_RESTATED = "2026-05-01"
_PRE = [("2024-06-30", "2024-08-01"), ("2024-09-30", "2024-11-01"), ("2024-12-31", "2025-02-01"),
        ("2025-03-31", "2025-05-01"), ("2025-06-30", "2025-08-01"), ("2025-09-30", "2025-11-01")]
_POST = [("2025-12-31", "2026-02-01"), ("2026-03-31", "2026-05-01")]


def _session(rows: list[str], marks: str):
    from chdb import session as chs
    s = chs.Session()
    for ddl in _DDL:
        s.query(ddl)
    s.query(f"INSERT INTO corporate_actions (symbol, dt, kind, amount) VALUES ('SPL','{_SPLIT}','split',5)")
    s.query("INSERT INTO financials_std (symbol, period_end, period_type, field, value, filed, first_filed) "
            "VALUES " + ",".join(rows))
    s.query("INSERT INTO price_marks VALUES " + marks)
    s.query(f"CREATE VIEW prices AS {C._prices_sql(None, years=0)}")
    s.query(f"CREATE VIEW fundamentals_snapshot AS {C._fundamentals_snapshot_sql()}")
    s.query(f"CREATE VIEW cover_shares AS {C._COVER_SHARES_SQL}")
    return s


def _metric(s, mid: str) -> dict[str, float]:
    out = str(s.query(f"SELECT dt, {mid} FROM ({EXECUTORS[mid]()}) WHERE {mid} IS NOT NULL",
                      "TabSeparated")).strip()
    return {d: round(float(v), 4) for d, v in (ln.split("\t") for ln in out.splitlines())}


def _quarterly_rows(with_cover: bool = False) -> list[str]:
    rows = []

    def r(pe, f, v, filed, first):
        rows.append(f"('SPL','{pe}','quarterly','{f}',{v},'{filed}','{first}')")

    for pe, filed in _PRE:
        for f, v in (("revenue", 1000), ("net_income", 100)):
            r(pe, f, v, filed, filed)
            r(pe, f, v, _RESTATED, filed)
        r(pe, "shares_diluted", 100, filed, filed)
        r(pe, "shares_diluted", 500, _RESTATED, filed)
        if with_cover:
            r(pe, "shares_outstanding", 100, filed, filed)
            r(pe, "shares_outstanding", 500, _RESTATED, filed)
    for pe, filed in _POST:
        for f, v in (("revenue", 1000), ("net_income", 100), ("shares_diluted", 500)):
            r(pe, f, v, filed, filed)
    return rows


#: Pre-split at $50 (the Q1 2025 snapshot), post-split at $10 (Q1 2026's).
_MARKS = "('SPL','2025-06-15',50,10,0,'sec_13f'),('SPL','2026-06-15',10,10,0,'sec_13f')"


def test_a_pre_split_price_is_valued_on_the_pre_split_share_count():
    s = _session(_quarterly_rows(), _MARKS)
    try:
        # 100 shares x $50, not the restated 500 x $50.
        assert _metric(s, "market_cap") == {"2025-06-15": 5000.0, "2026-06-15": 5000.0}
        # TTM EPS 400 / 100 = 4.00 pre-split, 400 / 500 = 0.80 after.
        assert _metric(s, "pe_ratio") == {"2025-06-15": 12.5, "2026-06-15": 12.5}
    finally:
        s.close()


def test_a_restated_cover_count_is_put_on_the_price_basis_too():
    # The cover-page count, restated alongside, must not lift market value back
    # to the post-split count through greatest(diluted, cover).
    s = _session(_quarterly_rows(with_cover=True), _MARKS)
    try:
        assert _metric(s, "market_cap") == {"2025-06-15": 5000.0, "2026-06-15": 5000.0}
    finally:
        s.close()


def test_an_annual_filer_restated_after_a_split():
    # A 20-F filer: FY2024 filed on 100 shares, restated to 500 in the FY2025
    # 20-F filed after the split.
    rows = []
    for f, v1, v2 in (("revenue", 4000, 4000), ("net_income", 400, 400), ("shares_diluted", 100, 500)):
        rows.append(f"('SPL','2024-12-31','annual','{f}',{v1},'2025-04-01','2025-04-01')")
        rows.append(f"('SPL','2024-12-31','annual','{f}',{v2},'2026-04-01','2025-04-01')")
    for f, v in (("revenue", 4000), ("net_income", 400), ("shares_diluted", 500)):
        rows.append(f"('SPL','2025-12-31','annual','{f}',{v},'2026-04-01','2026-04-01')")
    s = _session(rows, _MARKS)
    try:
        assert _metric(s, "market_cap") == {"2025-06-15": 5000.0, "2026-06-15": 5000.0}
        assert _metric(s, "pe_ratio") == {"2025-06-15": 12.5, "2026-06-15": 12.5}
    finally:
        s.close()
