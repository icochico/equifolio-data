"""A symbol-scoped valuation run computes from views of its own symbols and
writes exactly the rows a universe run writes for them.

The scoped views exist for cost (each valuation insert rebuilt the snapshot
from all of financials_std); they must not change a single value. The fixture
covers each path into the snapshot: quarterly filers with a carried debt line,
a split and a cover count, a 20-F filer valued on its years, a filer whose
quarters come from 6-K releases, and an IEX close past the last mark.
"""
from __future__ import annotations

import types

import pytest

chdb = pytest.importorskip("chdb")

from src.load import compute as C  # noqa: E402


class _Client:
    def __init__(self, sess):
        self.sess = sess

    def query(self, sql, parameters=None):
        out = str(self.sess.query(sql, "TabSeparated")).strip()
        return types.SimpleNamespace(result_rows=[tuple(x.split("\t")) for x in out.splitlines()]
                                     if out else [])

    def command(self, sql):
        return self.sess.query(sql)


_DDL = [
    # The as-adjusted balances of new listings (042), read by the snapshot.
    "CREATE TABLE prospectus_financials (symbol String, source String, period_end Date, "
    "period_type String, field String, value Float64, ipo_date Date, as_of Date) "
    "ENGINE=ReplacingMergeTree(as_of) ORDER BY (symbol, field, period_type, period_end)",
    "CREATE TABLE financials_std (symbol String, period_end Date, period_type String, "
    "field String, value Float64, filed Date, first_filed Date DEFAULT filed, tag String DEFAULT '') "
    "ENGINE=MergeTree ORDER BY (symbol, period_end, field, filed)",
    "CREATE TABLE corporate_actions (symbol String, dt Date, kind String, amount Float64, "
    "ingested_at DateTime DEFAULT now()) ENGINE=ReplacingMergeTree(ingested_at) ORDER BY (symbol, dt, kind)",
    "CREATE TABLE price_marks (symbol String, dt Date, close Float64) ENGINE=MergeTree ORDER BY (symbol, dt)",
    "CREATE TABLE adr_ratios (symbol String, ratio Float64, ingested_at DateTime DEFAULT now()) "
    "ENGINE=ReplacingMergeTree(ingested_at) ORDER BY symbol",
    "CREATE TABLE market_snapshot (symbol String, as_of Date, price Nullable(Float64), "
    "price_date Nullable(Date), price_source String, split_factor Float64 DEFAULT 1, "
    "ingested_at DateTime DEFAULT now()) ENGINE=ReplacingMergeTree(ingested_at) ORDER BY (symbol, as_of)",
    "CREATE TABLE metric_values (symbol String, metric String, dt Date, period_type String, "
    "value Float64, map_version String DEFAULT '', ingested_at DateTime DEFAULT now()) "
    "ENGINE=ReplacingMergeTree(ingested_at) ORDER BY (metric, symbol, period_type, dt)",
]

_QUARTERS = [("2025-03-31", "2025-05-05"), ("2025-06-30", "2025-08-04"), ("2025-09-30", "2025-11-03"),
             ("2025-12-31", "2026-02-20"), ("2026-03-31", "2026-05-04"), ("2026-06-30", "2026-08-03")]
_MARKS = ["2025-06-30", "2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"]


def _row(sym, pe, ptype, field, v, filed, tag=""):
    return f"('{sym}','{pe}','{ptype}','{field}',{v},'{filed}','{filed}','{tag}')"


def _quarterly_filer(sym: str, k: float) -> list[str]:
    rows = []
    for i, (pe, filed) in enumerate(_QUARTERS):
        for field, v in (("revenue", 100e6), ("net_income", 12e6), ("operating_income", 15e6),
                         ("depreciation_amortization", 4e6), ("operating_cash_flow", 20e6),
                         ("capex", -5e6), ("dividends_paid", -2e6), ("shares_diluted", 50e6),
                         ("cash_and_equivalents", 30e6), ("stockholders_equity", 400e6),
                         ("total_assets", 900e6), ("total_liabilities", 500e6),
                         ("current_assets", 200e6), ("current_liabilities", 120e6),
                         ("retained_earnings", 150e6), ("debt_current", 10e6),
                         ("shares_outstanding", 51e6)):
            rows.append(_row(sym, pe, "quarterly", field, v * k * (1 + i / 20), filed))
        rows.append(_row(sym, pe, "quarterly", "debt_issued", 1e6 * k, filed))
    # Long-term debt only in the 10-K: carried into the quarters after it.
    rows.append(_row(sym, "2025-12-31", "annual", "debt_noncurrent", 300e6 * k, "2026-02-20"))
    rows.append(_row(sym, "2025-12-31", "annual", "revenue", 420e6 * k, "2026-02-20"))
    return rows


def _annual_filer(sym: str) -> list[str]:
    rows = []
    for pe, filed in (("2024-12-31", "2025-04-20"), ("2025-12-31", "2026-04-22")):
        for field, v in (("revenue", 800e6), ("net_income", 90e6), ("operating_income", 110e6),
                         ("shares_diluted", 70e6), ("cash_and_equivalents", 60e6),
                         ("stockholders_equity", 700e6), ("debt_noncurrent", 150e6)):
            rows.append(_row(sym, pe, "annual", field, v, filed))
    return rows


def _release_filer(sym: str) -> list[str]:
    """A 20-F filer whose quarters come only from 6-K releases."""
    rows = _annual_filer(sym)
    for pe, filed in _QUARTERS:
        rows.append(_row(sym, pe, "quarterly", "revenue", 250e6, filed, "6-K:Revenue"))
    return rows


@pytest.fixture(scope="module")
def ch():
    from chdb import session

    s = session.Session()
    s.query("DROP DATABASE IF EXISTS scopedval")
    s.query("CREATE DATABASE scopedval ENGINE = Atomic")
    s.query("USE scopedval")
    for ddl in _DDL:
        s.query(ddl)
    rows = (_quarterly_filer("AAA", 1) + _quarterly_filer("BBB", 3) + _quarterly_filer("ZZZ", 7)
            + _annual_filer("FPI") + _release_filer("REL") + _annual_filer("OUT"))
    s.query("INSERT INTO financials_std VALUES " + ",".join(rows))
    s.query("INSERT INTO corporate_actions (symbol, dt, kind, amount) VALUES "
            "('AAA','2026-01-15','split',2), ('ZZZ','2025-10-15','split',4)")
    syms = ("AAA", "BBB", "ZZZ", "FPI", "REL", "OUT")
    s.query("INSERT INTO price_marks VALUES " + ",".join(
        f"('{sym}','{d}',{10 + i + j})" for i, sym in enumerate(syms) for j, d in enumerate(_MARKS)))
    s.query("INSERT INTO adr_ratios (symbol, ratio) VALUES ('FPI', 5)")
    s.query("INSERT INTO market_snapshot (symbol, as_of, price, price_date, price_source) VALUES "
            "('AAA', today(), 33, today(), 'iex'), ('ZZZ', today(), 44, today(), 'iex')")
    yield _Client(s)
    s.query("DROP DATABASE IF EXISTS scopedval")


def _rows(client) -> set[tuple]:
    return set(client.query("SELECT symbol, metric, dt, period_type, round(value, 6) "
                            "FROM metric_values FINAL").result_rows)


def test_a_scoped_valuation_run_writes_exactly_the_universe_rows_for_its_symbols(ch):
    metrics = C.valuation_metrics()
    scope = ["AAA", "FPI", "REL"]

    C.materialize(ch, metrics=metrics)
    universe = _rows(ch)
    ch.command("TRUNCATE TABLE metric_values")
    C.materialize(ch, metrics=metrics, symbols=scope)
    scoped = _rows(ch)

    expected = {r for r in universe if r[0] in scope}
    assert scoped == expected
    # Not vacuous: every path produced a value in scope, and the run wrote
    # nothing outside it.
    for sym in scope:
        assert any(r[0] == sym and r[1] == "market_cap" for r in scoped), sym
    assert any(r[0] == "ZZZ" for r in universe)
    assert {r[0] for r in scoped} == set(scope)


def test_a_scoped_run_puts_the_universe_views_back(ch):
    """`audit.accuracy` reads fundamentals_snapshot as the whole universe."""
    C.materialize(ch, metrics=C.valuation_metrics(), symbols=["AAA"])
    snap = {r[0] for r in ch.query("SELECT DISTINCT symbol FROM fundamentals_snapshot").result_rows}
    priced = {r[0] for r in ch.query("SELECT DISTINCT symbol FROM prices").result_rows}
    assert {"AAA", "BBB", "ZZZ", "FPI"} <= snap
    assert {"AAA", "BBB", "ZZZ", "OUT"} <= priced


def test_the_spill_settings_change_no_value(ch, monkeypatch):
    """The joins as they ran before (in-memory hash), as they run now, and
    forced to spill at every step, all write the same rows."""
    metrics = C.valuation_metrics()
    forced = C._MEMORY_SETTINGS.replace("max_bytes_in_join = 268435456", "max_bytes_in_join = 4096")
    forced = forced.replace("1073741824", "1")
    out = []
    for settings in ("max_partitions_per_insert_block = 100000",
                     f"max_partitions_per_insert_block = 100000, {C._MEMORY_SETTINGS}",
                     f"max_partitions_per_insert_block = 100000, {forced}"):
        monkeypatch.setattr(C, "_INSERT_SETTINGS", f"\nSETTINGS {settings}")
        ch.command("TRUNCATE TABLE metric_values")
        C.materialize(ch, metrics=metrics)
        out.append(_rows(ch))
    assert out[0] and out[0] == out[1] == out[2]
