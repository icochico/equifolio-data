"""GET /v1/news/*: company, fund, market and macro pages, withholding and credits (chdb)."""
from __future__ import annotations

import json
import re
import types
from datetime import date, datetime, timedelta

import pytest

pytest.importorskip("fastapi")
chdb = pytest.importorskip("chdb")

from fastapi.testclient import TestClient  # noqa: E402

from src.api import auth, deps, keys  # noqa: E402
from src.api.main import app  # noqa: E402
from src.api.routes import news as routes  # noqa: E402
from src.load import migrate  # noqa: E402
from src.news import items  # noqa: E402
from src.news.items import Item, Link  # noqa: E402

NOW = datetime(2026, 10, 22, 15, 0)     # Thursday 11:00 ET
SESSION = date(2026, 10, 21)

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
def ch(monkeypatch):
    from chdb import session
    s = session.Session()
    s.query("DROP DATABASE IF EXISTS news_r")
    s.query("CREATE DATABASE news_r ENGINE = Atomic")
    s.query("USE news_r")
    for f in ("001_core.sql", "008_etf_holdings.sql", "022_business_peers.sql", "023_business_peers_misfit.sql",
              "034_market_snapshot.sql", "035_market_snapshot_split_factor.sql",
              "036_market_snapshot_book_lens.sql", "045_news.sql", "049_news_on_request.sql"):
        for stmt in migrate.statements(f"{migrate.DDL_DIR}/{f}"):
            s.query(stmt)
    c = _Client(s)
    monkeypatch.setattr(routes, "_now", lambda: NOW)
    from src.api import cache
    monkeypatch.setattr(cache, "get", lambda k: None)
    c.insert("fund_tickers", [["QQQ"]], ["ticker"])
    _seed(c)
    yield c
    s.query("USE default")
    s.query("DROP DATABASE IF EXISTS news_r")
    s.close()


def _item(id_, kind, syms, at, source, meta=None, links=()):
    return Item(id=id_, kind=kind, symbols=syms, occurred_at=at, title="t", summary="s", source=source,
                links=list(links), importance=3, author="sec" if source == "sec" else "template",
                meta=meta or {})


def _why(ch, sym, ret, sentences, spx=0.002, large=1, explained=1, session=SESSION):
    ch.insert("news_why", [[sym, session, ret, 0.02, spx, None, 0, large, explained,
                            json.dumps(sentences), [], "yahoo"]],
              ["symbol", "session", "ret", "sigma60", "spx_ret", "peer_ret", "peers_n", "large",
               "explained", "sentences", "cited_items", "price_source"])


def _seed(ch):
    items.write_items(ch, [
        _item("f1", "earnings", ["NVDA"], datetime(2026, 10, 21, 20, 5), "sec"),
        _item("c1", "coverage", ["NVDA"], datetime(2026, 10, 21, 18, 0), "gdelt",
              links=[Link("https://example.com/a", "example.com")]),
        _item("m1", "macro", [], datetime(2026, 10, 21, 12, 30), "bea",
              meta={"status": "released", "figures": {"gdp": 2.1}, "release": "x"}),
        _item("m2", "macro", [], datetime(2026, 10, 22, 12, 30), "bls", meta={"status": "scheduled"}),
        _item("g1", "geo", [], datetime(2026, 10, 22, 6, 0), "gdelt", meta={"score": 5, "articles": 9}),
        _item("g2", "geo", [], datetime(2026, 10, 22, 7, 0), "gdelt", meta={"score": 3, "articles": 2}),
        _item("g3", "geo", [], datetime(2026, 10, 22, 8, 0), "gdelt", meta={"score": 3, "articles": 7}),
        _item("g4", "geo", [], datetime(2026, 10, 22, 9, 0), "gdelt", meta={"score": 1, "articles": 1}),
        _item("g5", "geo", [], datetime(2026, 10, 20, 9, 0), "gdelt", meta={"score": 99, "articles": 99}),
    ])
    _why(ch, "NVDA", 0.05, [{"text": "NVDA rose 5.0% after results.", "cites": ["f1"]}])
    _why(ch, "AAPL", -0.03, [{"text": "AAPL fell 3.0%.", "cites": []}])
    _why(ch, "MSFT", 0.01, [])
    _why(ch, "QQQ", 0.004, [{"text": "QQQ rose 0.4% versus the S&P 500.", "cites": []}], large=0, explained=0)
    ch.insert("news_earnings_comment", [["NVDA", date(2026, 9, 30), date(2026, 10, 21), "Revenue grew.", "{}"],
                                        ["NVDA", date(2026, 6, 30), date(2026, 7, 20), "Old.", "{}"]],
              ["symbol", "period_end", "filed", "text", "figures"])


def _key(plan):
    key, h = auth.mint_key()
    keys.store(h, plan, f"{plan}@example.com")
    return {"X-API-Key": key}


def _get(ch, path, plan):
    app.dependency_overrides[deps.get_client] = lambda: ch
    try:
        return TestClient(app).get(path, headers=_key(plan))
    finally:
        app.dependency_overrides.pop(deps.get_client, None)


def test_company_news_internal_plan_gets_why(ch):
    r = _get(ch, "/v1/news/nvda", "internal")
    assert r.status_code == 200
    b = r.json()
    assert b["kind"] == "company" and b["symbol"] == "NVDA" and b["withheld"] == []
    assert b["why"]["session"] == "2026-10-21" and b["why"]["ret"] == 0.05
    assert b["why"]["sentences"][0]["cites"] == ["f1"]
    assert b["earnings_comment"]["text"] == "Revenue grew." and b["earnings_comment"]["period_end"] == "2026-09-30"
    assert [i["id"] for i in b["items"]] == ["f1", "c1"]      # spx_ret 0.2%: no macro merged


def test_company_news_pro_plan_withholds_price_parts(ch):
    from src.news.items import CREDITS
    r = _get(ch, "/v1/news/NVDA", "pro").json()
    assert r["why"] is None and "why_it_moved" in r["withheld"]
    assert r["earnings_comment"] and r["items"]
    assert CREDITS["sec"] in r["credits"]


def test_big_index_day_merges_that_days_macro(ch):
    _why(ch, "NVDA", 0.05, [{"text": "x", "cites": []}], spx=-0.015)
    ids = [i["id"] for i in _get(ch, "/v1/news/NVDA", "internal").json()["items"]]
    assert ids == ["f1", "c1", "m1"]


def test_market_route_not_shadowed_by_symbol_route(ch):
    b = _get(ch, "/v1/news/market", "internal").json()
    assert b["session"] == "2026-10-21"
    assert [m["symbol"] for m in b["gainers"]] == ["NVDA", "MSFT"]
    assert [m["symbol"] for m in b["losers"]] == ["AAPL"]
    assert b["gainers"][0]["why"]["sentences"][0]["text"].startswith("NVDA rose")
    assert "QQQ" not in json.dumps(b["gainers"] + b["losers"])
    assert [i["id"] for i in b["macro"]] == ["m2"]
    assert [i["id"] for i in b["geo"]] == ["g1", "g3", "g2"]


def test_market_withholds_movers_on_resellable_plan(ch):
    b = _get(ch, "/v1/news/market", "pro").json()
    assert b["gainers"] is None and b["losers"] is None and b["withheld"] == ["movers"]
    assert b["session"] == "2026-10-21" and b["geo"]


def test_fund_page_shape(ch):
    b = _get(ch, "/v1/news/QQQ", "internal").json()
    assert b["kind"] == "fund" and b["fund_line"] == "QQQ rose 0.4% versus the S&P 500."
    assert b["why"] is None and b["earnings_comment"] is None
    assert not [i for i in b["items"] if i["kind"] == "coverage"]
    assert {"m1", "g1"} <= {i["id"] for i in b["items"]}
    p = _get(ch, "/v1/news/QQQ", "pro").json()
    assert p["fund_line"] is None and p["withheld"] == ["fund_line"]


def test_gdelt_item_carries_gdelt_credit(ch):
    from src.news.items import CREDITS
    assert CREDITS["gdelt"] in _get(ch, "/v1/news/NVDA", "pro").json()["credits"]


def test_bea_item_carries_bea_notice(ch):
    from src.news.items import CREDITS
    r = _get(ch, "/v1/news/macro?from=2026-10-21&to=2026-10-21", "pro").json()
    assert [i["id"] for i in r["items"]] == ["m1"] and CREDITS["bea"] in r["credits"]
    assert r["items"][0]["figures"] == {"gdp": 2.1} and r["items"][0]["status"] == "released"


def test_no_jev_field_served(ch):
    body = _get(ch, "/v1/news/NVDA", "internal").text
    for f in ("price_relevance", "event_confidence", "event_probabilities", "has_guidance", "meta"):
        assert f not in body


def test_macro_range_capped(ch):
    assert _get(ch, "/v1/news/macro?from=2025-01-01&to=2026-02-06", "internal").status_code == 422
    assert _get(ch, "/v1/news/macro?from=2026-10-22&to=2026-10-01", "internal").status_code == 422


def test_symbol_without_news_is_empty_not_404(ch):
    r = _get(ch, "/v1/news/ZZZZ", "internal")
    assert r.status_code == 200
    b = r.json()
    assert b["items"] == [] and b["why"] is None and b["earnings_comment"] is None


def test_stale_why_is_not_served(ch):
    _why(ch, "OLD", 0.04, [{"text": "old", "cites": []}], session=date(2026, 10, 16))
    assert _get(ch, "/v1/news/OLD", "internal").json()["why"] is None


PRICE_ATTR = "Derived from delayed vendor EOD data"


def test_market_credits_include_sources_cited_by_served_why(ch):
    from src.news.items import CREDITS
    b = _get(ch, "/v1/news/market", "internal").json()
    assert CREDITS["sec"] in b["credits"] and PRICE_ATTR in b["credits"]
    p = _get(ch, "/v1/news/market", "pro").json()
    assert CREDITS["sec"] not in p["credits"] and PRICE_ATTR not in p["credits"]


def test_company_credits_include_cited_source_not_merged(ch):
    from src.news.items import CREDITS
    _why(ch, "TSLA", 0.02, [{"text": "TSLA rose after GDP.", "cites": ["m1"]}])
    b = _get(ch, "/v1/news/TSLA", "internal").json()
    assert b["items"] == [] and CREDITS["bea"] in b["credits"] and PRICE_ATTR in b["credits"]


def test_no_macro_merge_on_resellable_plan(ch):
    _why(ch, "NVDA", 0.05, [{"text": "x", "cites": []}], spx=-0.015)
    ids = [i["id"] for i in _get(ch, "/v1/news/NVDA", "pro").json()["items"]]
    assert ids == ["f1", "c1"]


def test_limit_applies_after_merge(ch):
    _why(ch, "NVDA", 0.05, [{"text": "x", "cites": []}], spx=-0.015)
    ids = [i["id"] for i in _get(ch, "/v1/news/NVDA?limit=2", "internal").json()["items"]]
    assert ids == ["f1", "c1"]


def test_labels_say_equifolio_wrote_them(ch):
    b = _get(ch, "/v1/news/NVDA", "internal").json()
    assert b["why"]["author"] == "equifolio" and b["earnings_comment"]["author"] == "equifolio"


def test_real_cache_does_not_leak_why_to_resellable_plan(ch, monkeypatch):
    from src.api import cache
    store = {}
    monkeypatch.setattr(cache, "get", lambda k: store.get(k))
    monkeypatch.setattr(cache, "set", lambda k, v, ttl=300: store.__setitem__(k, json.loads(json.dumps(v, default=str))))
    assert _get(ch, "/v1/news/NVDA", "internal").json()["why"] is not None
    assert store
    assert _get(ch, "/v1/news/NVDA", "pro").json()["why"] is None


def test_a_why_without_sentences_is_null_but_still_ranks(ch):
    b = _get(ch, "/v1/news/market", "internal").json()
    msft = next(m for m in b["gainers"] if m["symbol"] == "MSFT")         # stored with no sentences
    assert msft["ret"] == 0.01 and msft["why"] is None
    assert _get(ch, "/v1/news/MSFT", "internal").json()["why"] is None
    _why(ch, "QQQ", 0.004, [], large=0, explained=0)
    assert _get(ch, "/v1/news/QQQ", "internal").json()["fund_line"] is None


def test_timestamps_are_utc_with_a_z(ch):
    items.write_items(ch, [_item("l1", "geo", [], datetime(2026, 10, 22, 10, 0), "gdelt",
                                 meta={"score": 50, "articles": 50},
                                 links=[Link("https://example.com/b", "example.com", datetime(2026, 10, 22, 9, 59, 30))])])
    b = _get(ch, "/v1/news/NVDA", "internal").json()
    assert b["items"][0]["occurred_at"] == "2026-10-21T20:05:00Z"
    geo = _get(ch, "/v1/news/market", "internal").json()["geo"]
    assert geo[0]["occurred_at"] == "2026-10-22T10:00:00Z"
    assert geo[0]["links"][0]["at"] == "2026-10-22T09:59:30Z"


STALE = " These figures are more than 120 days old."


def test_stale_notice_is_added_when_served(ch):
    ch.insert("news_earnings_comment", [["OLDCO", date(2026, 6, 23), date(2026, 7, 20), "Revenue fell.", "{}"],
                                        ["TAILCO", date(2026, 5, 31), date(2026, 7, 1), "Revenue rose." + STALE, "{}"],
                                        ["EDGE", date(2026, 6, 24), date(2026, 7, 20), "Flat.", "{}"]],
              ["symbol", "period_end", "filed", "text", "figures"])
    # NOW is 2026-10-22 in New York: 121, 144 and 120 days after the period ends
    assert _get(ch, "/v1/news/OLDCO", "internal").json()["earnings_comment"]["text"] == "Revenue fell." + STALE
    assert _get(ch, "/v1/news/TAILCO", "internal").json()["earnings_comment"]["text"] == "Revenue rose." + STALE
    assert _get(ch, "/v1/news/EDGE", "internal").json()["earnings_comment"]["text"] == "Flat."
    assert _get(ch, "/v1/news/NVDA", "internal").json()["earnings_comment"]["text"] == "Revenue grew."
