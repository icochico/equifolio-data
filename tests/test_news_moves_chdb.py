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
    for f in ("001_core.sql", "008_etf_holdings.sql", "022_business_peers.sql", "023_business_peers_misfit.sql",
              "034_market_snapshot.sql", "035_market_snapshot_split_factor.sql",
              "036_market_snapshot_book_lens.sql", "045_news.sql", "047_news_marks.sql"):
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
    rows = ch.query("SELECT symbol, large, explained, sentences, cited_items, price_source, peers_n "
                    "FROM news_why FINAL ORDER BY symbol").result_rows
    return {r[0]: {"large": r[1], "explained": r[2], "sentences": json.loads(r[3]), "cited": r[4],
                   "price_source": r[5], "peers_n": r[6]} for r in rows}


def _model(fid, text):
    def complete(prompt):
        if fid in prompt:
            return json.dumps({"sentences": [{"text": text, "cites": [fid, "market"]}]})
        return '{"sentences": []}'
    return complete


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

def test_8k_night_before_is_explained_and_linked(ch):
    _market(ch)
    fid = _filing(ch, "NVDA", datetime(2026, 10, 19, 21, 30))
    n = moves.run(ch, CLOSE_RUN, "close",
                  complete=_model(fid, "NVDA fell 6.2% on Tuesday after it reported quarterly results."))
    rows = _rows(ch)
    assert rows["NVDA"]["large"] == 1 and rows["NVDA"]["explained"] == 1
    assert rows["NVDA"]["cited"] == [fid] and rows["NVDA"]["peers_n"] == 2
    assert rows["NVDA"]["sentences"][0]["cites"] == [fid, "market"]
    # top movers that are not large still get a row; nothing explains them
    assert rows["AMD"]["large"] == 0 and rows["AMD"]["explained"] == 0
    assert rows["KO"]["sentences"][0]["text"] == \
        "No filing, release or report in our sources explains Tuesday's 0.2% rise."
    # the fund gets its line, never a why; the index gets nothing
    assert rows["QQQ"] == {"large": 0, "explained": 0, "cited": [], "price_source": "yahoo", "peers_n": 0,
                           "sentences": [{"text": "QQQ -2.1% vs S&P 500 -0.4% on Oct 20.", "cites": []}]}
    assert "^GSPC" not in rows
    assert n == 4


def test_rerun_same_session_one_row(ch):
    _market(ch)
    fid = _filing(ch, "NVDA", datetime(2026, 10, 19, 21, 30))
    complete = _model(fid, "NVDA fell 6.2% after it reported quarterly results.")
    moves.run(ch, CLOSE_RUN, "close", complete=complete)
    moves.run(ch, CLOSE_RUN, "close", complete=complete)
    assert ch.query("SELECT count() FROM news_why FINAL WHERE symbol = 'NVDA'").result_rows[0][0] == 1
    assert ch.query("SELECT count() FROM news_why FINAL WHERE symbol = 'QQQ'").result_rows[0][0] == 1


def test_rows_record_price_source(ch):
    _market(ch)
    moves.run(ch, CLOSE_RUN, "close", complete=None)
    rows = _rows(ch)
    assert rows and {r["price_source"] for r in rows.values()} == {"yahoo"}
    # no model: the unexplained rows are still written, nothing pretends to explain
    assert rows["NVDA"]["explained"] == 0


def test_close_run_before_the_bell_uses_the_previous_session(ch):
    _market(ch)
    _bars(ch, "^GSPC", 0.0, step=0.005, sessions=_sessions(70, last=date(2026, 10, 21)))
    assert moves.last_session(ch, datetime(2026, 10, 21, 15, 0)) == TUE      # 11:00 ET Wednesday
    assert moves.last_session(ch, datetime(2026, 10, 21, 21, 0)) == date(2026, 10, 21)


def test_model_unavailable_keeps_the_prior_row(ch):
    _market(ch)
    fid = _filing(ch, "NVDA", datetime(2026, 10, 19, 21, 30))
    moves.run(ch, CLOSE_RUN, "close", complete=_model(fid, "NVDA fell 6.2% after it reported quarterly results."))
    moves.run(ch, CLOSE_RUN, "close", complete=None)
    assert _rows(ch)["NVDA"]["cited"] == [fid]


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
    ko = _coverage(ch, "KO", "cov-ko")

    def complete(prompt):
        assert ko not in prompt
        return json.dumps({"sentences": [{"text": "Reports said AMD was in talks over a chip supply deal.",
                                          "cites": [cov]}]})
    _why_row(ch, "NVDA", datetime(2100, 1, 1))
    _why_row(ch, "QQQ", datetime(2100, 1, 1))
    assert moves.run(ch, PREMARKET_RUN, "premarket", complete=complete) == 1
    rows = _rows(ch)
    assert rows["AMD"]["explained"] == 1 and rows["AMD"]["cited"] == [cov]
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
    calls = []
    assert moves.run(ch, PREMARKET_RUN, "premarket", complete=lambda p: calls.append(p) or "{}") == 0
    assert calls == []
    assert _rows(ch)["AMD"]["sentences"] == [{"text": "old", "cites": []}]


def test_premarket_picks_up_an_intraday_8k_loaded_overnight(ch):
    _market(ch)
    for sym in ("NVDA", "AMD", "KO", "QQQ"):
        _why_row(ch, sym, datetime(2026, 10, 20, 23, 20))
    fid = _filing(ch, "AMD", datetime(2026, 10, 20, 19, 30), "acc-intra")      # 15:30 ET
    n = moves.run(ch, PREMARKET_RUN, "premarket",
                  complete=_model(fid, "AMD fell 0.5% after it reported quarterly results."))
    assert n == 1 and _rows(ch)["AMD"]["cited"] == [fid]


def test_premarket_retries_movers_the_close_run_could_not_write(ch):
    _market(ch)
    fid = _filing(ch, "NVDA", datetime(2026, 10, 20, 13, 0))
    complete = _model(fid, "NVDA fell 6.2% after it reported quarterly results.")
    moves.run(ch, CLOSE_RUN, "close", complete=None)
    assert _rows(ch)["NVDA"]["sentences"] == [] and _rows(ch)["NVDA"]["explained"] == 0   # stats only
    assert moves.run(ch, PREMARKET_RUN, "premarket", complete=complete) >= 1
    assert _rows(ch)["NVDA"]["explained"] == 1 and _rows(ch)["NVDA"]["cited"] == [fid]


def test_a_missing_previous_bar_gives_no_move(ch):
    _market(ch)
    _bars(ch, "GAP", 0.15, sessions=[d for d in _sessions() if d != MON])
    _snapshot(ch, "GAP", 5e12)
    moves.run(ch, CLOSE_RUN, "close", complete=None)
    assert "GAP" not in _rows(ch)




# --- stats rows without a why, the freshness guard, fund lines ---------------------

def test_a_rejected_model_still_writes_the_stats_row(ch):
    _market(ch)
    _filing(ch, "NVDA", datetime(2026, 10, 19, 21, 30))
    moves.run(ch, CLOSE_RUN, "close", complete=lambda p: "not json")
    r = _rows(ch)["NVDA"]
    assert (r["large"], r["explained"], r["sentences"], r["cited"]) == (1, 0, [], [])


def test_a_failing_symbol_still_gets_its_stats_row(ch, monkeypatch):
    _market(ch)
    real = moves.candidates

    def boom(ch_, m, *a, **kw):
        if m.symbol == "NVDA":
            raise RuntimeError("down")
        return real(ch_, m, *a, **kw)
    monkeypatch.setattr(moves, "candidates", boom)
    moves.run(ch, CLOSE_RUN, "close", complete=None)
    assert _rows(ch)["NVDA"]["sentences"] == [] and _rows(ch)["NVDA"]["large"] == 1


def test_no_cause_is_said_only_after_a_filings_poll_past_the_close(ch):
    _market(ch, polled=False)
    moves.run(ch, CLOSE_RUN, "close", complete=None)
    assert _rows(ch)["KO"]["sentences"] == [] and _rows(ch)["NVDA"]["sentences"] == []
    items.mark(ch, "filings_live", datetime(2026, 10, 20, 19, 50))       # 15:50 ET: before the close
    moves.run(ch, CLOSE_RUN, "close", complete=None)
    assert _rows(ch)["KO"]["sentences"] == []
    items.mark(ch, "filings_live", AFTER_CLOSE_POLL)
    moves.run(ch, PREMARKET_RUN, "premarket", complete=None)              # retries the empty rows
    assert _rows(ch)["KO"]["sentences"][0]["text"] == \
        "No filing, release or report in our sources explains Tuesday's 0.2% rise."


def test_premarket_writes_a_missing_fund_line(ch):
    _market(ch)
    moves.run(ch, PREMARKET_RUN, "premarket", complete=None)
    assert _rows(ch)["QQQ"]["sentences"] == [{"text": "QQQ -2.1% vs S&P 500 -0.4% on Oct 20.", "cites": []}]
    assert moves.run(ch, PREMARKET_RUN, "premarket", complete=None) == 0     # nothing left to write
