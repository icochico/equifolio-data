"""On-request prepare and accept against ClickHouse (chdb): the three tasks, stale facts,
rejections, first text wins, and the subjects that have nothing to write."""
from __future__ import annotations

import inspect
import json
import re
import types
from datetime import date, datetime, timedelta

import pytest

chdb = pytest.importorskip("chdb")

from src.load import migrate  # noqa: E402
from src.news import filings, items, moves, ondemand, writer  # noqa: E402
from src.news.items import Item, Link  # noqa: E402

TUE = date(2026, 10, 20)
MON = date(2026, 10, 19)
CLOSE_RUN = datetime(2026, 10, 20, 23, 15)       # 19:15 ET
NOW = datetime(2026, 10, 21, 12, 15)             # 08:15 ET Wednesday
MODEL = "gemini-test"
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

        def conv(k, v):
            if k.startswith("toString("):          # the query asked for a string, as clickhouse_connect gives
                return v
            if isinstance(v, str) and _DT.fullmatch(v):
                return datetime.fromisoformat(v)
            if isinstance(v, str) and re.fullmatch(r"\d{4}-\d\d-\d\d", v):
                return date.fromisoformat(v)
            return v
        return types.SimpleNamespace(result_rows=[
            tuple(conv(k, v) for k, v in json.loads(line).items()) for line in out.splitlines()] if out else [])

    def insert(self, table, data, column_names, settings=None):
        vals = ", ".join("(" + ", ".join(_lit(v) for v in row) + ")" for row in data)
        self.sess.query(f"INSERT INTO {table} ({', '.join(column_names)}) VALUES {vals}")


@pytest.fixture
def ch():
    from chdb import session
    s = session.Session()
    s.query("DROP DATABASE IF EXISTS news_o")
    s.query("CREATE DATABASE news_o ENGINE = Atomic")
    s.query("USE news_o")
    for f in ("001_core.sql", "002_gold.sql", "006_company_profiles.sql", "008_etf_holdings.sql",
              "011_eightk_events.sql", "022_business_peers.sql", "023_business_peers_misfit.sql",
              "024_company_guidance.sql", "034_market_snapshot.sql", "035_market_snapshot_split_factor.sql",
              "036_market_snapshot_book_lens.sql", "045_news.sql", "047_news_marks.sql", "049_news_on_request.sql"):
        for stmt in migrate.statements(f"{migrate.DDL_DIR}/{f}"):
            s.query(stmt)
    return _Client(s)


# --- why fixtures (as in test_news_moves_chdb) -----------------------------------

def _sessions(n=70, last=TUE):
    out, d = [], last
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return out[::-1]


def _bars(ch, sym, last_ret, step=0.01):
    days = _sessions()
    closes, c = [100.0], 100.0
    for i in range(len(days) - 2):
        c *= 1 + (step if i % 2 == 0 else -step)
        closes.append(c)
    closes.append(closes[-1] * (1 + last_ret))
    ch.insert("eod_bars", [[sym, d, c, c, c, c, 1000, c, "yahoo"] for d, c in zip(days, closes, strict=True)],
              ["symbol", "dt", "open", "high", "low", "close", "volume", "adj_close", "source"])


def _filing(ch, sym, at, acc="acc1"):
    it = Item(id=items.item_id("sec", acc), kind="earnings", symbols=[sym], occurred_at=at,
              title="Item 2.02 Results of Operations and Financial Condition", summary="", source="sec",
              links=[Link("https://www.sec.gov/x", "sec.gov")], importance=3, author="sec", meta={})
    items.write_items(ch, [it])
    return it.id


def _market(ch):
    """NVDA -6.2% (large) with an earnings 8-K the evening before; AMD, KO small; QQQ a fund."""
    items.mark(ch, "filings_live", datetime(2026, 10, 20, 21, 0))
    _bars(ch, "^GSPC", -0.004, step=0.005)
    for sym, r in (("NVDA", -0.062), ("AMD", -0.005), ("KO", 0.002), ("QQQ", -0.021)):
        _bars(ch, sym, r)
    for sym, mcap in (("NVDA", 4e12), ("AMD", 3e11), ("KO", 2.8e11), ("QQQ", 3.5e11)):
        ch.insert("market_snapshot", [[sym, MON, mcap]], ["symbol", "as_of", "market_cap"])
    ch.insert("fund_tickers", [["QQQ", "S1", "C1", 1]], ["ticker", "series_id", "class_id", "cik"])
    ch.insert("business_peers", [["NVDA", "AMD", 0.4, datetime(2026, 10, 18)],
                                 ["NVDA", "KO", 0.1, datetime(2026, 10, 18)]],
              ["symbol", "peer", "similarity", "computed_at"])
    fid = _filing(ch, "NVDA", datetime(2026, 10, 19, 21, 30))
    moves.run(ch, CLOSE_RUN, "close")
    return fid


def _why_reply(fid, text="NVDA fell 6.2% after it reported quarterly results."):
    return json.dumps({"sentences": [{"text": text, "cites": [fid, "market"]}]})


# --- earnings fixtures -----------------------------------------------------------

def _fin(ch, sym, period_end, filed, fy, fp, vals):
    ch.insert("financials_std", [[sym, 1, "income", period_end, "quarterly", fy, fp, k, v, filed, "t"]
                                 for k, v in vals.items()],
              ["symbol", "cik", "statement", "period_end", "period_type", "fy", "fp", "field", "value",
               "filed", "map_version"])


def _quarters(ch, sym="NVDA"):
    _fin(ch, sym, date(2025, 7, 27), date(2025, 8, 27), 2026, "Q2",
         {"revenue": 30.0e9, "operating_income": 18.6e9, "net_income": 16.6e9, "eps_diluted": 0.67})
    _fin(ch, sym, date(2026, 7, 27), date(2026, 8, 26), 2027, "Q2",
         {"revenue": 46.7e9, "operating_income": 28.4e9, "net_income": 26.4e9, "eps_diluted": 1.08})


_EC_REPLY = json.dumps({"sentences": [
    {"text": "Revenue was $46.7 billion, up 55.7% from a year earlier.", "cites": ["rev_yoy"]},
    {"text": "Diluted EPS rose 61.2%.", "cites": ["eps_yoy"]}]})


# --- filing fixtures -------------------------------------------------------------

ACC = "0000723125-26-000001"
RELEASE = ("Micron Technology reports record quarterly revenue and strong demand across data center "
           "products.\nMore detail follows in the body of the release for investors.")


def _docs(cik, accession):
    return [("8-K", "Item 2.02 results."), ("EX-99.1", RELEASE)]


def _no_docs(cik, accession):
    raise OSError("EDGAR unreachable")


def _eightk(ch):
    ch.sess.query("INSERT INTO company_profiles (symbol, cik) VALUES ('MU', 723125)")
    ch.insert("eightk_events", [["MU", 723125, "Micron", ACC, date(2026, 10, 21), None,
                                 datetime(2026, 10, 21, 20, 0, 0), "Results of Operations and Financial Condition",
                                 f"https://www.sec.gov/{ACC}", datetime(2026, 10, 22)]],
              ["symbol", "cik", "company", "accession", "filed", "period", "accepted_at",
               "items", "url", "fetched_at"])
    filings.run(ch, date(2026, 10, 20))
    return items.item_id("sec", ACC)


_SUMMARY = "Micron reported its quarterly results in a current report."
_FILING_REPLY = json.dumps({"sentences": [{"text": _SUMMARY, "cites": ["filing"]}]})


def _item(ch, iid):
    return next(i for i in items.read_items(ch, limit=500) if i.id == iid)


def _rejections(ch):
    return ch.query("SELECT task, subject, reasons, raw FROM news_rejections ORDER BY at").result_rows


# --- prepare then accept ---------------------------------------------------------

def test_prepare_then_accept_stores_with_model_why(ch):
    fid = _market(ch)
    r = ondemand.prepare(ch, "why", "nvda", NOW)
    assert isinstance(r, ondemand.Ready) and (r.task, r.subject) == ("why", "NVDA")
    assert '"id": "market"' in r.prompt and fid in r.prompt
    out = ondemand.accept(ch, "why", "NVDA", r.fingerprint, _why_reply(fid), MODEL, NOW)
    assert isinstance(out, ondemand.Stored)
    assert out.text == "NVDA fell 6.2% after it reported quarterly results."
    assert out.sentences == [{"text": out.text, "cites": [fid, "market"]}]
    assert out.extra == {"session": TUE, "cited_items": [fid]}
    again = ondemand.prepare(ch, "why", "NVDA", NOW)
    assert isinstance(again, ondemand.Stored) and again.model == MODEL and again.text == out.text
    assert again.written_at == NOW and again.sentences == out.sentences and again.extra == out.extra
    row = ch.query("SELECT explained, cited_items, model, candidates, large, ret, peers_n "
                   "FROM news_why FINAL WHERE symbol = 'NVDA'").result_rows
    assert row == [(1, [fid], MODEL, [fid], 1, pytest.approx(-0.062), 2)]
    # the next job run keeps the written text
    moves.run(ch, NOW, "premarket")
    assert ch.query("SELECT model FROM news_why FINAL WHERE symbol = 'NVDA'").result_rows == [(MODEL,)]


def test_prepare_then_accept_stores_with_model_earnings_comment(ch):
    _quarters(ch)
    r = ondemand.prepare(ch, "earnings_comment", "nvda", NOW)
    assert isinstance(r, ondemand.Ready) and r.subject == "NVDA" and '"id": "rev_yoy"' in r.prompt
    out = ondemand.accept(ch, "earnings_comment", "NVDA", r.fingerprint, _EC_REPLY, MODEL, NOW)
    assert isinstance(out, ondemand.Stored)
    lead = "Quarter ended Jul 27, 2026 (filed Aug 26, 2026): "
    assert out.text == lead + "Revenue was $46.7 billion, up 55.7% from a year earlier. Diluted EPS rose 61.2%."
    assert out.extra == {"period_end": date(2026, 7, 27), "filed": date(2026, 8, 26)}
    again = ondemand.prepare(ch, "earnings_comment", "NVDA", NOW)
    assert isinstance(again, ondemand.Stored) and again.model == MODEL and again.text == out.text
    assert again.written_at == NOW and again.extra == out.extra
    (text, figures, model), = ch.query("SELECT text, figures, model FROM news_earnings_comment FINAL").result_rows
    assert text == out.text and model == MODEL       # no stale tail: the API adds it when serving
    assert json.loads(figures)["rev_yoy"] == {"revenue_yoy_pct": 55.7}


def test_prepare_then_accept_stores_with_model_filing_summary(ch):
    iid = _eightk(ch)
    r = ondemand.prepare(ch, "filing_summary", iid, NOW, docs=_docs)
    assert isinstance(r, ondemand.Ready) and r.subject == iid and "Micron Technology reports" in r.prompt
    before = _item(ch, iid)
    out = ondemand.accept(ch, "filing_summary", iid, r.fingerprint, _FILING_REPLY, MODEL, NOW, docs=_docs)
    assert isinstance(out, ondemand.Stored) and out.text == _SUMMARY
    again = ondemand.prepare(ch, "filing_summary", iid, NOW, docs=_docs)
    assert isinstance(again, ondemand.Stored) and again.model == MODEL and again.text == _SUMMARY
    assert again.written_at == NOW
    after = _item(ch, iid)
    assert (after.summary, after.summary_model, after.summary_at) == (_SUMMARY, MODEL, NOW)
    for f in ("kind", "symbols", "occurred_at", "title", "source", "links", "importance", "author", "meta"):
        assert getattr(after, f) == getattr(before, f), f


def test_on_request_filing_summary_survives_the_daily_sweep(ch):
    iid = _eightk(ch)
    r = ondemand.prepare(ch, "filing_summary", iid, NOW, docs=_docs)
    ondemand.accept(ch, "filing_summary", iid, r.fingerprint, _FILING_REPLY, MODEL, NOW, docs=_docs)
    filings.run(ch, date(2026, 10, 20))
    it = _item(ch, iid)
    assert (it.summary, it.summary_model) == (_SUMMARY, MODEL)


def test_items_without_a_summary_read_back_empty_model(ch):
    iid = _eightk(ch)
    it = _item(ch, iid)
    assert (it.summary, it.summary_model, it.summary_at) == ("", "", None)


# --- accept outcomes -------------------------------------------------------------

def test_accept_stale_when_facts_changed(ch):
    fid = _market(ch)
    r = ondemand.prepare(ch, "why", "NVDA", NOW)
    _filing(ch, "NVDA", datetime(2026, 10, 20, 14, 0), acc="acc2")     # 10:00 ET, inside the window
    out = ondemand.accept(ch, "why", "NVDA", r.fingerprint, _why_reply(fid), MODEL, NOW)
    assert isinstance(out, ondemand.Stale)
    assert ch.query("SELECT model FROM news_why FINAL WHERE symbol = 'NVDA'").result_rows == [("",)]
    assert _rejections(ch) == []


def test_accept_rejected_logs(ch):
    _market(ch)
    r = ondemand.prepare(ch, "why", "NVDA", NOW)
    raw = json.dumps({"sentences": [{"text": "NVDA fell 6.2% after results.", "cites": ["nope"]}]})
    out = ondemand.accept(ch, "why", "NVDA", r.fingerprint, raw, MODEL, NOW)
    assert isinstance(out, ondemand.Rejected) and any(x.startswith("cites") for x in out.reasons)
    (task, subject, reasons, logged), = _rejections(ch)
    assert (task, subject, logged) == ("why", "NVDA", raw) and reasons == out.reasons
    assert isinstance(ondemand.prepare(ch, "why", "NVDA", NOW), ondemand.Ready)


def test_accept_unparseable_reply_is_rejected_not_stored(ch):
    _quarters(ch)
    r = ondemand.prepare(ch, "earnings_comment", "NVDA", NOW)
    out = ondemand.accept(ch, "earnings_comment", "NVDA", r.fingerprint, "Sorry, I can't help.", MODEL, NOW)
    assert out == ondemand.Rejected(["parse: unreadable model response"])
    assert ch.query("SELECT count() FROM news_earnings_comment").result_rows == [(0,)]
    assert len(_rejections(ch)) == 1
    assert isinstance(ondemand.prepare(ch, "earnings_comment", "NVDA", NOW), ondemand.Ready)


def test_accept_empty_reply_is_rejected_and_logged(ch):
    iid = _eightk(ch)
    r = ondemand.prepare(ch, "filing_summary", iid, NOW, docs=_docs)
    out = ondemand.accept(ch, "filing_summary", iid, r.fingerprint, '{"sentences":[]}', MODEL, NOW, docs=_docs)
    assert out == ondemand.Rejected(["empty: the facts did not support a text"])
    assert _rejections(ch)[0][:3] == ("filing_summary", iid, ["empty: the facts did not support a text"])
    assert _item(ch, iid).summary == ""


def test_accept_after_accept_returns_first_text(ch):
    fid = _market(ch)
    r = ondemand.prepare(ch, "why", "NVDA", NOW)
    first = ondemand.accept(ch, "why", "NVDA", r.fingerprint, _why_reply(fid), MODEL, NOW)
    later = NOW + timedelta(minutes=5)
    second = ondemand.accept(ch, "why", "NVDA", r.fingerprint,
                             _why_reply(fid, "NVDA dropped 6.2% after its quarterly results."), "other-model", later)
    assert isinstance(second, ondemand.Stored)
    assert (second.text, second.model, second.written_at) == (first.text, MODEL, NOW)
    assert ch.query("SELECT model FROM news_why FINAL WHERE symbol = 'NVDA'").result_rows == [(MODEL,)]


# --- nothing to write ------------------------------------------------------------

def _why_row(ch, sym, session, large):
    ch.insert("news_why", [[sym, session, -0.062, 0.01, -0.004, None, 0, large, 0, "[]", [], "yahoo", ["x"], "", None]],
              list(moves._COLUMNS))


def test_prepare_why_for_old_session_is_nothing_to_write(ch):
    _why_row(ch, "NVDA", MON, 1)
    _why_row(ch, "AMD", TUE, 0)
    with pytest.raises(ondemand.NothingToWrite, match="latest session"):
        ondemand.prepare(ch, "why", "NVDA", NOW)


def test_prepare_why_small_move_or_fund_is_nothing_to_write(ch):
    _market(ch)
    with pytest.raises(ondemand.NothingToWrite):
        ondemand.prepare(ch, "why", "AMD", NOW)
    with pytest.raises(ondemand.NothingToWrite):
        ondemand.prepare(ch, "why", "QQQ", NOW)


def test_prepare_filing_without_documents_is_nothing_to_write(ch):
    iid = _eightk(ch)
    with pytest.raises(ondemand.NothingToWrite, match="filing text unavailable"):
        ondemand.prepare(ch, "filing_summary", iid, NOW, docs=_no_docs)


def test_prepare_unknown_subjects_are_nothing_to_write(ch):
    with pytest.raises(ondemand.NothingToWrite):
        ondemand.prepare(ch, "filing_summary", "deadbeefdeadbeef", NOW, docs=_docs)
    with pytest.raises(ondemand.NothingToWrite):
        ondemand.prepare(ch, "earnings_comment", "NOPE", NOW)


def test_unknown_task_raises_value_error(ch):
    with pytest.raises(ValueError):
        ondemand.prepare(ch, "geo", "NVDA", NOW)
    with pytest.raises(ValueError):
        ondemand.accept(ch, "geo", "NVDA", "f", "{}", MODEL, NOW)
    assert ondemand.TASKS == ("filing_summary", "earnings_comment", "why")


def test_writer_has_no_model_client():
    assert not hasattr(writer, "write")
    assert "analyst_llm" not in inspect.getsource(writer)
