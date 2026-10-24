"""Why it moved: the explanation of a stock's last session, the biggest movers and fund lines.

A move is large when it is at least SIGMA_MULT times the stock's 60-session standard deviation
and at least MIN_ABS_RET. The explanation may rest only on the stock's own items since the
previous close (8-Ks, earnings, GDELT coverage), on macro releases that day when the market moved
too, and on our own comparison with the S&P 500 and the stock's business peers. No job calls a model.
With items in the window the row lists them as `candidates` and has no sentences: the text is written
on request (`why_task`) and a row with `model` set is never overwritten by a job. With none, and the
market explaining the move, the row carries one templated line (`peer_line`). With neither it says so
plainly, but only once the live filings poll has completed a read after the session's close (`fresh`):
before that an 8-K may simply not have reached us. Every target gets its stats row. Prices are the vendor's daily
closes (eod_bars), so every row records PRICE_SOURCE and stays internal until resellable prices land.
"""
from __future__ import annotations

import json
import logging
import statistics
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from src.news import filings, items
from src.news.items import Item
from src.news.writer import Fact

_log = logging.getLogger(__name__)

MIN_SESSIONS = 62          # 61 returns: the session's and the 60 before it
SIGMA_MULT = 2.0
MIN_ABS_RET = 0.03
MACRO_SPX_MIN = 0.01
PRICE_SOURCE = "yahoo"

INDEX = "^GSPC"
UNIVERSE = 500
TOP_MOVERS = 5
MAX_PEERS = 10
HISTORY_SESSIONS = 70        # >= MIN_SESSIONS
SNAPSHOT_DAYS = 30           # a market_snapshot row older than this does not place a symbol in the 500
MAX_SENTENCES = 2
MAX_CHARS = 220
ITEM_LIMIT = 20
BATCH = 200
MARKET_FACT = "market"
HARD_KINDS = ("filing", "earnings")

_ET = ZoneInfo("America/New_York")
_OPEN, _CLOSE = time(9, 30), time(16, 0)
_COLUMNS = ("symbol", "session", "ret", "sigma60", "spx_ret", "peer_ret", "peers_n", "large", "explained",
            "sentences", "cited_items", "price_source", "candidates", "model", "written_at")

_INSTRUCTIONS = (
    "Explain in 1 or 2 short sentences (each under " + str(MAX_CHARS) + " characters) why {subject}, using only the facts "
    "below. Cite the id of every fact a sentence rests on. You may say the stock moved after, because of "
    "or following a filing, an earnings release or a macro release only in a sentence that cites that "
    "fact. A coverage fact is a report, not a fact: write \"reports said\" and never say it caused the "
    "move. The market fact compares the stock with the S&P 500 and its business peers: use it without "
    "causal words (for example \"as its peers fell 5.0%\"). Use each number exactly as written in the fact "
    "you cite. Do not speculate or predict. If no fact plausibly explains the move, return no sentences.")


# --- statistics ------------------------------------------------------------------

@dataclass
class MoveStats:
    symbol: str
    session: date
    ret: float
    sigma60: float
    spx_ret: float
    peer_ret: float | None
    peers_n: int

    @property
    def large(self) -> bool:
        return abs(self.ret) >= MIN_ABS_RET and abs(self.ret) >= SIGMA_MULT * self.sigma60


def _ret(closes: list[float]) -> float | None:
    if len(closes) < 2 or not closes[-2] or closes[-2] <= 0:
        return None
    return closes[-1] / closes[-2] - 1


def move_stats(symbol: str, session: date, closes: list[float], spx: list[float],
               peers: dict[str, list[float]]) -> MoveStats | None:
    """Stats for the session that ends each list. `peers` holds only peers with a bar on the session.
    None with fewer than MIN_SESSIONS closes."""
    if len(closes) < MIN_SESSIONS:
        return None
    window = closes[-MIN_SESSIONS:]
    if any(c is None or c <= 0 for c in window):
        return None
    rets = [b / a - 1 for a, b in zip(window, window[1:])]
    spx_ret = _ret(spx)
    if spx_ret is None:
        return None
    peer_rets = [r for r in (_ret(cl) for cl in peers.values()) if r is not None]
    return MoveStats(symbol, session, rets[-1], statistics.pstdev(rets[:-1][-60:]), spx_ret,
                     statistics.median(peer_rets) if peer_rets else None, len(peer_rets))


def market_explains(m: MoveStats) -> bool:
    """The peer median (the S&P 500 without peers) moved the same way, by at least half as much."""
    ref = m.peer_ret if m.peer_ret is not None else m.spx_ret
    return ref * m.ret > 0 and abs(ref) >= abs(m.ret) / 2


def movers(stats: list[MoveStats], n: int = TOP_MOVERS) -> tuple[list[MoveStats], list[MoveStats]]:
    """The top `n` gainers (biggest rise first) and losers (biggest drop first)."""
    up = sorted((s for s in stats if s.ret > 0), key=lambda s: -s.ret)[:n]
    down = sorted((s for s in stats if s.ret < 0), key=lambda s: s.ret)[:n]
    return up, down


# --- wording ---------------------------------------------------------------------

def _pct(r: float) -> str:
    v = round(r * 100, 1)
    return f"{v if v else 0.0:+.1f}%"


def _md(d: date) -> str:
    return f"{d.strftime('%b')} {d.day}"


def no_cause_sentence(m: MoveStats) -> str:
    return (f"No filing, release or report in our sources explains {m.session.strftime('%A')}'s "
            f"{abs(m.ret) * 100:.1f}% {'rise' if m.ret > 0 else 'drop'}.")


def peer_line(m: MoveStats) -> str:
    """The templated line for a move the market explains: our own numbers, no causal words."""
    def verb(r: float) -> str:
        return "rose" if r > 0 else "fell"

    def mag(r: float) -> str:
        return f"{abs(round(r * 100, 1)):.1f}%"
    spx = f"the S&P 500 {verb(m.spx_ret)} {mag(m.spx_ret)}"
    if m.peer_ret is None:
        return f"Moved {_pct(m.ret)} as {spx}."
    return (f"Moved {_pct(m.ret)} as the median of its {m.peers_n} business peers "
            f"{verb(m.peer_ret)} {mag(m.peer_ret)}; {spx}.")


def fund_line(symbol: str, session: date, closes: list[float], spx: list[float]) -> str:
    return f"{symbol} {_pct(_ret(closes))} vs S&P 500 {_pct(_ret(spx))} on {_md(session)}."


# --- times -----------------------------------------------------------------------

def _utc(d: date, t: time) -> datetime:
    """Naive UTC for an Eastern wall-clock time."""
    return datetime.combine(d, t, tzinfo=_ET).astimezone(timezone.utc).replace(tzinfo=None)


def _et(now: datetime) -> datetime:
    return (now if now.tzinfo else now.replace(tzinfo=timezone.utc)).astimezone(_ET)


def _naive(now: datetime) -> datetime:
    return now.astimezone(timezone.utc).replace(tzinfo=None) if now.tzinfo else now


def last_session(ch, now: datetime) -> date | None:
    """The last completed ^GSPC session on or before today in New York."""
    et = _et(now)
    rows = ch.query("SELECT DISTINCT dt FROM eod_bars FINAL WHERE symbol = {s:String} AND dt <= {d:Date} "
                    "ORDER BY dt DESC LIMIT 2", parameters={"s": INDEX, "d": et.date()}).result_rows
    days = [_d(r[0]) for r in rows]
    if days and days[0] == et.date() and et.time() < _CLOSE:
        days = days[1:]
    return days[0] if days else None


def _sessions(ch, session: date, n: int) -> list[date]:
    """The last `n` ^GSPC sessions up to and including `session`, oldest first."""
    rows = ch.query("SELECT DISTINCT dt FROM eod_bars FINAL WHERE symbol = {s:String} AND dt <= {d:Date} "
                    "ORDER BY dt DESC LIMIT {n:UInt32}", parameters={"s": INDEX, "d": session, "n": n}).result_rows
    return sorted(_d(r[0]) for r in rows)


def _prev_session(ch, session: date) -> date:
    days = _sessions(ch, session, 2)
    if len(days) == 2 and days[-1] == session:
        return days[0]
    d = session - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def _d(v) -> date:
    return v.date() if isinstance(v, datetime) else v


# --- facts -----------------------------------------------------------------------

def _next_weekday(d: date) -> date:
    d += timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def windows(session: date, prev_close_at: datetime, until: datetime) -> tuple[datetime, datetime, datetime]:
    """(since, hard_until, coverage_until). Filings, earnings and macro releases can only explain the
    session if they came before its 16:00 ET close; coverage (always hedged) may run to the next
    weekday's 09:30 ET open. Neither runs past `until`."""
    until = _naive(until)
    return (prev_close_at, min(_utc(session, _CLOSE), until),
            min(_utc(_next_weekday(session), _OPEN), until))


def _numeric(figs) -> dict[str, float]:
    return {k: float(v) for k, v in (figs or {}).items()
            if isinstance(v, (int, float)) and not isinstance(v, bool)}


def market_fact(m: MoveStats) -> Fact:
    text = (f"{m.symbol} closed {_pct(m.ret)} on {m.session.strftime('%A')} {_md(m.session)}; "
            f"the S&P 500 {_pct(m.spx_ret)}")
    figures = {"ret_pct": round(m.ret * 100, 1), "spx_pct": round(m.spx_ret * 100, 1)}
    if m.peer_ret is not None:
        text += f"; the median of its {m.peers_n} business peers {_pct(m.peer_ret)}"
        figures["peer_pct"] = round(m.peer_ret * 100, 1)
    return Fact(MARKET_FACT, text + ".", figures, "market")


def candidates(ch, m: MoveStats, prev_close_at: datetime, until: datetime) -> list[Fact]:
    """The stock's filing and earnings items from the previous close to the session's close, its
    coverage items to the next open, that session's released macro items when the S&P 500 moved at
    least MACRO_SPX_MIN, all oldest first by time then id, and the market fact last. Each kind has its own ITEM_LIMIT, so late coverage
    cannot crowd out a filing. Nothing runs past `until`."""
    since, hard, cov_until = windows(m.session, prev_close_at, until)
    found: list[tuple[Item, Fact]] = []
    for it in items.read_items(ch, symbol=m.symbol, kinds=HARD_KINDS, since=since, until=hard, limit=ITEM_LIMIT):
        text = it.title.rstrip(". ")
        if it.summary:
            text += ". " + it.summary.rstrip(". ")
        found.append((it, Fact(it.id, text + ".", {}, it.kind)))
    for it in items.read_items(ch, symbol=m.symbol, kinds=("coverage",), since=since, until=cov_until,
                               limit=ITEM_LIMIT):
        found.append((it, Fact(it.id, it.title, {}, "coverage")))
    if abs(m.spx_ret) >= MACRO_SPX_MIN:
        for it in items.read_items(ch, kinds=("macro",), since=since, until=hard, limit=ITEM_LIMIT):
            if it.meta.get("status") == "released":
                found.append((it, Fact(it.id, it.title, _numeric(it.meta.get("figures")), "macro")))
    found.sort(key=lambda p: (p[0].occurred_at, p[0].id))       # oldest first
    out = [f for _, f in found]
    out.append(market_fact(m))
    return out


# --- why -------------------------------------------------------------------------

def _row(m: MoveStats, explained: bool, sentences: list[dict], cited: list[str],
         cands: list[str] | None = None) -> dict:
    return {"symbol": m.symbol, "session": m.session, "ret": float(m.ret), "sigma60": float(m.sigma60),
            "spx_ret": float(m.spx_ret), "peer_ret": None if m.peer_ret is None else float(m.peer_ret),
            "peers_n": int(m.peers_n), "large": int(m.large), "explained": int(explained),
            "sentences": json.dumps(sentences), "cited_items": cited, "price_source": PRICE_SOURCE,
            "candidates": cands or [], "model": "", "written_at": None}


def _unwritten(m: MoveStats, prior: dict | None) -> dict:
    """`prior` when there is one, else the stats row with no sentences (no why is served for it)."""
    return prior if prior is not None else _row(m, False, [], [])


def _no_cause(m: MoveStats, fresh: bool, prior: dict | None) -> dict:
    if not fresh:
        return _unwritten(m, prior)
    return _row(m, False, [{"text": no_cause_sentence(m), "cites": []}], [])


def fresh_for(ch, session: date) -> bool:
    """The live filings poll completed a read after the session's 16:00 ET close (news_marks)."""
    at = items.last_mark(ch, filings.LIVE_MARK)
    return at is not None and at >= _utc(session, _CLOSE)


def _item_facts(ch, m: MoveStats, now: datetime, prev_session: date | None) -> tuple[list[Fact], list[Fact]]:
    """(every candidate fact, those other than the market fact), oldest first."""
    prev = prev_session or _prev_session(ch, m.session)
    facts = candidates(ch, m, _utc(prev, _CLOSE), _naive(now))
    return facts, [f for f in facts if f.kind != MARKET_FACT]


def why(ch, m: MoveStats, now: datetime, prior: dict | None, *,
        prev_session: date | None = None, fresh: bool = True) -> dict:
    """The news_why row for `m`, written without a model: the items in the window as candidates (no
    text), else the templated peer line when the market explains the move, else the no-cause sentence
    (which needs `fresh`, see `fresh_for`). A `prior` holding model-written text is returned as is."""
    if prior is not None and prior.get("model"):
        return prior
    _, item_facts = _item_facts(ch, m, now, prev_session)
    if item_facts:
        return _row(m, False, [], [], [f.id for f in item_facts])
    if market_explains(m):
        return _row(m, True, [{"text": peer_line(m), "cites": [MARKET_FACT]}], [])
    return _no_cause(m, fresh, prior)


def why_task(ch, m: MoveStats, now: datetime, prev_session: date | None) -> tuple[str, list[Fact], int] | None:
    """(instructions, facts, max_sentences) for the on-request why of `m`; None without item facts."""
    facts, item_facts = _item_facts(ch, m, now, prev_session)
    if not item_facts:
        return None
    subject = f"{m.symbol} moved {_pct(m.ret)} on {m.session.strftime('%A')} {_md(m.session)}"
    return _INSTRUCTIONS.format(subject=subject), facts, MAX_SENTENCES


# --- store -----------------------------------------------------------------------

def _universe(ch, session: date) -> list[str]:
    """The UNIVERSE largest companies by their latest market cap: no funds, no indexes."""
    rows = ch.query(
        "SELECT symbol, argMax(market_cap, as_of) AS mc FROM market_snapshot FINAL "
        "WHERE as_of >= {since:Date} AND as_of <= {d:Date} AND market_cap IS NOT NULL "
        "AND NOT startsWith(symbol, '^') AND symbol NOT IN (SELECT ticker FROM fund_tickers) "
        "GROUP BY symbol ORDER BY mc DESC, symbol LIMIT {n:UInt32}",
        parameters={"since": session - timedelta(days=SNAPSHOT_DAYS), "d": session, "n": UNIVERSE}).result_rows
    return [r[0] for r in rows]


def _peers(ch, symbols: list[str]) -> dict[str, list[str]]:
    """Each symbol's MAX_PEERS most similar business peers from the newest build."""
    if not symbols:
        return {}
    rows = ch.query(
        "SELECT symbol, peer FROM business_peers FINAL WHERE symbol IN {s:Array(String)} "
        "AND computed_at = (SELECT max(computed_at) FROM business_peers) "
        "ORDER BY symbol, similarity DESC, peer LIMIT {n:UInt32} BY symbol",
        parameters={"s": symbols, "n": MAX_PEERS}).result_rows
    out: dict[str, list[str]] = {}
    for sym, peer in rows:
        out.setdefault(sym, []).append(peer)
    return out


def _bars(ch, symbols: list[str] | None, since: date, until: date) -> dict[str, list[tuple[date, float]]]:
    """{symbol: [(dt, adj_close)] oldest first} in one query; `symbols` None means every fund."""
    who = ("symbol IN (SELECT ticker FROM fund_tickers)" if symbols is None
           else "symbol IN {s:Array(String)}")
    rows = ch.query(
        f"SELECT symbol, dt, adj_close FROM eod_bars FINAL WHERE {who} "
        "AND dt >= {a:Date} AND dt <= {b:Date} ORDER BY symbol, dt",
        parameters={"s": symbols or [], "a": since, "b": until}).result_rows
    out: dict[str, list[tuple[date, float]]] = {}
    for sym, dt, c in rows:
        out.setdefault(sym, []).append((_d(dt), float(c)))
    return out


def _on(series: list[tuple[date, float]] | None, session: date, prev: date) -> list[float] | None:
    """The closes up to the session, when the series has bars on the session and on the previous
    session (a missing bar must not turn into a multi-day return)."""
    if not series or len(series) < 2 or series[-1][0] != session or series[-2][0] != prev:
        return None
    return [c for _, c in series]


def _priors(ch, session: date, symbols: list[str]) -> dict[str, dict]:
    if not symbols:
        return {}
    rows = ch.query(
        f"SELECT {', '.join(_COLUMNS)}, ingested_at FROM news_why FINAL "
        "WHERE session = {d:Date} AND symbol IN {s:Array(String)}",
        parameters={"d": session, "s": symbols}).result_rows
    return {r[0]: dict(zip((*_COLUMNS, "ingested_at"), r)) for r in rows}


def _drop_written(ch, rows: list[dict]) -> list[dict]:
    """Without the rows whose stored version now holds model-written text (an on-request write may have
    landed since the priors were read): a job never replaces written text."""
    if not rows:
        return rows
    written = {(r[0], _d(r[1])) for r in ch.query(
        "SELECT symbol, session FROM news_why FINAL WHERE model != '' AND session IN {d:Array(Date)} "
        "AND symbol IN {s:Array(String)}",
        parameters={"d": sorted({r["session"] for r in rows}), "s": sorted({r["symbol"] for r in rows})}
    ).result_rows}
    return [r for r in rows if (r["symbol"], _d(r["session"])) not in written]


def _write(ch, rows: list[dict]) -> int:
    rows = _drop_written(ch, rows)
    for i in range(0, len(rows), BATCH):
        ch.insert("news_why", [[r[c] for c in _COLUMNS] for r in rows[i:i + BATCH]], column_names=list(_COLUMNS))
    return len(rows)


def _stats_from_row(r: dict) -> MoveStats:
    peer = r.get("peer_ret")
    return MoveStats(r["symbol"], _d(r["session"]), float(r["ret"]), float(r["sigma60"]), float(r["spx_ret"]),
                     None if peer is None else float(peer), int(r["peers_n"]))


def _whys(ch, targets: list[MoveStats], now: datetime, priors: dict[str, dict], prev: date) -> list[dict]:
    out: list[dict] = []
    failed = 0
    fresh = fresh_for(ch, targets[0].session) if targets else False
    if targets and not fresh:
        _log.warning("why: no completed filings poll since the %s close; unexplained moves stay unwritten",
                     targets[0].session)
    for m in targets:
        prior = priors.get(m.symbol)
        try:
            row = why(ch, m, now, prior, prev_session=prev, fresh=fresh)
        except Exception as exc:  # noqa: BLE001 - one symbol must not stop the run
            _log.warning("why: %s failed: %s", m.symbol, type(exc).__name__)
            failed += 1
            row = _unwritten(m, prior)
        if row is not prior:
            out.append(row)
    if failed:
        _log.warning("why: %d symbols failed", failed)
    return out


def _universe_moves(ch, session: date) -> tuple[date, list[float], list[MoveStats], list[MoveStats]] | None:
    """(previous session, ^GSPC closes, stats for the 500, the targets: large movers and top movers),
    from one batched bar read; None without index history."""
    days = _sessions(ch, session, HISTORY_SESSIONS)
    if len(days) < 2:
        return None
    prev = days[-2]
    universe = _universe(ch, session)
    peers = _peers(ch, universe)
    wanted = sorted({INDEX, *universe, *(p for ps in peers.values() for p in ps)})
    bars = _bars(ch, wanted, days[0], session)
    spx = _on(bars.get(INDEX), session, prev)
    if spx is None:
        return None
    stats: list[MoveStats] = []
    for sym in universe:
        closes = _on(bars.get(sym), session, prev)
        if closes is None:
            continue
        peer_closes = {p: cl for p in peers.get(sym, []) if p != sym
                       and (cl := _on(bars.get(p), session, prev)) is not None}
        m = move_stats(sym, session, closes, spx, peer_closes)
        if m is not None:
            stats.append(m)
    up, down = movers(stats)
    picked = {m.symbol for m in stats if m.large} | {m.symbol for m in up + down}
    return prev, spx, stats, [m for m in stats if m.symbol in picked]


def _close(ch, now: datetime, session: date) -> int:
    got = _universe_moves(ch, session)
    if got is None:
        return 0
    prev, spx, stats, targets = got
    rows = _whys(ch, targets, now, _priors(ch, session, sorted(m.symbol for m in targets)), prev)

    rows += _fund_rows(ch, session, prev, spx)
    n = _write(ch, rows)
    _log.info("why: session %s, %d stocks with stats, %d whys asked, %d rows written",
              session, len(stats), len(targets), n)
    return n


def _fund_rows(ch, session: date, prev: date, spx: list[float], skip: set[str] = frozenset()) -> list[dict]:
    """A line per fund with bars on the session and the one before, except those in `skip`."""
    spx_ret = _ret(spx)
    out = []
    for sym, series in sorted(_bars(ch, None, prev, session).items()):
        closes = _on(series, session, prev)
        if sym in skip or closes is None:
            continue
        line = fund_line(sym, session, closes, spx)
        out.append({"symbol": sym, "session": session, "ret": _ret(closes), "sigma60": 0.0, "spx_ret": spx_ret,
                    "peer_ret": None, "peers_n": 0, "large": 0, "explained": 0,
                    "sentences": json.dumps([{"text": line, "cites": []}]), "cited_items": [],
                    "price_source": PRICE_SOURCE, "candidates": [], "model": "", "written_at": None})
    return out


def _premarket(ch, now: datetime, session: date) -> int:
    """Recompute the rows a new in-window item reached since they were written and the rows with no
    sentences and no candidates (the filings poll had not yet read past the close), write the session's targets that have no row, and any missing fund line."""
    prev = _prev_session(ch, session)
    rows = ch.query(
        f"SELECT {', '.join(_COLUMNS)}, ingested_at FROM news_why FINAL WHERE session = {{d:Date}} "
        "AND symbol NOT IN (SELECT ticker FROM fund_tickers)", parameters={"d": session}).result_rows
    stored = {r[0]: dict(zip((*_COLUMNS, "ingested_at"), r)) for r in rows}
    due: list[str] = []
    if stored:
        since, hard, cov_until = windows(session, _utc(prev, _CLOSE), now)
        fresh = {r[0]: r[1] for r in ch.query(
            "SELECT sym, max(ingested_at) FROM news_items FINAL ARRAY JOIN symbols AS sym "
            "WHERE sym IN {s:Array(String)} AND occurred_at >= {a:DateTime} AND ("
            "(kind IN {k:Array(String)} AND occurred_at < {h:DateTime}) "
            "OR (kind = 'coverage' AND occurred_at < {c:DateTime})) GROUP BY sym",
            parameters={"k": list(HARD_KINDS), "a": since, "h": hard, "c": cov_until,
                        "s": sorted(stored)}).result_rows}
        due = sorted(s for s, at in fresh.items() if at > stored[s]["ingested_at"])
    empty = [s for s, r in stored.items() if not json.loads(r["sentences"] or "[]") and not r["candidates"]]
    due = sorted({*due, *empty})
    targets = [_stats_from_row(stored[s]) for s in due]
    got = _universe_moves(ch, session)
    missing = [m for m in got[3] if m.symbol not in stored] if got else []
    rows = _whys(ch, targets + missing, now, stored, prev)
    if got:
        have = {r[0] for r in ch.query(
            "SELECT symbol FROM news_why FINAL WHERE session = {d:Date} "
            "AND symbol IN (SELECT ticker FROM fund_tickers)", parameters={"d": session}).result_rows}
        rows += _fund_rows(ch, session, got[0], got[1], skip=have)
    n = _write(ch, rows)
    _log.info("why premarket: session %s, %d symbols with new items, %d movers without a row, %d rows written",
              session, len(due), len(missing), n)
    return n


def run(ch, now: datetime, mode: str) -> int:
    """Write the news_why rows for the last completed session, without a model. `mode` "close": the
    large movers and the top movers among the 500 largest companies, and a line per fund; "premarket":
    the symbols with a new item in the window since their row was written, and the movers that have
    no row."""
    if mode not in ("close", "premarket"):
        raise ValueError(f"unknown mode {mode!r}")
    session = last_session(ch, now)
    if session is None:
        _log.warning("why: no %s session on or before %s", INDEX, now)
        return 0
    return _close(ch, now, session) if mode == "close" else _premarket(ch, now, session)
