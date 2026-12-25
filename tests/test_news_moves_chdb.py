"""Why it moved against ClickHouse (chdb): the item window, macro gate, close and premarket runs."""
from __future__ import annotations

import json
import re
import types
from datetime import date, datetime, timedelta

import pytest

chdb = pytest.importorskip("chdb")

from src.load import migrate  # noqa: E402
from src.news import items, moves  # noqa: E402
from src.news.items import Item, Link  # noqa: E402

TUE = date(2026, 10, 20)
MON = date(2026, 10, 19)
CLOSE_RUN = datetime(2026, 10, 20, 23, 15)       # 19:15 ET
PREMARKET_RUN = datetime(2026, 10, 21, 12, 15)   # 08:15 ET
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
    s.query("DROP DATABASE IF EXISTS news_m")
    s.query("CREATE DATABASE news_m ENGINE = Atomic")
    s.query("USE news_m")
    for f in ("001_core.sql", "006_company_profiles.sql", "008_etf_holdings.sql", "022_business_peers.sql", "023_business_peers_misfit.sql",
              "034_market_snapshot.sql", "035_market_snapshot_split_factor.sql",
              "036_market_snapshot_book_lens.sql", "045_news.sql", "047_news_marks.sql", "049_news_on_request.sql"):
        for stmt in migrate.statements(f"{migrate.DDL_DIR}/{f}"):
            s.query(stmt)
    return _Client(s)


def _sessions(n=70, last=TUE):
    out, d = [], last
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return out[::-1]


def _wiggle(n, step=0.01):
    out, c = [100.0], 100.0
    for i in range(n - 1):
        c *= 1 + (step if i % 2 == 0 else -step)
        out.append(c)
    return out


def _bars(ch, sym, last_ret, step=0.01, sessions=None):
    days = sessions or _sessions()
    closes = _wiggle(len(days) - 1, step)
    closes.append(closes[-1] * (1 + last_ret))
    ch.insert("eod_bars", [[sym, d, c, c, c, c, 1000, c, "yahoo"] for d, c in zip(days, closes)],
              ["symbol", "dt", "open", "high", "low", "close", "volume", "adj_close", "source"])


def _snapshot(ch, sym, mcap, as_of=MON):
    ch.insert("market_snapshot", [[sym, as_of, mcap]], ["symbol", "as_of", "market_cap"])


def _filing(ch, sym, at, acc="acc1", text="Item 2.02 Results of Operations and Financial Condition"):
    it = Item(id=items.item_id("sec", acc), kind="earnings", symbols=[sym], occurred_at=at, title=text,
              summary="Reported quarterly results.", source="sec", links=[Link("https://www.sec.gov/x", "sec.gov")],
              importance=3, author="sec", meta={})
    items.write_items(ch, [it])
    return it.id


AFTER_CLOSE_POLL = datetime(2026, 10, 20, 21, 0)    # 17:00 ET on the session day


def _market(ch, polled=True):
    """NVDA -6.2% on a 1% sd with two flat peers; AMD -0.5%, KO +0.2%; the S&P 500 -0.4%; QQQ a fund.
    `polled`: the live filings poll completed after the session's close."""
    if polled:
        items.mark(ch, "filings_live", AFTER_CLOSE_POLL)
    _bars(ch, "^GSPC", -0.004, step=0.005)
    _bars(ch, "NVDA", -0.062)
    _bars(ch, "AMD", -0.005)
    _bars(ch, "KO", 0.002)
    _bars(ch, "QQQ", -0.021)
    for sym, mcap in (("NVDA", 4e12), ("AMD", 3e11), ("KO", 2.8e11), ("QQQ", 3.5e11), ("^GSPC", 1e15)):
        _snapshot(ch, sym, mcap)
    ch.insert("fund_tickers", [["QQQ", "S1", "C1", 1]], ["ticker", "series_id", "class_id", "cik"])
    ch.insert("business_peers", [["NVDA", "AMD", 0.4, datetime(2026, 10, 18)],
                                 ["NVDA", "KO", 0.1, datetime(2026, 10, 18)]],
              ["symbol", "peer", "similarity", "computed_at"])


def _rows(ch):
    rows = ch.query("SELECT symbol, large, explained, sentences, cited_items, price_source, peers_n, candidates "
                    "FROM news_why FINAL ORDER BY symbol").result_rows
    return {r[0]: {"large": r[1], "explained": r[2], "sentences": json.loads(r[3]), "cited": r[4],
                   "price_source": r[5], "peers_n": r[6], "candidates": r[7]} for r in rows}


def test_migration_049_columns_exist(ch):
    def cols(table):
        return {r[0] for r in ch.query(
            f"SELECT name FROM system.columns WHERE database = 'news_m' AND table = '{table}'").result_rows}
    assert {"candidates", "model", "written_at"} <= cols("news_why")
    assert {"summary_model", "summary_at"} <= cols("news_items")
    assert {"model", "written_at"} <= cols("news_earnings_comment")
    for stmt in migrate.statements(f"{migrate.DDL_DIR}/049_news_on_request.sql"):
        ch.sess.query(stmt)                     # IF NOT EXISTS: a second application is harmless


def test_run_close_never_calls_a_model(ch):
    _market(ch)
    _filing(ch, "NVDA", datetime(2026, 10, 19, 21, 30))
    assert moves.run(ch, CLOSE_RUN, "close") == 4
    assert moves.run(ch, PREMARKET_RUN, "premarket") == 0


# --- candidates ------------------------------------------------------------------

def test_candidates_window_and_market_fact(ch):
    _market(ch)
    inside = _filing(ch, "NVDA", datetime(2026, 10, 19, 21, 30), "acc-in")    # after Monday's 16:00 ET close
    _filing(ch, "NVDA", datetime(2026, 10, 19, 19, 0), "acc-before")           # before it
    m = moves.MoveStats("NVDA", TUE, -0.062, 0.01, -0.004, -0.005, 1)
    fs = moves.candidates(ch, m, datetime(2026, 10, 19, 20, 0), CLOSE_RUN)
    assert [f.id for f in fs if f.kind != "market"] == [inside]
    market = [f for f in fs if f.kind == "market"]
    assert len(market) == 1
    assert "-6.2%" in market[0].text and "-0.4%" in market[0].text and "-0.5%" in market[0].text
    assert market[0].figures == {"ret_pct": -6.2, "spx_pct": -0.4, "peer_pct": -0.5}


def test_macro_only_offered_when_market_moved(ch):
    cpi = Item(id="cpi1", kind="macro", symbols=[], occurred_at=datetime(2026, 10, 20, 12, 30),
               title="CPI +0.4% m/m, 3.1% y/y in September (prior +0.2% m/m)", summary="", source="bls",
               links=[], importance=3, author="template",
               meta={"status": "released", "figures": {"mm": 0.4, "yy": 3.1, "pmm": 0.2}})
    sched = Item(id="ppi1", kind="macro", symbols=[], occurred_at=datetime(2026, 10, 20, 12, 30),
                 title="PPI release scheduled", summary="", source="bls", links=[], importance=2,
                 author="template", meta={"status": "scheduled"})
    items.write_items(ch, [cpi, sched])
    at = datetime(2026, 10, 19, 20, 0)
    quiet = moves.MoveStats("NVDA", TUE, -0.062, 0.01, -0.004, None, 0)
    assert [f.kind for f in moves.candidates(ch, quiet, at, CLOSE_RUN)] == ["market"]
    loud = moves.MoveStats("NVDA", TUE, -0.062, 0.01, -0.015, None, 0)
    macro = [f for f in moves.candidates(ch, loud, at, CLOSE_RUN) if f.kind == "macro"]
    assert [f.id for f in macro] == ["cpi1"]                         # released only
    assert macro[0].figures == {"mm": 0.4, "yy": 3.1, "pmm": 0.2}


# --- close run -------------------------------------------------------------------

def test_8k_night_before_is_listed_as_a_candidate(ch):
    _market(ch)
    fid = _filing(ch, "NVDA", datetime(2026, 10, 19, 21, 30))
    n = moves.run(ch, CLOSE_RUN, "close")
    rows = _rows(ch)
    # an item in the window: candidates only, the text waits for a request
    assert rows["NVDA"]["large"] == 1 and rows["NVDA"]["explained"] == 0
    assert rows["NVDA"]["candidates"] == [fid] and rows["NVDA"]["cited"] == [] and rows["NVDA"]["peers_n"] == 2
    assert rows["NVDA"]["sentences"] == []
    # the S&P 500 moved the same way: a templated line citing the market
    assert rows["AMD"]["large"] == 0 and rows["AMD"]["explained"] == 1
    assert rows["AMD"]["sentences"] == [{"text": "Moved -0.5% as the S&P 500 fell 0.4%.", "cites": ["market"]}]
    assert rows["KO"]["sentences"][0]["text"] == \
        "No filing, release or report in our sources explains Tuesday's 0.2% rise."
    # the fund gets its line, never a why; the index gets nothing
    assert rows["QQQ"] == {"large": 0, "explained": 0, "cited": [], "candidates": [], "price_source": "yahoo", "peers_n": 0,
                           "sentences": [{"text": "QQQ -2.1% vs S&P 500 -0.4% on Oct 20.", "cites": []}]}
    assert "^GSPC" not in rows
    assert n == 4


def test_rerun_same_session_one_row(ch):
    _market(ch)
    fid = _filing(ch, "NVDA", datetime(2026, 10, 19, 21, 30))
    moves.run(ch, CLOSE_RUN, "close")
    moves.run(ch, CLOSE_RUN, "close")
    assert ch.query("SELECT count() FROM news_why FINAL WHERE symbol = 'NVDA'").result_rows[0][0] == 1
    assert ch.query("SELECT count() FROM news_why FINAL WHERE symbol = 'QQQ'").result_rows[0][0] == 1


def test_rows_record_price_source(ch):
    _market(ch)
    moves.run(ch, CLOSE_RUN, "close")
    rows = _rows(ch)
    assert rows and {r["price_source"] for r in rows.values()} == {"yahoo"}
    # nothing explains NVDA: the row says so, it does not pretend to explain
    assert rows["NVDA"]["explained"] == 0


def test_close_run_before_the_bell_uses_the_previous_session(ch):
    _market(ch)
    _bars(ch, "^GSPC", 0.0, step=0.005, sessions=_sessions(70, last=date(2026, 10, 21)))
    assert moves.last_session(ch, datetime(2026, 10, 21, 15, 0)) == TUE      # 11:00 ET Wednesday
    assert moves.last_session(ch, datetime(2026, 10, 21, 21, 0)) == date(2026, 10, 21)


def test_a_written_row_survives_a_rerun(ch):
    _market(ch)
    fid = _filing(ch, "NVDA", datetime(2026, 10, 19, 21, 30))
    text = json.dumps([{"text": "NVDA fell 6.2% after it reported quarterly results.", "cites": [fid, "market"]}])
    cols = ["symbol", "session", "ret", "sigma60", "spx_ret", "peer_ret", "peers_n", "large", "explained",
            "sentences", "cited_items", "price_source", "candidates", "model", "written_at", "ingested_at"]
    ch.insert("news_why", [["NVDA", TUE, -0.062, 0.01, -0.004, None, 0, 1, 1, text, [fid], "yahoo", [fid],
                            "gemini-x", datetime(2026, 10, 20, 22, 0), datetime(2026, 10, 20, 22, 0)]], cols)
    moves.run(ch, CLOSE_RUN, "close")
    moves.run(ch, PREMARKET_RUN, "premarket")
    r = _rows(ch)["NVDA"]
    assert r["explained"] == 1 and r["cited"] == [fid] and r["sentences"][0]["cites"] == [fid, "market"]
    assert ch.query("SELECT model FROM news_why FINAL WHERE symbol = 'NVDA'").result_rows == [("gemini-x",)]


# --- premarket -------------------------------------------------------------------

def _why_row(ch, sym, ingested_at, ret=-0.005):
    ch.insert("news_why", [[sym, TUE, ret, 0.01, -0.004, None, 0, 0, 0,
                            json.dumps([{"text": "old", "cites": []}]), [], "yahoo", ingested_at]],
              ["symbol", "session", "ret", "sigma60", "spx_ret", "peer_ret", "peers_n", "large", "explained",
               "sentences", "cited_items", "price_source", "ingested_at"])


def _coverage(ch, sym, key):
    it = Item(id=items.item_id("gdelt", key), kind="coverage", symbols=[sym],
              occurred_at=datetime(2026, 10, 21, 2, 0), title=f"Reports said {sym} was in talks over a supply deal.",
              summary="", source="gdelt", links=[], importance=1, author="model", meta={})
    items.write_items(ch, [it])
    return it.id


def test_premarket_recomputes_only_symbols_with_new_items(ch):
    _market(ch)
    _why_row(ch, "AMD", datetime(2026, 10, 20, 23, 20))     # written before the item landed
    _why_row(ch, "KO", datetime(2100, 1, 1))                # written after it
    cov = _coverage(ch, "AMD", "cov-amd")
    _coverage(ch, "KO", "cov-ko")
    _why_row(ch, "NVDA", datetime(2100, 1, 1))
    _why_row(ch, "QQQ", datetime(2100, 1, 1))
    assert moves.run(ch, PREMARKET_RUN, "premarket") == 1
    rows = _rows(ch)
    assert rows["AMD"]["explained"] == 0 and rows["AMD"]["sentences"] == [] and rows["AMD"]["candidates"] == [cov]
    assert rows["KO"]["sentences"] == [{"text": "old", "cites": []}]


# --- the causality window ---------------------------------------------------------------

def _cov_at(ch, sym, key, at):
    it = Item(id=items.item_id("gdelt", key), kind="coverage", symbols=[sym], occurred_at=at,
              title=f"Reports said {sym} was in talks over a supply deal.", summary="", source="gdelt",
              links=[], importance=1, author="model", meta={})
    items.write_items(ch, [it])
    return it.id


def test_items_after_the_session_close_are_not_causes(ch):
    _market(ch)
    late = _filing(ch, "NVDA", datetime(2026, 10, 20, 20, 5), "acc-late")      # 16:05 ET on the session day
    intra = _filing(ch, "NVDA", datetime(2026, 10, 20, 19, 30), "acc-intra")   # 15:30 ET
    cov = _cov_at(ch, "NVDA", "cov-morning", datetime(2026, 10, 21, 12, 0))    # 08:00 ET next day
    cov_late = _cov_at(ch, "NVDA", "cov-open", datetime(2026, 10, 21, 14, 0))  # 10:00 ET, after the next open
    m = moves.MoveStats("NVDA", TUE, -0.062, 0.01, -0.004, -0.005, 1)
    ids = [f.id for f in moves.candidates(ch, m, datetime(2026, 10, 19, 20, 0), datetime(2026, 10, 21, 15, 0))
           if f.kind != "market"]
    assert intra in ids and cov in ids
    assert late not in ids and cov_late not in ids


def test_coverage_cannot_crowd_out_filings(ch, monkeypatch):
    monkeypatch.setattr(moves, "ITEM_LIMIT", 3)
    _market(ch)
    fid = _filing(ch, "NVDA", datetime(2026, 10, 20, 13, 0))
    for i in range(5):
        _cov_at(ch, "NVDA", f"cov{i}", datetime(2026, 10, 21, 2, i))
    m = moves.MoveStats("NVDA", TUE, -0.062, 0.01, -0.004, -0.005, 1)
    fs = moves.candidates(ch, m, datetime(2026, 10, 19, 20, 0), PREMARKET_RUN)
    assert fid in [f.id for f in fs]


def test_premarket_ignores_a_post_close_8k(ch):
    _market(ch)
    for sym in ("NVDA", "AMD", "KO", "QQQ"):
        _why_row(ch, sym, datetime(2026, 10, 20, 23, 20))
    _filing(ch, "AMD", datetime(2026, 10, 20, 20, 5), "acc-late")              # 16:05 ET, loaded overnight
    assert moves.run(ch, PREMARKET_RUN, "premarket") == 0
    assert _rows(ch)["AMD"]["sentences"] == [{"text": "old", "cites": []}]


def test_premarket_picks_up_an_intraday_8k_loaded_overnight(ch):
    _market(ch)
    for sym in ("NVDA", "AMD", "KO", "QQQ"):
        _why_row(ch, sym, datetime(2026, 10, 20, 23, 20))
    fid = _filing(ch, "AMD", datetime(2026, 10, 20, 19, 30), "acc-intra")      # 15:30 ET
    n = moves.run(ch, PREMARKET_RUN, "premarket")
    assert n == 1 and _rows(ch)["AMD"]["candidates"] == [fid]


def test_premarket_does_not_rewrite_rows_that_list_candidates(ch):
    _market(ch)
    _filing(ch, "NVDA", datetime(2026, 10, 20, 13, 0))
    moves.run(ch, CLOSE_RUN, "close")
    assert _rows(ch)["NVDA"]["candidates"] and _rows(ch)["NVDA"]["sentences"] == []
    assert moves.run(ch, PREMARKET_RUN, "premarket") == 0


def test_a_missing_previous_bar_gives_no_move(ch):
    _market(ch)
    _bars(ch, "GAP", 0.15, sessions=[d for d in _sessions() if d != MON])
    _snapshot(ch, "GAP", 5e12)
    moves.run(ch, CLOSE_RUN, "close")
    assert "GAP" not in _rows(ch)




# --- stats rows without a why, the freshness guard, fund lines ---------------------

def test_an_item_in_the_window_gives_a_stats_row_with_candidates_only(ch):
    _market(ch)
    fid = _filing(ch, "NVDA", datetime(2026, 10, 19, 21, 30))
    moves.run(ch, CLOSE_RUN, "close")
    r = _rows(ch)["NVDA"]
    assert (r["large"], r["explained"], r["sentences"], r["cited"], r["candidates"]) == (1, 0, [], [], [fid])


def test_a_failing_symbol_still_gets_its_stats_row(ch, monkeypatch):
    _market(ch)
    real = moves.candidates

    def boom(ch_, m, *a, **kw):
        if m.symbol == "NVDA":
            raise RuntimeError("down")
        return real(ch_, m, *a, **kw)
    monkeypatch.setattr(moves, "candidates", boom)
    moves.run(ch, CLOSE_RUN, "close")
    assert _rows(ch)["NVDA"]["sentences"] == [] and _rows(ch)["NVDA"]["large"] == 1


def test_no_cause_is_said_only_after_a_filings_poll_past_the_close(ch):
    _market(ch, polled=False)
    moves.run(ch, CLOSE_RUN, "close")
    assert _rows(ch)["KO"]["sentences"] == [] and _rows(ch)["NVDA"]["sentences"] == []
    items.mark(ch, "filings_live", datetime(2026, 10, 20, 19, 50))       # 15:50 ET: before the close
    moves.run(ch, CLOSE_RUN, "close")
    assert _rows(ch)["KO"]["sentences"] == []
    items.mark(ch, "filings_live", AFTER_CLOSE_POLL)
    moves.run(ch, PREMARKET_RUN, "premarket")              # retries the empty rows
    assert _rows(ch)["KO"]["sentences"][0]["text"] == \
        "No filing, release or report in our sources explains Tuesday's 0.2% rise."


def test_premarket_writes_a_missing_fund_line(ch):
    _market(ch)
    moves.run(ch, PREMARKET_RUN, "premarket")
    assert _rows(ch)["QQQ"]["sentences"] == [{"text": "QQQ -2.1% vs S&P 500 -0.4% on Oct 20.", "cites": []}]
    assert moves.run(ch, PREMARKET_RUN, "premarket") == 0     # nothing left to write


def test_candidates_are_oldest_first_across_kinds(ch):
    _market(ch)
    cov = _cov_at(ch, "NVDA", "cov-eve", datetime(2026, 10, 19, 22, 0))        # Monday evening
    fid = _filing(ch, "NVDA", datetime(2026, 10, 20, 13, 0), "acc-morning")    # Tuesday morning
    m = moves.MoveStats("NVDA", TUE, -0.062, 0.01, -0.004, -0.005, 1)
    fs = moves.candidates(ch, m, datetime(2026, 10, 19, 20, 0), CLOSE_RUN)
    assert [f.id for f in fs[:-1]] == [cov, fid] and fs[-1].kind == "market"
    moves.run(ch, CLOSE_RUN, "close")
    assert _rows(ch)["NVDA"]["candidates"] == [cov, fid]


def test_a_job_never_overwrites_text_written_after_it_read_its_priors(ch, monkeypatch):
    _market(ch)
    fid = _filing(ch, "NVDA", datetime(2026, 10, 19, 21, 30))
    real = moves._priors

    def priors_then_a_request_lands(ch_, session, symbols):
        out = real(ch_, session, symbols)
        text = json.dumps([{"text": "NVDA fell 6.2% after it reported quarterly results.", "cites": [fid]}])
        ch_.insert("news_why", [["NVDA", TUE, -0.062, 0.01, -0.004, None, 0, 1, 1, text, [fid], "yahoo", [fid],
                                 "gemini-x", datetime(2026, 10, 20, 23, 16), datetime(2026, 10, 20, 23, 16)]],
                   ["symbol", "session", "ret", "sigma60", "spx_ret", "peer_ret", "peers_n", "large", "explained",
                    "sentences", "cited_items", "price_source", "candidates", "model", "written_at",
                    "ingested_at"])
        return out
    monkeypatch.setattr(moves, "_priors", priors_then_a_request_lands)
    moves.run(ch, CLOSE_RUN, "close")
    assert ch.query("SELECT model, explained FROM news_why FINAL WHERE symbol = 'NVDA'").result_rows == [
        ("gemini-x", 1)]


def test_a_company_on_a_ticker_a_fund_gave_up_is_a_company(ch):
    """SPCX was a SPAC ETF's before it was SpaceX's, and stayed in the fund list."""
    _market(ch)
    _snapshot(ch, "SPCX", 2e12)
    ch.insert("fund_tickers", [["SPCX", "S2", "C2", 2]], ["ticker", "series_id", "class_id", "cik"])
    ch.insert("company_profiles", [["SPCX", 3, "SPACE EXPLORATION TECHNOLOGIES CORP", "7370"],
                                   ["QQQ", 1, "INVESCO QQQ TRUST", "6726"]], ["symbol", "cik", "name", "sic"])
    got = moves._universe(ch, date(2026, 10, 20))
    assert "SPCX" in got and "QQQ" not in got
