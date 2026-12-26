"""Market Fear & Greed signals from eod_bars and options_sentiment, run in ClickHouse (chdb)."""
from __future__ import annotations

import json
import types
from datetime import date, datetime, timedelta

import pytest

chdb = pytest.importorskip("chdb")

from src.load import migrate  # noqa: E402
from src.transform import market_fear_greed as M  # noqa: E402

AS_OF = date(2026, 10, 16)   # a Friday
SESSIONS = []
_d = AS_OF
while len(SESSIONS) < 300:
    if _d.weekday() < 5:
        SESSIONS.append(_d)
    _d -= timedelta(days=1)
SESSIONS.reverse()

_DDL_FILES = ("001_core.sql", "006_company_profiles.sql", "008_etf_holdings.sql", "012_options_sentiment.sql",
              "044_market_fear_greed.sql")


class _Client:
    """clickhouse-connect's query/insert over a chdb session, typed via JSON."""

    def __init__(self, sess):
        self.sess = sess

    def query(self, sql, parameters=None):
        out = str(self.sess.query(sql, "JSONEachRow")).strip()
        return types.SimpleNamespace(
            result_rows=[tuple(json.loads(line).values()) for line in out.splitlines()] if out else [])

    def insert(self, table, data, column_names, settings=None):
        def fmt(v):
            if v is None or (isinstance(v, float) and v != v):
                return "NULL"
            if isinstance(v, (int, float)):
                return repr(v)
            if isinstance(v, (date, datetime)):
                return f"'{v.isoformat()}'"
            return "'" + str(v).replace("'", "''") + "'"
        vals = ", ".join("(" + ", ".join(fmt(v) for v in row) + ")" for row in data)
        self.sess.query(f"INSERT INTO {table} ({', '.join(column_names)}) VALUES {vals}")


def _make(name: str, *, stocks: int = 450, thin_last_day: int = 0, no_ief_today: bool = False,
          no_gspc_today: bool = False):
    from chdb import session
    s = session.Session()
    s.query(f"DROP DATABASE IF EXISTS {name}")
    s.query(f"CREATE DATABASE {name} ENGINE = Atomic")
    s.query(f"USE {name}")
    for f in _DDL_FILES:
        for stmt in migrate.statements(f"{migrate.DDL_DIR}/{f}"):
            s.query(stmt)
    s.query("CREATE TABLE sess (i UInt32, dt Date) ENGINE = Memory")
    s.query("INSERT INTO sess VALUES " + ",".join(f"({i},'{d}')" for i, d in enumerate(SESSIONS)))
    # A uniform rally: every stock, the S&P and SPY rise every session; the VIX falls.
    s.query(f"INSERT INTO eod_bars (symbol, dt, open, high, low, close, volume, adj_close, source) "
            f"SELECT concat('S', leftPad(toString(number), 3, '0')), dt, c, c, c, c, 1000000, c, 'yahoo' "
            f"FROM (SELECT number FROM numbers({stocks})) AS n CROSS JOIN "
            f"(SELECT dt, 10 * (1 + 0.001 * i) AS c FROM sess) AS t")
    for sym, expr in (("^GSPC", "100 * (1 + 0.001 * i)"), ("^VIX", "30 - 0.02 * i"),
                      ("SPY", "100 * (1 + 0.002 * i)"), ("IEF", "100.0")):
        s.query(f"INSERT INTO eod_bars (symbol, dt, open, high, low, close, volume, adj_close, source) "
                f"SELECT '{sym}', dt, {expr}, {expr}, {expr}, {expr}, 0, {expr}, 'yahoo' FROM sess")
    # An ETF trading more than any stock: excluded from the universe.
    s.query("INSERT INTO eod_bars (symbol, dt, open, high, low, close, volume, adj_close, source) "
            "SELECT 'VOO', dt, 400, 400, 400, 400, 1000000000, 400, 'yahoo' FROM sess")
    s.query("INSERT INTO fund_tickers (ticker, series_id, class_id, cik) VALUES ('VOO','S1','C1',1),"
            # Once an ETF's ticker, now a company's, as SpaceX's SPCX: a stock.
            "('S007','S2','C2',2)")
    s.query("INSERT INTO company_profiles (symbol, cik, name, sic) VALUES "
            "('S007', 7, 'Once A Fund Inc', '3760')")
    if thin_last_day:
        s.query(f"ALTER TABLE eod_bars DELETE WHERE dt = '{AS_OF}' AND startsWith(symbol, 'S') "
                f"AND toUInt32OrNull(substring(symbol, 2)) < {thin_last_day}")
    if no_gspc_today:
        s.query(f"ALTER TABLE eod_bars DELETE WHERE dt = '{AS_OF}' AND symbol = '^GSPC'")
    if no_ief_today:
        s.query(f"ALTER TABLE eod_bars DELETE WHERE dt = '{AS_OF}' AND symbol = 'IEF'")
    s.query("INSERT INTO options_sentiment (symbol, dt, spot, put_volume, call_volume, "
            "put_open_interest, call_open_interest, contracts, payload_bytes, source) VALUES "
            f"('S000','{AS_OF}',10,1,1,100,100,1,1,'cboe'),('S001','{AS_OF}',10,1,1,900,300,1,1,'cboe'),"
            f"('VOO','{AS_OF}',400,1,1,1e6,1,1,1,'cboe')")
    return _Client(s)


@pytest.fixture(scope="module")
def db():
    return _make("mfg_full")


def _last(client):
    return M.load_signals(client, AS_OF - timedelta(days=10), AS_OF)[-1]


def test_signals_for_a_uniform_rally(db):
    row = _last(db)
    assert str(row["dt"]) == AS_OF.isoformat()
    assert row["breadth_200d"] == 1.0 and row["strength_52w"] == 1.0
    assert row["momentum_125d"] > 0 and row["vix_vs_50d"] < 0 and row["safe_haven_20d"] > 0
    assert row["universe_n"] == 450      # VOO excluded, S007 counted


def test_put_call_is_a_ratio_of_sums_over_the_universe(db):
    # S000 100/100, S001 900/300 -> 1000/400 = 2.5 (a mean of ratios would give 2.0);
    # VOO's chain is not in the universe.
    assert _last(db)["put_call_oi"] == pytest.approx(2.5)


def test_a_thin_universe_day_nulls_strength_and_breadth():
    row = _last(_make("mfg_thin", thin_last_day=100))     # 350 stocks traded on the last day
    assert row["universe_n"] == 350
    assert row["breadth_200d"] is None and row["strength_52w"] is None
    assert row["momentum_125d"] is not None


def test_ief_missing_today_nulls_safe_havens_only():
    row = _last(_make("mfg_noief", no_ief_today=True))
    assert row["safe_haven_20d"] is None and row["vix_vs_50d"] is not None


def test_a_session_with_too_little_index_history_has_no_momentum(db):
    early = M.load_signals(db, SESSIONS[100], SESSIONS[100])[0]   # 101 sessions < 125
    assert early["momentum_125d"] is None and early["vix_vs_50d"] is not None


def test_build_writes_once_per_session_and_rebuilding_replaces(db):
    assert M.build(db, AS_OF, start=AS_OF - timedelta(days=6)) == 5
    M.build(db, AS_OF, start=AS_OF - timedelta(days=6))
    assert db.query("SELECT count() AS n FROM market_fear_greed FINAL").result_rows[0][0] == 5
    rows = M.read_rows(db, days=30, today=AS_OF)
    assert len(rows) == 5 and rows[-1]["breadth_200d"] == 1.0


def test_read_bars_returns_adjusted_closes_oldest_first(db):
    bars = M.read_bars(db, today=AS_OF + timedelta(days=1))
    assert len(bars["^GSPC"]) == 125 and bars["^GSPC"][-1] > bars["^GSPC"][0]
    assert bars["IEF"][-1] == 100.0


def test_a_missing_sp500_print_drops_momentum_not_the_session():
    """Yahoo publishing ^GSPC late must not cost the day its other five signals."""
    row = _last(_make("mfg_nogspc", no_gspc_today=True))
    assert str(row["dt"]) == AS_OF.isoformat()
    assert row["momentum_125d"] is None and row["breadth_200d"] == 1.0


def test_a_span_longer_than_one_chunk_reads_the_same_rows(db, monkeypatch):
    whole = M.load_signals(db, SESSIONS[0], AS_OF)
    monkeypatch.setattr(M, "_CHUNK_DAYS", 37)
    assert M.load_signals(db, SESSIONS[0], AS_OF) == whole


def test_the_nightly_run_scores_against_stored_history_and_agrees_with_a_rebuild(monkeypatch):
    client = _make("mfg_nightly")
    M.build(client, AS_OF, start=SESSIONS[0])                         # the backfill
    full = {r["dt"]: r["score"] for r in M.read_rows(client, 30, AS_OF)}
    spans = []
    real = M.load_signals
    monkeypatch.setattr(M, "load_signals", lambda ch, a, b: spans.append((a, b)) or real(ch, a, b))
    M.build(client, AS_OF)                                            # the nightly
    assert spans and min(a for a, _ in spans) >= AS_OF - timedelta(days=14)
    assert {r["dt"]: r["score"] for r in M.read_rows(client, 30, AS_OF)} == full


def test_latest_session_reports_the_freshest_bar(db):
    assert M.latest_session(db) == AS_OF
