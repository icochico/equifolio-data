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
    for f in ("002_gold.sql", "008_etf_holdings.sql", "024_company_guidance.sql", "045_news.sql",
              "049_news_on_request.sql"):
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


# --- fix round 1 ---------------------------------------------------------------

_GCOLS = ["symbol", "cik", "accession", "filed", "metric", "basis", "scope", "fiscal_year",
          "fiscal_quarter", "period_end", "unit", "low", "high", "prior_low", "prior_high", "evidence", "url"]


def _guide(ch, sym, fy, fq, period_end, lo=45.5e9, hi=47.5e9, filed=date(2026, 5, 28), acc="a1"):
    ch.insert("company_guidance", [[sym, 1, acc, filed, "revenue", "", "quarter", fy, fq, period_end,
                                    "usd", lo, hi, None, None, "e", "u"]], _GCOLS)


def test_guidance_matches_on_period_end_when_fiscal_labels_differ(ch):
    _both(ch)   # financials_std says fy 2027 Q2, quarter ends 07-27
    _guide(ch, "NVDA", 2026, 2, date(2026, 7, 31))        # guidance ingest labels it fiscal 2026
    assert ec.latest_quarter(ch, "NVDA").guidance == {"revenue": (45.5e9, 47.5e9)}


def test_guidance_falls_back_to_fiscal_labels(ch):
    _both(ch)
    _guide(ch, "NVDA", 2027, 2, date(2026, 9, 30))        # period_end far off, labels agree
    assert ec.latest_quarter(ch, "NVDA").guidance == {"revenue": (45.5e9, 47.5e9)}


def test_latest_filed_wins_for_a_restated_period(ch):
    _both(ch)
    _fin(ch, "NVDA", date(2026, 7, 27), date(2026, 9, 15), 2027, "Q2", {"revenue": 47.0e9})
    _fin(ch, "NVDA", date(2026, 7, 27), date(2026, 9, 1), 2027, "Q2", {"revenue": 46.0e9})
    q = ec.latest_quarter(ch, "NVDA")
    assert q.values["revenue"] == 47.0e9 and q.filed == date(2026, 9, 15)


def test_ten_k_only_fourth_quarter_is_selected(ch):
    _fin(ch, "ZZ", date(2025, 12, 31), date(2026, 2, 20), 2025, "FY", {"revenue": 10e9})
    _guide(ch, "ZZ", 2025, 4, date(2025, 12, 31), 9e9, 11e9, filed=date(2025, 11, 1))
    q = ec.latest_quarter(ch, "ZZ")
    assert (q.period_end, q.fy, q.fq) == (date(2025, 12, 31), 2025, 4)
    assert q.guidance == {"revenue": (9e9, 11e9)}


def test_quarter_after_today_is_ignored(ch):
    _both(ch)
    _fin(ch, "NVDA", date(2026, 10, 25), date(2026, 10, 21), 2027, "Q3", {"revenue": 50e9})
    assert ec.latest_quarter(ch, "NVDA", TODAY).period_end == date(2026, 7, 27)


def test_guidance_figures_use_the_units_of_the_text(ch):
    _both(ch)
    _guide(ch, "NVDA", 2027, 2, date(2026, 7, 31), 400e6, 450e6)
    q = ec.latest_quarter(ch, "NVDA")
    g = {f.id: f for f in ec.facts(q)}["rev_guidance"]
    assert g.figures == {"guidance_low": 400.0, "guidance_high": 450.0} and "$400.0 million" in g.text


def test_task_for_returns_quarter_and_facts(ch):
    _both(ch)
    q, fs = ec.task_for(ch, "NVDA", TODAY)
    assert (q.symbol, q.period_end) == ("NVDA", date(2026, 7, 27))
    assert {"rev_yoy", "op_margin"} <= {f.id for f in fs}
    assert ec.task_for(ch, "nvda", TODAY)[0].period_end == date(2026, 7, 27)     # either case


def test_task_for_none_without_figures(ch):
    _both(ch)
    assert ec.task_for(ch, "NOPE", TODAY) is None                                 # no quarter
