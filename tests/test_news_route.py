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
    for f in ("001_core.sql", "002_gold.sql", "006_company_profiles.sql", "008_etf_holdings.sql", "022_business_peers.sql",
              "023_business_peers_misfit.sql", "024_company_guidance.sql",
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


def _why(ch, sym, ret, sentences, spx=0.002, large=1, explained=1, session=SESSION, candidates=(),
         model="", written_at=None):
    ch.insert("news_why", [[sym, session, ret, 0.02, spx, None, 0, large, explained,
                            json.dumps(sentences), [], "yahoo", list(candidates), model, written_at]],
              ["symbol", "session", "ret", "sigma60", "spx_ret", "peer_ret", "peers_n", "large",
               "explained", "sentences", "cited_items", "price_source", "candidates", "model", "written_at"])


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


def _post(ch, path, body, plan):
    app.dependency_overrides[deps.get_client] = lambda: ch
    try:
        return TestClient(app).post(path, json=body, headers=_key(plan))
    finally:
        app.dependency_overrides.pop(deps.get_client, None)


def test_company_news_internal_plan_gets_why(ch):
    r = _get(ch, "/v1/news/nvda", "internal")
    assert r.status_code == 200
    b = r.json()
    assert b["kind"] == "company" and b["symbol"] == "NVDA" and b["withheld"] == []
    assert b["why"]["session"] == "2026-10-21" and b["why"]["ret"] == 0.05
    assert b["why"]["sentences"][0]["cites"] == ["f1"]
    assert b["why"]["written"] is False and b["why"]["model"] is None and b["why"]["candidates"] == []
    assert b["why"]["written_at"] is None and b["earnings_comment"]["written_at"] is None
    assert all(i["written_at"] is None for i in b["items"])
    assert b["earnings_comment"]["text"] == "Revenue grew." and b["earnings_comment"]["period_end"] == "2026-09-30"
    assert b["earnings_comment"]["model"] is None and b["earnings_comment"]["latest_quarter"] is False
    assert [i["id"] for i in b["items"]] == ["f1", "c1"]      # spx_ret 0.2%: no macro merged
    assert all(i["model"] is None and i["writable"] is False for i in b["items"])   # every summary is set
    assert b["writable"] == []


def test_company_news_pro_plan_withholds_price_parts(ch):
    from src.news.items import CREDITS
    r = _get(ch, "/v1/news/NVDA", "pro").json()
    assert r["why"] is None and "why_it_moved" in r["withheld"]
    assert r["earnings_comment"] and r["items"] and r["writable"] == []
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
    assert b["gainers"][0]["why"]["written"] is False and b["gainers"][0]["why"]["candidates"] == []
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
    assert b["why"] is None and b["earnings_comment"] is None and b["writable"] == []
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


def test_a_large_move_without_text_is_served_unwritten(ch):
    b = _get(ch, "/v1/news/market", "internal").json()
    msft = next(m for m in b["gainers"] if m["symbol"] == "MSFT")         # large, stored with no sentences
    assert msft["ret"] == 0.01 and msft["why"]["sentences"] == [] and msft["why"]["written"] is False
    assert _get(ch, "/v1/news/MSFT", "internal").json()["why"]["large"] is True


def test_a_small_move_without_sentences_is_null_but_still_ranks(ch):
    _why(ch, "MSFT", 0.01, [], large=0, explained=0)
    b = _get(ch, "/v1/news/market", "internal").json()
    msft = next(m for m in b["gainers"] if m["symbol"] == "MSFT")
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


# --- on-request writing ------------------------------------------------------------

MODEL = "gemini-test"
F0_TITLE = "Item 2.02 Results of Operations and Financial Condition"


def _unwritten_nvda(ch, candidates=("f0",)):
    """NVDA's large move with an earnings 8-K in the session's window and no text yet."""
    items.write_items(ch, [Item(id="f0", kind="earnings", symbols=["NVDA"], occurred_at=datetime(2026, 10, 21, 14, 0),
                                title=F0_TITLE, summary="", source="sec", links=[], importance=3, author="sec",
                                meta={})])
    _why(ch, "NVDA", 0.05, [], explained=0, candidates=candidates)


_WHY_REPLY = json.dumps({"sentences": [
    {"text": "NVDA rose 5.0% after it reported quarterly results.", "cites": ["f0", "market"]}]})


def _real_cache(monkeypatch):
    from src.api import cache
    store = {}
    monkeypatch.setattr(cache, "get", lambda k: store.get(k))
    monkeypatch.setattr(cache, "set", lambda k, v, ttl=300: store.__setitem__(k, json.loads(json.dumps(v, default=str))))
    return store


def test_prepare_forbidden_for_customer_plan(ch):
    _unwritten_nvda(ch)
    for plan in ("pro", "free"):
        r = _post(ch, "/v1/news/write/prepare", {"task": "why", "subject": "NVDA"}, plan)
        assert r.status_code == 403


def test_accept_forbidden_for_customer_plan(ch):
    _unwritten_nvda(ch)
    r = _post(ch, "/v1/news/write/accept", {"task": "why", "subject": "NVDA", "fingerprint": "x",
                                            "raw": _WHY_REPLY, "model": MODEL}, "pro")
    assert r.status_code == 403
    assert ch.query("SELECT model FROM news_why FINAL WHERE symbol = 'NVDA'").result_rows == [("",)]


def test_prepare_accept_roundtrip_internal(ch, monkeypatch):
    _real_cache(monkeypatch)
    _unwritten_nvda(ch)
    assert _get(ch, "/v1/news/NVDA", "internal").json()["why"]["written"] is False     # now cached
    r = _post(ch, "/v1/news/write/prepare", {"task": "why", "subject": "nvda"}, "internal")
    assert r.status_code == 200
    ready = r.json()
    assert ready["status"] == "ready" and ready["task"] == "why" and ready["subject"] == "NVDA"
    assert "f0" in ready["prompt"] and ready["fingerprint"]
    r = _post(ch, "/v1/news/write/accept", {"task": "why", "subject": "NVDA", "fingerprint": ready["fingerprint"],
                                            "raw": _WHY_REPLY, "model": MODEL}, "internal")
    assert r.status_code == 200
    out = r.json()
    assert out["status"] == "stored" and out["model"] == MODEL and out["written_at"] == "2026-10-22T15:00:00Z"
    assert out["author"] == "equifolio"
    assert out["text"] == "NVDA rose 5.0% after it reported quarterly results."
    assert out["sentences"] == [{"text": out["text"], "cites": ["f0", "market"]}]
    assert out["session"] == "2026-10-21" and out["cited_items"] == ["f0"]
    b = _get(ch, "/v1/news/NVDA", "internal").json()
    assert b["why"]["written"] is True and b["why"]["model"] == "gemini-test"
    assert b["why"]["written_at"] == "2026-10-22T15:00:00Z"
    assert b["why"]["sentences"][0]["cites"] == ["f0", "market"] and "why" not in b["writable"]
    again = _post(ch, "/v1/news/write/prepare", {"task": "why", "subject": "NVDA"}, "internal").json()
    assert again == out


def test_accept_stale_is_409(ch):
    _unwritten_nvda(ch)
    r = _post(ch, "/v1/news/write/accept", {"task": "why", "subject": "NVDA", "fingerprint": "not-the-facts",
                                            "raw": _WHY_REPLY, "model": MODEL}, "internal")
    assert r.status_code == 409 and r.json() == {"detail": "stale"}


def test_accept_rejected_is_422_with_reasons(ch):
    _unwritten_nvda(ch)
    fp = _post(ch, "/v1/news/write/prepare", {"task": "why", "subject": "NVDA"}, "internal").json()["fingerprint"]
    bad = json.dumps({"sentences": [{"text": "NVDA rose 9.9% after results.", "cites": ["f0"]}]})
    r = _post(ch, "/v1/news/write/accept", {"task": "why", "subject": "NVDA", "fingerprint": fp,
                                            "raw": bad, "model": MODEL}, "internal")
    assert r.status_code == 422
    b = r.json()
    assert b["detail"] == "rejected" and b["reasons"] and all(isinstance(x, str) for x in b["reasons"])
    assert _get(ch, "/v1/news/NVDA", "internal").json()["why"]["written"] is False


def test_nothing_to_write_is_404_and_unknown_task_422(ch):
    r = _post(ch, "/v1/news/write/prepare", {"task": "why", "subject": "ZZZZ"}, "internal")
    assert r.status_code == 404 and r.json() == {"detail": "no large move in the latest session"}
    r = _post(ch, "/v1/news/write/accept", {"task": "why", "subject": "ZZZZ", "fingerprint": "x",
                                            "raw": _WHY_REPLY, "model": MODEL}, "internal")
    assert r.status_code == 404
    assert _post(ch, "/v1/news/write/prepare", {"task": "poem", "subject": "NVDA"}, "internal").status_code == 422


def test_unwritten_why_is_served_with_candidates(ch):
    _unwritten_nvda(ch, candidates=("f0", "gone"))
    b = _get(ch, "/v1/news/NVDA", "internal").json()
    assert b["why"]["written"] is False and b["why"]["model"] is None and b["why"]["sentences"] == []
    assert b["why"]["candidates"] == [{"id": "f0", "title": F0_TITLE}]      # an id with no item is dropped
    assert "why" in b["writable"]
    m = _get(ch, "/v1/news/market", "internal").json()
    assert m["gainers"][0]["why"]["candidates"] == [{"id": "f0", "title": F0_TITLE}]


def test_sec_item_without_summary_is_writable_for_internal_only(ch):
    _unwritten_nvda(ch)
    f0 = next(i for i in _get(ch, "/v1/news/NVDA", "internal").json()["items"] if i["id"] == "f0")
    assert f0["writable"] is True and f0["model"] is None and f0["summary"] == ""
    f0 = next(i for i in _get(ch, "/v1/news/NVDA", "pro").json()["items"] if i["id"] == "f0")
    assert f0["writable"] is False


def test_written_filing_summary_carries_its_model(ch):
    items.write_items(ch, [Item(id="f2", kind="filing", symbols=["NVDA"], occurred_at=datetime(2026, 10, 21, 21, 0),
                                title="8-K", summary="NVDA named a new CFO.", source="sec", links=[], importance=3,
                                author="sec", meta={}, summary_model=MODEL, summary_at=NOW)])
    f2 = next(i for i in _get(ch, "/v1/news/NVDA", "internal").json()["items"] if i["id"] == "f2")
    assert f2["model"] == MODEL and f2["writable"] is False and f2["written_at"] == "2026-10-22T15:00:00Z"
    assert f2["author"] == "sec"


def test_resellable_plan_gets_no_why_and_no_writable(ch):
    _unwritten_nvda(ch)
    assert "why" in _get(ch, "/v1/news/NVDA", "internal").json()["writable"]
    p = _get(ch, "/v1/news/NVDA", "pro").json()
    assert p["why"] is None and "why_it_moved" in p["withheld"] and p["writable"] == []
    assert "f0" not in json.dumps(p.get("why")) and "candidates" not in json.dumps(p)
    fp = _post(ch, "/v1/news/write/prepare", {"task": "why", "subject": "NVDA"}, "internal").json()["fingerprint"]
    assert _post(ch, "/v1/news/write/accept", {"task": "why", "subject": "NVDA", "fingerprint": fp,
                                               "raw": _WHY_REPLY, "model": MODEL}, "internal").status_code == 200
    p = _get(ch, "/v1/news/NVDA", "pro").json()
    assert p["why"] is None and "why_it_moved" in p["withheld"] and p["writable"] == []
    assert all(i["writable"] is False for i in p["items"])
    m = _get(ch, "/v1/news/market", "pro").json()
    assert m["gainers"] is None and m["withheld"] == ["movers"]


def _fin(ch, sym, period_end, filed, fy, fp, vals):
    ch.insert("financials_std", [[sym, 1, "income", period_end, "quarterly", fy, fp, k, v, filed, "t"]
                                 for k, v in vals.items()],
              ["symbol", "cik", "statement", "period_end", "period_type", "fy", "fp", "field", "value",
               "filed", "map_version"])


def _quarter(ch, sym, period_end, filed):
    _fin(ch, sym, period_end - timedelta(days=364), filed - timedelta(days=364), 2025, "Q3",
         {"revenue": 30.0e9, "operating_income": 18.6e9, "net_income": 16.6e9, "eps_diluted": 0.67})
    _fin(ch, sym, period_end, filed, 2026, "Q3",
         {"revenue": 46.7e9, "operating_income": 28.4e9, "net_income": 26.4e9, "eps_diluted": 1.08})


def test_earnings_comment_latest_quarter_flag(ch):
    _quarter(ch, "NVDA", date(2026, 9, 30), date(2026, 10, 21))         # the stored comment's quarter
    b = _get(ch, "/v1/news/NVDA", "internal").json()
    assert b["earnings_comment"]["latest_quarter"] is True and "earnings_comment" not in b["writable"]
    ch.insert("news_earnings_comment", [["AMZN", date(2026, 6, 30), date(2026, 7, 30), "Old quarter.", "{}",
                                         MODEL, datetime(2026, 7, 31, 12, 0)]],
              ["symbol", "period_end", "filed", "text", "figures", "model", "written_at"])
    _quarter(ch, "AMZN", date(2026, 9, 30), date(2026, 10, 20))         # a newer quarter, not written
    b = _get(ch, "/v1/news/AMZN", "internal").json()
    ec = b["earnings_comment"]
    assert ec["period_end"] == "2026-06-30" and ec["latest_quarter"] is False and ec["model"] == MODEL
    assert ec["written_at"] == "2026-07-31T12:00:00Z"
    assert b["writable"] == ["earnings_comment"]
    assert _get(ch, "/v1/news/AMZN", "pro").json()["writable"] == []


def test_write_result_carries_the_stale_notice_for_an_old_quarter(monkeypatch):
    from src.news import ondemand
    monkeypatch.setattr(routes, "_now", lambda: datetime(2026, 10, 22, 18, 0))
    def stored(period_end):
        return ondemand.Stored("earnings_comment", "OLDCO", "Revenue fell.", [], "m", None,
                               {"period_end": period_end, "filed": date(2026, 7, 20)})
    assert routes._stored(stored(date(2026, 6, 23)))["text"] == "Revenue fell." + STALE
    assert routes._stored(stored(date(2026, 6, 24)))["text"] == "Revenue fell."


# --- resellable flag: an internal key asking for what a resellable plan would get -------

def test_resellable_flag_withholds_why_for_internal_key(ch):
    _why(ch, "NVDA", 0.05, [{"text": "x", "cites": []}], spx=-0.015)      # a big index day
    b = _get(ch, "/v1/news/NVDA?resellable=true", "internal").json()
    assert b["why"] is None and "why_it_moved" in b["withheld"] and "why" not in b["writable"]
    assert [i["id"] for i in b["items"]] == ["f1", "c1"]      # no macro merged


def test_resellable_flag_withholds_movers(ch):
    b = _get(ch, "/v1/news/market?resellable=true", "internal").json()
    assert b["gainers"] is None and b["losers"] is None and "movers" in b["withheld"]


def test_resellable_flag_withholds_fund_line(ch):
    b = _get(ch, "/v1/news/QQQ?resellable=true", "internal").json()
    assert b["kind"] == "fund" and b["fund_line"] is None and "fund_line" in b["withheld"]


def test_resellable_flag_keeps_filing_writable(ch):
    items.write_items(ch, [Item(id="f9", kind="filing", symbols=["NVDA"], occurred_at=datetime(2026, 10, 21, 21, 0),
                                title="8-K", summary="", source="sec", links=[], importance=3,
                                author="sec", meta={})])
    b = _get(ch, "/v1/news/NVDA?resellable=true", "internal").json()
    assert next(i for i in b["items"] if i["id"] == "f9")["writable"] is True


def test_resellable_flag_does_not_share_cache_with_internal(ch, monkeypatch):
    from src.api import cache
    store = {}
    monkeypatch.setattr(cache, "get", lambda k: store.get(k))
    monkeypatch.setattr(cache, "set", lambda k, v, ttl=300: store.__setitem__(k, json.loads(json.dumps(v, default=str))))
    assert _get(ch, "/v1/news/NVDA?resellable=true", "internal").json()["why"] is None
    assert _get(ch, "/v1/news/NVDA", "internal").json()["why"] is not None


def test_why_serves_cited_items_with_first_link(ch):
    items.write_items(ch, [Item(id="f0", kind="filing", symbols=["NVDA"], occurred_at=datetime(2026, 10, 21, 20, 0),
                                title="NVDA 8-K", summary="s", source="sec", importance=3, author="sec", meta={},
                                links=[Link("https://sec.gov/a", "sec.gov"), Link("https://b.com/x", "b.com")])])
    _why(ch, "NVDA", 0.05, [{"text": "a", "cites": ["f0", "market"]}, {"text": "b", "cites": ["f0", "nope"]}])
    b = _get(ch, "/v1/news/NVDA", "internal").json()
    assert b["why"]["cited"] == [{"id": "f0", "title": "NVDA 8-K", "url": "https://sec.gov/a", "domain": "sec.gov"}]
    m = _get(ch, "/v1/news/market", "internal").json()
    assert m["gainers"][0]["why"]["cited"] == b["why"]["cited"]
