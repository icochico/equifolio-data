"""Filing and earnings items from 8-Ks."""
from __future__ import annotations

import json
import re
import types
from datetime import date, datetime

import pytest

from src.news import filings, items

RESULTS = "Results of Operations and Financial Condition"
RELEASE = ("Micron Technology reports record quarterly revenue and strong demand across data center "
           "products.\nMore detail follows in the body of the release for investors.")
DOCS = [("8-K", "Item 2.02 results."), ("EX-99.1", RELEASE)]


def _row(**kw):
    base = dict(symbols=["MU"], cik=723125, company="Micron", accession="0000723125-26-000001",
                filed=date(2026, 10, 21), accepted_at=datetime(2026, 10, 21, 20, 5, 3),  # EDGAR time: naive US Eastern,
                items=RESULTS, url="https://www.sec.gov/Archives/edgar/data/723125/x-index.htm")
    base.update(kw)
    return base


def _item(**kw):
    return filings.to_item(_row(**kw))


def test_importance_takes_the_highest_item():
    assert filings.importance(f"{RESULTS} · Financial Statements and Exhibits") == 3
    assert filings.importance("Non-Reliance on Previously Issued Financial Statements") == 4
    assert filings.importance("Submission of Matters to a Vote of Security Holders") == 0
    assert filings.importance("") == 0
    assert filings.importance("Something unheard of") == 0
    assert filings.importance("Entry into a Material Definitive Agreement · Other Events") == 2


def test_results_8k_becomes_an_earnings_item_with_sec_wording():
    it = _item()
    assert (it.kind, it.author, it.title) == ("earnings", "sec", RESULTS)
    assert it.links[0].url.startswith("https://www.sec.gov/")
    assert it.id == items.item_id("sec", "0000723125-26-000001")
    assert it.symbols == ["MU"] and it.source == "sec" and it.importance == 3
    assert it.occurred_at == datetime(2026, 10, 22, 0, 5, 3)   # 20:05 EDT -> UTC
    est = _item(accepted_at=datetime(2026, 12, 1, 20, 5), filed=date(2026, 12, 1))
    assert est.occurred_at == datetime(2026, 12, 2, 1, 5)


def test_other_8k_is_a_filing_item_and_filed_date_falls_back_to_midnight_eastern():
    it = _item(items="Other Events", accepted_at=None)
    assert it.kind == "filing"
    assert it.occurred_at == datetime(2026, 10, 21, 4, 0)   # 00:00 EDT -> 04:00 UTC
    assert _item(items="Other Events", accepted_at=None, filed=date(2026, 12, 1)).occurred_at \
        == datetime(2026, 12, 1, 5, 0)                       # EST


def test_summary_facts_shape():
    f = filings.summary_facts(_item(), RELEASE + "x" * filings.EXCERPT_CHARS)
    assert [x.id for x in f] == ["source", "filing"]
    assert len(f[0].text) == filings.EXCERPT_CHARS and f[1].text == RESULTS
    assert filings.MAX_SUMMARY_CHARS == 160 and "160 characters" in filings.SUMMARY_INSTRUCTIONS


def test_documents_text_joins_the_documents_or_is_empty_when_unreadable():
    assert filings.documents_text(1, "a", docs=lambda c, a: DOCS) == "Item 2.02 results.\n\n" + RELEASE

    def boom(c, a):
        raise OSError("no network")
    assert filings.documents_text(1, "a", docs=boom) == ""


# --- store ---------------------------------------------------------------

chdb = pytest.importorskip("chdb")
from src.load import migrate  # noqa: E402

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
            return datetime.fromisoformat(v) if isinstance(v, str) and _DT.fullmatch(v) else v
        return types.SimpleNamespace(result_rows=[
            tuple(conv(v) for v in json.loads(line).values()) for line in out.splitlines()] if out else [])

    def insert(self, table, data, column_names, settings=None):
        vals = ", ".join("(" + ", ".join(_lit(v) for v in row) + ")" for row in data)
        self.sess.query(f"INSERT INTO {table} ({', '.join(column_names)}) VALUES {vals}")


@pytest.fixture
def ch():
    from chdb import session
    s = session.Session()
    s.query("DROP DATABASE IF EXISTS news_f")
    s.query("CREATE DATABASE news_f ENGINE = Atomic")
    s.query("USE news_f")
    for f in ("006_company_profiles.sql", "011_eightk_events.sql", "045_news.sql", "047_news_marks.sql"):
        for stmt in migrate.statements(f"{migrate.DDL_DIR}/{f}"):
            s.query(stmt)
    c = _Client(s)
    s.query("INSERT INTO company_profiles (symbol, cik) VALUES ('GOOG', 1652044), ('GOOGL', 1652044), ('MU', 723125)")
    for sym, cik, acc, items_ in (("GOOG", 1652044, "0001652044-26-000009", RESULTS),
                                  ("GOOGL", 1652044, "0001652044-26-000009", RESULTS),
                                  ("MU", 723125, "0000723125-26-000001", "Other Events")):
        c.insert("eightk_events", [[sym, cik, "Co", acc, date(2026, 10, 21), None,
                                    datetime(2026, 10, 21, 20, 0, 0), items_,
                                    f"https://www.sec.gov/{acc}", datetime(2026, 10, 22)]],
                 ["symbol", "cik", "company", "accession", "filed", "period", "accepted_at",
                  "items", "url", "fetched_at"])
    return c


def _no_documents(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("the sweep must not read filing documents")
    monkeypatch.setattr(filings, "_default_docs", boom)


def test_run_stores_items_without_summary_and_never_calls_a_model(ch, monkeypatch):
    _no_documents(monkeypatch)
    monkeypatch.setattr(filings.writer, "write", lambda *a, **k: pytest.fail("a model was called"))
    assert filings.run(ch, date(2026, 10, 20)) == 2
    got = items.read_items(ch)
    assert len(got) == 2 and all(i.summary == "" for i in got)
    g = next(i for i in got if i.kind == "earnings")
    assert sorted(g.symbols) == ["GOOG", "GOOGL"]


def test_run_is_idempotent_and_never_rewrites_a_stored_item(ch):
    assert filings.run(ch, date(2026, 10, 20)) == 2
    assert filings.run(ch, date(2026, 10, 20)) == 0
    assert len(items.read_items(ch)) == 2


def test_run_has_no_model_or_retry_parameters():
    import inspect
    params = inspect.signature(filings.run).parameters
    assert not {"complete", "retry_empty"} & set(params)
    assert "complete" not in inspect.signature(filings.poll).parameters


def test_results_8k_does_not_write_earnings_comment(ch, monkeypatch):
    from src.news import earnings_comment

    def boom(*a, **k):
        raise AssertionError("earnings_comment was called")
    monkeypatch.setattr(earnings_comment, "run", boom)
    assert filings.run(ch, date(2026, 10, 20)) == 2
    assert not hasattr(filings, "earnings_comment")


def test_until_bounds_the_window_exclusively(ch):
    assert filings.run(ch, date(2026, 10, 10), until=date(2026, 10, 21)) == 0   # filed 21st: out
    assert filings.run(ch, date(2026, 10, 10), until=date(2026, 10, 22)) == 2


# --- the live poll: EDGAR's current 8-K feed ---------------------------------------

NEW_ACC = "0000723125-26-000077"
POLL_AT = datetime(2026, 10, 22, 20, 10)
HEADER = """<pre>&lt;ACCEPTANCE-DATETIME&gt;20261022160512
CONFORMED SUBMISSION TYPE:\t8-K
ITEM INFORMATION:\t\tResults of Operations and Financial Condition
ITEM INFORMATION:\t\tFinancial Statements and Exhibits
COMPANY CONFORMED NAME:\t\t\tMICRON TECHNOLOGY INC</pre>"""


def _entry(acc=NEW_ACC, cik="0000723125", form="8-K"):
    return {"form": form, "company": "MICRON TECHNOLOGY INC", "cik": cik, "accession": acc,
            "filed": "2026-10-22", "items": ["2.02", "9.01"], "updated": "2026-10-22T16:05:12-04:00"}


def _feed(*pages):
    calls = []

    def feed(count, start):
        calls.append(start)
        i = start // count
        return list(pages[i]) if i < len(pages) else []
    feed.calls = calls
    return feed


def _header(text=HEADER):
    calls = []

    def header(cik, acc):
        calls.append(acc)
        if isinstance(text, Exception):
            raise text
        return text
    header.calls = calls
    return header


def test_live_poll_turns_a_feed_8k_into_an_item_within_one_run(ch, monkeypatch):
    _no_documents(monkeypatch)
    monkeypatch.setattr(filings.writer, "write", lambda *a, **k: pytest.fail("a model was called"))
    hdr = _header()
    n = filings.poll(ch, POLL_AT, feed=_feed([_entry()]), header=hdr)
    assert n == 1 and hdr.calls == [NEW_ACC]
    it = next(i for i in items.read_items(ch) if i.id == items.item_id("sec", NEW_ACC))
    assert it.kind == "earnings" and it.symbols == ["MU"] and it.source == "sec" and it.author == "sec"
    assert it.title == "Results of Operations and Financial Condition · Financial Statements and Exhibits"
    assert it.occurred_at == datetime(2026, 10, 22, 20, 5, 12)          # 16:05:12 EDT
    assert it.summary == ""
    assert it.links[0].url == "https://www.sec.gov/Archives/edgar/data/723125/000072312526000077/" \
                              "0000723125-26-000077-index.htm"
    assert items.last_mark(ch, filings.LIVE_MARK) == POLL_AT


def test_live_poll_does_not_refetch_a_stored_accession(ch):
    filings.run(ch, date(2026, 10, 20))   # the daily-index items
    hdr = _header()
    feed = [_entry(), _entry(acc="0000723125-26-000001")]
    assert filings.poll(ch, POLL_AT, feed=_feed(feed), header=hdr) == 1
    assert filings.poll(ch, POLL_AT, feed=_feed(feed), header=hdr) == 0
    assert hdr.calls == [NEW_ACC]


def test_live_poll_skips_uncovered_filers_and_other_forms(ch):
    hdr = _header()
    feed = [_entry(acc="0000000001-26-000001", cik="0000000001"), _entry(acc="0000723125-26-000088", form="8-K/A")]
    assert filings.poll(ch, POLL_AT, feed=_feed(feed), header=hdr) == 0
    assert hdr.calls == []
    assert items.last_mark(ch, filings.LIVE_MARK) == POLL_AT          # the feed was read: a success


def test_live_poll_reads_further_pages_until_a_stored_accession(ch):
    filings.run(ch, date(2026, 10, 20))
    older = _entry(acc="0000723125-26-000070")
    feed = _feed([_entry()], [older, _entry(acc="0000723125-26-000001")], [_entry(acc="0000723125-26-000060")])
    hdr = _header()
    assert filings.poll(ch, POLL_AT, feed=feed, header=hdr, count=1) == 2
    assert feed.calls == [0, 1]
    assert sorted(hdr.calls) == ["0000723125-26-000070", NEW_ACC]


def test_a_failed_poll_records_no_mark_and_is_retried(ch):
    assert filings.poll(ch, POLL_AT, feed=_feed([]), header=_header()) == 0
    assert items.last_mark(ch, filings.LIVE_MARK) is None                # an empty feed is a failed read
    assert filings.poll(ch, POLL_AT, feed=_feed([_entry()]), header=_header(OSError("sec down"))) == 0
    assert items.last_mark(ch, filings.LIVE_MARK) is None and items.read_items(ch) == []
    assert filings.poll(ch, POLL_AT, feed=_feed([_entry()]), header=_header()) == 1
    assert items.last_mark(ch, filings.LIVE_MARK) == POLL_AT


def test_the_later_sweep_keeps_the_item_the_live_poll_wrote(ch):
    filings.poll(ch, POLL_AT, feed=_feed([_entry()]), header=_header())
    ch.insert("eightk_events", [["MU", 723125, "Micron", NEW_ACC, date(2026, 10, 22), None,
                                 datetime(2026, 10, 22, 16, 5, 12), RESULTS + " · Financial Statements and Exhibits",
                                 "https://www.sec.gov/x", datetime(2026, 10, 23)]],
              ["symbol", "cik", "company", "accession", "filed", "period", "accepted_at",
               "items", "url", "fetched_at"])
    assert filings.run(ch, date(2026, 10, 19)) == 2      # only the two daily-index 8-Ks
    assert len([i for i in items.read_items(ch) if i.id == items.item_id("sec", NEW_ACC)]) == 1
