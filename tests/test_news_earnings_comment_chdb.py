"""Earnings comment against ClickHouse (chdb): quarter lookup, guidance, funds, reruns."""
from __future__ import annotations

import json
import re
import types
from datetime import date, datetime

import pytest

chdb = pytest.importorskip("chdb")

from src.load import migrate  # noqa: E402
from src.news import earnings_comment as ec  # noqa: E402

TODAY = date(2026, 10, 22)
_DT = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d")


def _lit(v):
    if v is None:
        return "NULL"
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_lit(x) for x in v) + "]"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, datetime):
        return f"'{v.strftime('%Y-%m-%d %H:%M:%S')}'"
    if isinstance(v, date):
        return f"'{v.isoformat()}'"
    return "'" + str(v).replace("\\", "\\\\").replace("'", "\\'") + "'"


class _Client:
    def __init__(self, sess):
        self.sess = sess

    def query(self, sql, parameters=None):
        for k, v in (parameters or {}).items():
            sql = re.sub(r"\{" + k + r":[^}]+\}", lambda _m, v=v: _lit(v), sql)
        out = str(self.sess.query(sql, "JSONEachRow")).strip()

        def conv(v):
            if isinstance(v, str) and _DT.fullmatch(v):
                return datetime.fromisoformat(v)
            if isinstance(v, str) and re.fullmatch(r"\d{4}-\d\d-\d\d", v):
                return date.fromisoformat(v)
            return v
        return types.SimpleNamespace(result_rows=[
            tuple(conv(v) for v in json.loads(line).values()) for line in out.splitlines()] if out else [])

    def insert(self, table, data, column_names, settings=None):
        vals = ", ".join("(" + ", ".join(_lit(v) for v in row) + ")" for row in data)
        self.sess.query(f"INSERT INTO {table} ({', '.join(column_names)}) VALUES {vals}")


@pytest.fixture
def ch():
    from chdb import session
    s = session.Session()
    s.query("DROP DATABASE IF EXISTS news_e")
    s.query("CREATE DATABASE news_e ENGINE = Atomic")
    s.query("USE news_e")
    for f in ("002_gold.sql", "008_etf_holdings.sql", "024_company_guidance.sql", "045_news.sql"):
        for stmt in migrate.statements(f"{migrate.DDL_DIR}/{f}"):
            s.query(stmt)
    return _Client(s)


def _fin(ch, sym, period_end, filed, fy, fp, vals):
    ch.insert("financials_std", [[sym, 1, "income", period_end, "quarterly", fy, fp, k, v, filed, "t"]
                                 for k, v in vals.items()],
              ["symbol", "cik", "statement", "period_end", "period_type", "fy", "fp", "field", "value",
               "filed", "map_version"])


def _both(ch, sym="NVDA"):
    _fin(ch, sym, date(2025, 7, 27), date(2025, 8, 27), 2026, "Q2",
         {"revenue": 30.0e9, "operating_income": 18.6e9, "net_income": 16.6e9, "eps_diluted": 0.67})
    _fin(ch, sym, date(2026, 7, 27), date(2026, 8, 26), 2027, "Q2",
         {"revenue": 46.7e9, "operating_income": 28.4e9, "net_income": 26.4e9, "eps_diluted": 1.08})


def _ok(prompt):
    return json.dumps({"sentences": [{"text": "Revenue was up 55.7% from a year earlier.", "cites": ["rev_yoy"]},
                                     {"text": "Diluted EPS rose 61.2%.", "cites": ["eps_yoy"]}]})


def test_latest_quarter_reads_year_ago_and_guidance(ch):
    _both(ch)
    ch.insert("company_guidance", [["NVDA", 1, "a1", date(2026, 5, 28), "revenue", "", "quarter", 2027, 2,
                                    date(2026, 7, 31), "usd", 45.5e9, 47.5e9, None, None, "e", "u"],
                                   ["NVDA", 1, "a2", date(2026, 5, 28), "revenue", "non-gaap", "quarter", 2027, 2,
                                    date(2026, 7, 31), "usd", 1.0, 2.0, None, None, "e", "u"]],
              ["symbol", "cik", "accession", "filed", "metric", "basis", "scope", "fiscal_year",
               "fiscal_quarter", "period_end", "unit", "low", "high", "prior_low", "prior_high", "evidence", "url"])
    q = ec.latest_quarter(ch, "NVDA")
    assert (q.period_end, q.filed, q.fy, q.fq) == (date(2026, 7, 27), date(2026, 8, 26), 2027, 2)
    assert q.year_ago["revenue"] == 30.0e9 and q.values["eps_diluted"] == 1.08
    assert q.guidance == {"revenue": (45.5e9, 47.5e9)}
    assert ec.latest_quarter(ch, "NOPE") is None


def test_run_writes_one_dated_comment(ch):
    _both(ch)
    assert ec.run(ch, TODAY, complete=_ok) == 1
    [(sym, pe, filed, text, figs)] = ch.query(
        "SELECT symbol, period_end, filed, text, figures FROM news_earnings_comment FINAL").result_rows
    assert (sym, pe, filed) == ("NVDA", date(2026, 7, 27), date(2026, 8, 26))
    assert text.startswith("Quarter ended Jul 27, 2026 (filed Aug 26, 2026): Revenue was up 55.7%")
    assert json.loads(figs)["rev_yoy"]["revenue_yoy_pct"] == 55.7


def test_funds_skipped(ch):
    _both(ch, "SPY")
    ch.insert("fund_tickers", [["SPY", "S1", "C1", 2]], ["ticker", "series_id", "class_id", "cik"])
    assert ec.run(ch, TODAY, complete=_ok) == 0
    assert ec.run(ch, TODAY, symbols=["SPY"], complete=_ok) == 0


def test_rerun_writes_nothing_new(ch):
    _both(ch)
    assert ec.run(ch, TODAY, complete=_ok) == 1
    calls = []
    assert ec.run(ch, TODAY, complete=lambda p: calls.append(p) or _ok(p)) == 0
    assert calls == []
    assert ch.query("SELECT count() FROM news_earnings_comment FINAL").result_rows == [(1,)]


def test_new_quarter_gets_its_own_comment(ch):
    _both(ch)
    ec.run(ch, TODAY, complete=_ok)
    _fin(ch, "NVDA", date(2026, 10, 25), date(2026, 10, 21), 2027, "Q3",
         {"revenue": 50.0e9, "operating_income": 30.0e9, "net_income": 28.0e9, "eps_diluted": 1.1})
    level = lambda p: json.dumps({"sentences": [{"text": "Revenue was $50.0 billion.", "cites": ["rev_level"]}]})
    assert ec.run(ch, TODAY, complete=level) == 1   # no year-ago quarter stored: levels only


def test_nothing_written_when_model_gives_nothing(ch):
    _both(ch)
    assert ec.run(ch, TODAY, complete=lambda p: '{"sentences": []}') == 0
    assert ec.run(ch, TODAY, complete=None) == 0
    assert ch.query("SELECT count() FROM news_earnings_comment FINAL").result_rows == [(0,)]


def test_universe_is_the_last_400_days_only(ch):
    _fin(ch, "OLD", date(2024, 1, 31), date(2024, 3, 1), 2024, "Q1", {"revenue": 1e9})
    _both(ch)
    assert ec._universe(ch, TODAY) == ["NVDA"]
