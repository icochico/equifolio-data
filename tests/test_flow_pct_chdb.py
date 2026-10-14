"""Net 13F flow as a share of shares outstanding, run in ClickHouse (chdb).

A share count is not comparable across companies (Apple has ~15bn shares, a
small S&P member ~100M), so the Overview compares the flow as a percentage.
"""
from __future__ import annotations

import pytest

chdb = pytest.importorskip("chdb")

import executors as E  # noqa: E402

_DDL = [
    "CREATE TABLE institutional_holdings (symbol String, holder_cik UInt64, period_end Date, "
    "shares Float64, value Float64, filed Date) ENGINE=ReplacingMergeTree ORDER BY (symbol, period_end, holder_cik)",
    "CREATE TABLE financials_std (symbol String, period_end Date, period_type String, statement String, "
    "field String, value Float64, filed Date) ENGINE=MergeTree ORDER BY (symbol, period_end, field, filed)",
    "CREATE TABLE adr_ratios (symbol String, ratio Float64, ingested_at DateTime DEFAULT now()) "
    "ENGINE=ReplacingMergeTree(ingested_at) ORDER BY symbol",
    "CREATE TABLE class_shares (symbol String, cik UInt64 DEFAULT 0, shares Float64, total_shares Float64, as_of Date, filed Date, "
    "ingested_at DateTime DEFAULT now()) ENGINE=ReplacingMergeTree(ingested_at) ORDER BY (symbol, as_of)",
]


def _hold(sym, q, a, b):
    return f"('{sym}',1,'{q}',{a},0,'2026-08-01'),('{sym}',2,'{q}',{b},0,'2026-08-01')"


def _cover(sym, d, n):
    return f"('{sym}','{d}','quarterly','dei','shares_outstanding',{n},'{d}')"


@pytest.fixture(scope="module")
def flows():
    from chdb import session
    s = session.Session()
    s.query("DROP DATABASE IF EXISTS flowpct")
    s.query("CREATE DATABASE flowpct ENGINE = Atomic")
    s.query("USE flowpct")
    for ddl in _DDL:
        s.query(ddl)
    s.query("INSERT INTO institutional_holdings (symbol, holder_cik, period_end, shares, value, filed) VALUES "
            + ",".join([_hold("AAA", "2026-03-31", 2e6, 3e6), _hold("AAA", "2026-06-30", 3e6, 3e6),
                        # BBB skips a quarter: Sep 2025 to Jun 2026 is not a quarter's flow
                        _hold("BBB", "2025-09-30", 2e6, 2e6), _hold("BBB", "2026-06-30", 4e6, 4e6),
                        # an ADR: 13F counts depositary shares, 1 ADS = 5 ordinary shares
                        _hold("ADR", "2026-03-31", 1e6, 1e6), _hold("ADR", "2026-06-30", 1.5e6, 1.5e6),
                        # FLNC-like: 100M shares in all, of which 80M are the listed Class A
                        _hold("CLS", "2026-03-31", 1e6, 1e6), _hold("CLS", "2026-06-30", 1.4e6, 1.4e6)])
            # Filer 9 reports June only (it files every other quarter), so its 5M
            # AAA shares are no purchase. Filer 3 filed in March too (for ZZZ), so
            # its new 1M AAA position is one.
            + ",('AAA',9,'2026-06-30',5e6,0,'2026-08-01'),('AAA',3,'2026-06-30',1e6,0,'2026-08-01')"
            + ",('ZZZ',3,'2026-03-31',1e6,0,'2026-05-01')")
    s.query("INSERT INTO financials_std (symbol, period_end, period_type, statement, field, value, filed) VALUES "
            + ",".join([_cover("AAA", "2026-05-01", 1e8), _cover("AAA", "2026-08-01", 1e8),
                        _cover("BBB", "2026-05-01", 1e8), _cover("ADR", "2026-05-01", 1e8),
                        _cover("CLS", "2026-05-01", 1e8)]))
    s.query("INSERT INTO class_shares (symbol, shares, total_shares, as_of, filed) VALUES "
            "('CLS', 8e7, 1e8, '2026-05-01', '2026-05-05')")
    s.query("INSERT INTO adr_ratios (symbol, ratio) VALUES ('ADR', 5)")
    rows = {}
    for metric in ("institutional_net_flow_pct", "institutional_net_flow"):
        out = str(s.query(E.render(metric), "TabSeparated")).strip()
        for ln in out.splitlines():
            sym, d, v = ln.split("\t")
            rows[(metric, sym, d)] = None if v == "\\N" else float(v)
    return rows


def test_the_flow_is_a_percentage_of_the_quarter_end_share_count(flows):
    assert flows[("institutional_net_flow_pct", "ADR", "2026-06-30")] / 5 == pytest.approx(1.0)  # +1M of 100M


def test_the_first_quarter_on_file_has_no_flow(flows):
    # lagInFrame's default of 0 would report the whole holding as bought.
    assert flows.get(("institutional_net_flow_pct", "AAA", "2026-03-31")) is None


def test_a_flow_across_a_missing_quarter_is_not_reported(flows):
    assert flows.get(("institutional_net_flow_pct", "BBB", "2026-06-30")) is None


def test_depositary_shares_are_scaled_to_ordinary_shares(flows):
    assert flows[("institutional_net_flow_pct", "ADR", "2026-06-30")] == pytest.approx(5.0)       # +1M ADS = 5M of 100M


def test_only_filers_that_reported_both_quarters_count(flows):
    # Filer 3 filed in March (ZZZ) and June, so its new 1M AAA position is a
    # purchase; filer 9 filed only in June, so its 5M are not.
    assert flows[("institutional_net_flow", "AAA", "2026-06-30")] == pytest.approx(2e6)
    assert flows[("institutional_net_flow_pct", "AAA", "2026-06-30")] == pytest.approx(2.0)


def test_a_multi_class_companys_flow_is_measured_against_its_listed_class(flows):
    # +0.8M of the 80M listed Class A is 1%, not 0.8% of all 100M shares.
    assert flows[("institutional_net_flow_pct", "CLS", "2026-06-30")] == pytest.approx(1.0)
