"""On-request model text: prepare a task's prompt, then check and store the app's reply.

No job calls a model. When a user asks, the app calls `prepare(task, subject)` and gets either the
text already stored for the subject or a prompt plus a fingerprint of the facts behind it. It sends
the prompt to its model and hands the reply to `accept`, which rebuilds the facts: changed facts
make the reply `Stale`, a reply failing the writer's checks is logged in news_rejections and
`Rejected`, and a pass is stored with the model's name and when it was written. One text per
subject is shown to everyone, so a text another accept stored first wins and is returned.

The tasks and their subjects:
- `filing_summary`: a news_items id from the SEC; the one-liner under the 8-K.
- `earnings_comment`: a symbol; its latest reported quarter (`earnings_comment.task_for`).
- `why`: a symbol; its large move in the market's latest session (news_why).
"""
from __future__ import annotations

import dataclasses
import json
from dataclasses import dataclass, field
from collections.abc import Callable
from datetime import date, datetime

from src.db.funds import FUND_TICKERS_SQL
from src.news import earnings_comment, filings, items, moves, writer
from src.news.writer import Fact, Sentence

TASKS = ("filing_summary", "earnings_comment", "why")

_EMPTY = "empty: the facts did not support a text"
_NOT_FUND = f"symbol NOT IN {FUND_TICKERS_SQL}"


class NothingToWrite(Exception):
    """The subject has nothing a model could write about; the message is safe to show a user."""


@dataclass
class Stored:
    """The subject's stored text. `sentences` is [{"text","cites"}] for a why; the filing summary and
    earnings comment keep only their text, so theirs is []. `extra` is {"period_end","filed"} for an
    earnings comment, {"session","cited_items"} for a why and {} for a filing summary."""
    task: str
    subject: str
    text: str
    sentences: list[dict]
    model: str
    written_at: datetime | None
    extra: dict = field(default_factory=dict)


@dataclass
class Ready:
    task: str
    subject: str
    prompt: str
    fingerprint: str


@dataclass
class Rejected:
    reasons: list[str]


@dataclass
class Stale:
    pass


@dataclass
class _Task:
    """What a model may write from, and how a checked reply is stored."""
    instructions: str
    facts: list[Fact]
    max_sentences: int
    max_chars: int
    store: Callable[[list[Sentence], str, datetime], Stored]


def market_session(ch) -> date | None:
    """The market's latest session: the newest news_why session over non-funds (as the news API)."""
    rows = ch.query(f"SELECT max(session), count() FROM news_why FINAL WHERE {_NOT_FUND}").result_rows
    return moves._d(rows[0][0]) if rows and rows[0][1] else None


def _naive(now: datetime) -> datetime:
    return moves._naive(now)


def _at(v) -> datetime | None:
    return datetime.fromisoformat(v) if isinstance(v, str) and v else v or None


# --- filing summary ----------------------------------------------------------------

def _filing(ch, subject: str, docs) -> Stored | _Task:
    it = items.read_item(ch, subject)
    if it is None or it.source != "sec":
        raise NothingToWrite("no such filing")
    if it.summary:
        return Stored("filing_summary", subject, it.summary, [], it.summary_model, it.summary_at, {})
    text = filings.documents_text(int(it.meta.get("cik") or 0), it.meta.get("accession", ""), docs=docs)
    if not text:
        raise NothingToWrite("filing text unavailable")

    def store(sentences: list[Sentence], model: str, now: datetime) -> Stored:
        summary = " ".join(s.text for s in sentences)
        at = _naive(now)
        items.write_items(ch, [dataclasses.replace(it, summary=summary, summary_model=model, summary_at=at)])
        return Stored("filing_summary", subject, summary, [], model, at, {})
    return _Task(filings.SUMMARY_INSTRUCTIONS, filings.summary_facts(it, text), 1, filings.MAX_SUMMARY_CHARS, store)


# --- earnings comment ---------------------------------------------------------------

def _earnings(ch, symbol: str, now: datetime) -> Stored | _Task:
    today = moves._et(now).date()
    got = earnings_comment.task_for(ch, symbol, today)
    if got is None:
        raise NothingToWrite("no reported quarter to describe")
    q, facts = got
    rows = ch.query(
        "SELECT period_end, filed, text, model, written_at FROM news_earnings_comment FINAL "
        "WHERE symbol = {s:String} AND period_end = {p:Date} AND filed >= {f:Date} ORDER BY filed DESC LIMIT 1",
        parameters={"s": symbol, "p": q.period_end, "f": q.filed}).result_rows
    if rows:
        pe, filed, text, model, at = rows[0]
        return Stored(earnings_comment.TASK, symbol, text, [], model or "", _at(at),
                      {"period_end": moves._d(pe), "filed": moves._d(filed)})

    def store(sentences: list[Sentence], model: str, now: datetime) -> Stored:
        text = earnings_comment.lead(q, today) + " ".join(s.text for s in sentences)
        at = _naive(now)
        figures = json.dumps({f.id: f.figures for f in facts}, sort_keys=True)
        ch.insert("news_earnings_comment", [[symbol, q.period_end, q.filed, text, figures, model, at]],
                  column_names=["symbol", "period_end", "filed", "text", "figures", "model", "written_at"])
        return Stored(earnings_comment.TASK, symbol, text, [], model, at,
                      {"period_end": q.period_end, "filed": q.filed})
    return _Task(earnings_comment.INSTRUCTIONS, facts, earnings_comment.MAX_SENTENCES,
                 earnings_comment.MAX_CHARS, store)


# --- why it moved -------------------------------------------------------------------

def _why_stored(symbol: str, row: dict) -> Stored:
    sentences = json.loads(row["sentences"] or "[]")
    return Stored("why", symbol, " ".join(s["text"] for s in sentences), sentences, row["model"],
                  _at(row["written_at"]), {"session": moves._d(row["session"]), "cited_items": list(row["cited_items"])})


def _why(ch, symbol: str, now: datetime) -> Stored | _Task:
    if ch.query(f"SELECT 1 FROM {FUND_TICKERS_SQL} WHERE ticker = {{s:String}} LIMIT 1",
                parameters={"s": symbol}).result_rows:
        raise NothingToWrite("a fund has no why")
    session = market_session(ch)
    rows = [] if session is None else ch.query(
        f"SELECT {', '.join(moves._COLUMNS)} FROM news_why FINAL WHERE symbol = {{s:String}} AND session = {{d:Date}}",
        parameters={"s": symbol, "d": session}).result_rows
    row = dict(zip(moves._COLUMNS, rows[0], strict=True)) if rows else None
    if row is None or not row["large"]:
        raise NothingToWrite("no large move in the latest session")
    if row["model"]:
        return _why_stored(symbol, row)
    task = moves.why_task(ch, moves._stats_from_row(row), now, None)
    if task is None:
        raise NothingToWrite("nothing in our sources to explain the move")
    instructions, facts, max_sentences = task

    def store(sentences: list[Sentence], model: str, now: datetime) -> Stored:
        cited = list(dict.fromkeys(c for s in sentences for c in s.cites if c != moves.MARKET_FACT))
        new = row | {"explained": 1, "sentences": json.dumps([{"text": s.text, "cites": s.cites} for s in sentences]),
                     "cited_items": cited, "model": model, "written_at": _naive(now)}
        ch.insert("news_why", [[new[c] for c in moves._COLUMNS]], column_names=list(moves._COLUMNS))
        return _why_stored(symbol, new)
    return _Task(instructions, facts, max_sentences, moves.MAX_CHARS, store)


# --- the exchange -------------------------------------------------------------------

def _lookup(ch, task: str, subject: str, now: datetime, docs) -> tuple[str, Stored | _Task]:
    """(the normalised subject, its stored text or its task)."""
    if task not in TASKS:
        raise ValueError(f"unknown task {task!r}")
    subject = (subject or "").strip()
    if task == "filing_summary":
        return subject, _filing(ch, subject, docs)
    subject = subject.upper()
    if not subject:
        raise NothingToWrite("no symbol")
    return subject, (_earnings(ch, subject, now) if task == "earnings_comment" else _why(ch, subject, now))


def prepare(ch, task: str, subject: str, now: datetime, *, docs=None) -> Stored | Ready:
    """The stored text for the subject, else the prompt for the app's model and the facts' fingerprint.
    Raises NothingToWrite when the subject has nothing to write about, ValueError for an unknown task."""
    subject, got = _lookup(ch, task, subject, now, docs)
    if isinstance(got, Stored):
        return got
    return Ready(task, subject, writer.prompt(got.instructions, got.facts),
                 writer.fingerprint(got.instructions, got.facts))


def accept(ch, task: str, subject: str, fingerprint: str, raw: str, model: str, now: datetime, *,
           docs=None) -> Stored | Rejected | Stale:
    """Check the model's reply against facts rebuilt now and store it. A text already stored wins and
    is returned; changed facts give Stale; a failed or empty reply is logged and Rejected."""
    subject, got = _lookup(ch, task, subject, now, docs)
    if isinstance(got, Stored):
        return got
    if writer.fingerprint(got.instructions, got.facts) != fingerprint:
        return Stale()
    sentences, reasons = writer.check(raw, got.facts, max_sentences=got.max_sentences, max_chars=got.max_chars)
    if sentences is None or not sentences:
        reasons = reasons if sentences is None else [_EMPTY]
        items.log_rejection(ch, task, subject, reasons, raw)
        return Rejected(reasons)
    return got.store(sentences, model, now)
