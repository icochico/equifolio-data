"""Why it moved: move statistics, the no-cause sentence, model fallbacks, fund lines, movers."""
from __future__ import annotations

import json
from datetime import date, datetime

import pytest

from src.news import moves
from src.news.writer import Fact

TUE = date(2026, 10, 20)
MON = date(2026, 10, 19)
NOW = datetime(2026, 10, 20, 23, 15)


def _stats(ret=-0.062, sigma=0.025, session=TUE, spx=-0.004, peer=None, n=0, symbol="NVDA"):
    return moves.MoveStats(symbol, session, ret, sigma, spx, peer, n)


def _closes(last_ret, n=62, base=100.0):
    return [base] * (n - 1) + [base * (1 + last_ret)]


def _wiggle(n, step=0.01):
    """`n` closes alternating +step/-step returns (population sd = step)."""
    out, c = [100.0], 100.0
    for i in range(n - 1):
        c *= 1 + (step if i % 2 == 0 else -step)
        out.append(c)
    return out


# --- stats ---------------------------------------------------------------------

def test_large_needs_both_thresholds():
    assert _stats(ret=-0.062, sigma=0.025).large           # 2.48 sigma, 6.2%
    assert not _stats(ret=-0.029, sigma=0.010).large       # 2.9 sigma but < 3%
    assert not _stats(ret=-0.05, sigma=0.03).large         # 5% but 1.67 sigma


def test_too_little_history_returns_none():
    assert moves.move_stats("NVDA", TUE, _closes(-0.06, n=60), _closes(-0.004), {}) is None
    assert moves.move_stats("NVDA", TUE, _closes(-0.06, n=61), _closes(-0.004), {}) is None
    assert moves.move_stats("NVDA", TUE, _closes(-0.06, n=62), _closes(-0.004), {}) is not None


def test_prompts_state_the_character_limit():
    assert moves.MAX_CHARS == 220
    assert "under 220 characters" in moves._INSTRUCTIONS
    assert "under 220 characters" in moves._MARKET_INSTRUCTIONS


def test_move_stats_returns_sigma_and_peer_median():
    closes = _wiggle(61) + [_wiggle(61)[-1] * 0.938]
    peers = {"AMD": _closes(-0.05), "AVGO": _closes(-0.06), "INTC": _closes(-0.01)}
    m = moves.move_stats("NVDA", TUE, closes, _closes(-0.004), peers)
    assert m.ret == pytest.approx(-0.062)
    assert m.sigma60 == pytest.approx(0.01)
    assert m.spx_ret == pytest.approx(-0.004)
    assert m.peer_ret == pytest.approx(-0.05) and m.peers_n == 3
    assert m.large
    none = moves.move_stats("NVDA", TUE, closes, _closes(-0.004), {})
    assert none.peer_ret is None and none.peers_n == 0


def test_peer_median_explains_sector_move():
    assert moves.market_explains(_stats(ret=-0.062, peer=-0.05, n=6))
    assert not moves.market_explains(_stats(ret=-0.062, peer=-0.02, n=6))      # under half the move
    assert not moves.market_explains(_stats(ret=-0.062, peer=0.04, n=6))       # other way
    assert moves.market_explains(_stats(ret=-0.04, spx=-0.025))                # no peers: the S&P 500
    assert not moves.market_explains(_stats(ret=-0.04, spx=-0.025, peer=-0.001, n=4))  # peers beat the index


def test_no_cause_sentence_exact():
    assert moves.no_cause_sentence(_stats(session=date(2026, 10, 20), ret=-0.062)) \
        == "No filing, release or report in our sources explains Tuesday's 6.2% drop."
    assert moves.no_cause_sentence(_stats(session=date(2026, 10, 23), ret=0.0451)) \
        == "No filing, release or report in our sources explains Friday's 4.5% rise."


# --- why -----------------------------------------------------------------------

def _market(m):
    return Fact("market", f"{m.symbol} {m.ret * 100:+.1f}% on Tuesday.", {"ret_pct": round(m.ret * 100, 1)}, "market")


def _filing(fid="f1"):
    return Fact(fid, "Item 2.02 Results of Operations: quarterly revenue of $30.0 billion.", {}, "earnings")


def _raise(_prompt):
    raise AssertionError("the model must not be called")


def _reply(*sentences):
    return lambda _p: json.dumps({"sentences": [{"text": t, "cites": c} for t, c in sentences]})


def test_nothing_found_says_so_without_calling_the_model(monkeypatch):
    m = _stats(peer=-0.01, n=5)
    monkeypatch.setattr(moves, "candidates", lambda ch, m, a, b: [_market(m)])
    row = moves.why(None, m, NOW, _raise, None, prev_session=MON)
    assert row["explained"] == 0 and row["large"] == 1
    assert json.loads(row["sentences"]) == [
        {"text": "No filing, release or report in our sources explains Tuesday's 6.2% drop.", "cites": []}]
    assert row["cited_items"] == [] and row["price_source"] == "yahoo"


def test_market_alone_is_written_from_the_market_fact(monkeypatch):
    m = _stats(peer=-0.05, n=6)
    monkeypatch.setattr(moves, "candidates", lambda ch, m, a, b: [_market(m)])
    row = moves.why(None, m, NOW, _reply(("NVDA fell 6.2% on Tuesday as its peers fell.", ["market"])), None,
                    prev_session=MON)
    assert row["explained"] == 1 and row["cited_items"] == []
    assert json.loads(row["sentences"])[0]["text"].startswith("NVDA fell 6.2%")


def test_items_are_written_and_linked(monkeypatch):
    m = _stats()
    monkeypatch.setattr(moves, "candidates", lambda ch, m, a, b: [_filing("f1"), _market(m)])
    row = moves.why(None, m, NOW, _reply(("NVDA fell 6.2% after it reported quarterly results.", ["f1", "market"])),
                    None, prev_session=MON)
    assert row["explained"] == 1 and row["cited_items"] == ["f1"]


def test_model_says_unsupported_gives_the_no_cause_sentence(monkeypatch):
    m = _stats()
    monkeypatch.setattr(moves, "candidates", lambda ch, m, a, b: [_filing("f1"), _market(m)])
    row = moves.why(None, m, NOW, lambda _p: '{"sentences": []}', None, prev_session=MON)
    assert row["explained"] == 0
    assert json.loads(row["sentences"])[0]["text"] == moves.no_cause_sentence(m)


def test_model_unavailable_keeps_prior_or_writes_the_stats_row(monkeypatch):
    m = _stats()
    monkeypatch.setattr(moves, "candidates", lambda ch, m, a, b: [_filing("f1"), _market(m)])
    prior = {"symbol": "NVDA", "session": TUE, "explained": 1, "sentences": "[]"}
    bad = _reply(("NVDA fell 9.9% after results.", ["f1"]))     # number not in the facts: rejected
    for complete in (None, bad):
        assert moves.why(None, m, NOW, complete, prior, prev_session=MON) is prior
        row = moves.why(None, m, NOW, complete, None, prev_session=MON)
        assert (row["explained"], json.loads(row["sentences"]), row["large"]) == (0, [], 1)
        assert row["ret"] == -0.062 and row["sigma60"] == 0.025


def test_no_cause_sentence_waits_for_a_fresh_filings_poll(monkeypatch):
    m = _stats()
    monkeypatch.setattr(moves, "candidates", lambda ch, m, a, b: [_market(m)])
    stale = moves.why(None, m, NOW, None, None, prev_session=MON, fresh=False)
    assert json.loads(stale["sentences"]) == [] and stale["explained"] == 0
    row = moves.why(None, m, NOW, None, None, prev_session=MON, fresh=True)
    assert json.loads(row["sentences"])[0]["text"] == moves.no_cause_sentence(m)
    unsupported = moves.why(None, m, NOW, lambda _p: '{"sentences": []}', None, prev_session=MON, fresh=False)
    assert json.loads(unsupported["sentences"]) == []


# --- fund lines and movers ---------------------------------------------------------

def test_fund_line_exact():
    assert moves.fund_line("QQQ", date(2026, 10, 20), _closes(-0.021), _closes(-0.004)) \
        == "QQQ -2.1% vs S&P 500 -0.4% on Oct 20."
    assert moves.fund_line("SPY", date(2026, 10, 2), _closes(0.0123), _closes(-0.0001)) \
        == "SPY +1.2% vs S&P 500 +0.0% on Oct 2."


def test_movers_top_five_each_way():
    rets = [0.09, 0.07, 0.05, 0.03, 0.02, 0.01, -0.01, -0.02, -0.04, -0.06, -0.08, -0.10, 0.0]
    stats = [_stats(ret=r, symbol=f"S{i}") for i, r in enumerate(rets)]
    up, down = moves.movers(stats)
    assert [s.ret for s in up] == [0.09, 0.07, 0.05, 0.03, 0.02]
    assert [s.ret for s in down] == [-0.10, -0.08, -0.06, -0.04, -0.02]
    up, down = moves.movers([_stats(ret=-0.01), _stats(ret=-0.03)], n=5)
    assert up == [] and [s.ret for s in down] == [-0.03, -0.01]
