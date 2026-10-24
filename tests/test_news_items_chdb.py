"""News item store, run in ClickHouse (chdb)."""
from __future__ import annotations

import json
import re
import types
from datetime import date, datetime

import pytest

chdb = pytest.importorskip("chdb")

from src.load import migrate  # noqa: E402
from src.news import items  # noqa: E402

_DT = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d")


class _Client:
    """clickhouse-connect's query/insert over a chdb session, typed via JSON."""

    def __init__(self, sess):
        self.sess = sess

    def query(self, sql, parameters=None):
        for k, v in (parameters or {}).items():
            sql = re.sub(r"\{" + k + r":[^}]+\}", lambda _m, v=v: _lit(v), sql)
        out = str(self.sess.query(sql, "JSONEachRow")).strip()

        def conv(v):
            return datetime.fromisoformat(v) if isinstance(v, str) and _DT.fullmatch(v) else v
        return types.SimpleNamespace(result_rows=[
            tuple(conv(v) for v in json.loads(line).values()) for line in out.splitlines()] if out else [])

    def insert(self, table, data, column_names, settings=None):
        vals = ", ".join("(" + ", ".join(_lit(v) for v in row) + ")" for row in data)
        self.sess.query(f"INSERT INTO {table} ({', '.join(column_names)}) VALUES {vals}")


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


@pytest.fixture
def ch():
    from chdb import session
    s = session.Session()
    s.query("DROP DATABASE IF EXISTS news_t")
    s.query("CREATE DATABASE news_t ENGINE = Atomic")
    s.query("USE news_t")
    for f in ("045_news.sql", "049_news_on_request.sql"):
        for stmt in migrate.statements(f"{migrate.DDL_DIR}/{f}"):
            s.query(stmt)
    return _Client(s)


def _item(**kw) -> items.Item:
    base = dict(id="0" * 16, kind="filing", symbols=["AAPL"], occurred_at=datetime(2026, 10, 20, 12, 0),
                title="t", summary="s", source="sec", links=[], importance=3, author="sec", meta={})
    base.update(kw)
    return items.Item(**base)


def test_rewriting_the_same_item_does_not_duplicate(ch):
    it = _item(id=items.item_id("sec", "a1"), symbols=["GOOG", "GOOGL"])
    items.write_items(ch, [it]); items.write_items(ch, [it])
    assert [i.id for i in items.read_items(ch, symbol="GOOGL")] == [it.id]


def test_round_trip_preserves_fields(ch):
    it = _item(id=items.item_id("gdelt", "z"), kind="coverage", source="gdelt", author="template",
               title="It's \"quoted\"", links=[items.Link("https://x.org/a", "x.org", datetime(2026, 10, 19, 8, 30))],
               meta={"figures": {"v": -6.2}, "status": "ok"}, importance=7)
    assert items.write_items(ch, [it]) == 1
    [got] = items.read_items(ch)
    assert got == it


def test_read_items_filters_kind_and_window_newest_first(ch):
    a = _item(id="a" * 16, kind="filing", occurred_at=datetime(2026, 10, 10))
    b = _item(id="b" * 16, kind="macro", occurred_at=datetime(2026, 10, 12))
    c = _item(id="c" * 16, kind="filing", occurred_at=datetime(2026, 10, 14))
    d = _item(id="d" * 16, kind="filing", occurred_at=datetime(2026, 10, 20))   # outside the window
    items.write_items(ch, [a, b, c, d])
    since, until = datetime(2026, 10, 9), datetime(2026, 10, 20)
    assert [i.id for i in items.read_items(ch, since=since, until=until)] == [c.id, b.id, a.id]
    assert [i.id for i in items.read_items(ch, kinds=("filing",), since=since, until=until)] == [c.id, a.id]
    assert [i.id for i in items.read_items(ch, limit=2)] == [d.id, c.id]
    assert items.read_items(ch, symbol="MSFT") == []


def test_log_rejection_stores_a_row(ch):
    items.log_rejection(ch, "why", "AAPL:2026-10-20", ["no cite", "bad number"], "raw text")
    rows = ch.query("SELECT task, subject, reasons, raw FROM news_rejections").result_rows
    assert rows == [("why", "AAPL:2026-10-20", ["no cite", "bad number"], "raw text")]


def test_write_nothing_is_a_noop(ch):
    assert items.write_items(ch, []) == 0


def test_rejections_expire_after_90_days(ch):
    path = f"{migrate.DDL_DIR}/046_news_rejections_ttl.sql"
    stmts = migrate.statements(path)
    assert stmts and all(s.startswith("ALTER TABLE news_rejections") for s in stmts)
    for stmt in stmts:
        ch.sess.query(stmt)
    for stmt in stmts:          # re-applying is harmless
        ch.sess.query(stmt)
    ddl = str(ch.sess.query("SHOW CREATE TABLE news_rejections", "TabSeparatedRaw"))
    assert "TTL at + toIntervalDay(90)" in ddl
