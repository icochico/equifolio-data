"""The news feed's item model, its ClickHouse store and the source credits."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone

KINDS = ("filing", "earnings", "macro", "geo", "coverage")

# Attribution each source requires, in display order.
CREDITS: dict[str, str] = {
    "sec": "Source: U.S. Securities and Exchange Commission (EDGAR)",
    "bls": "Source: U.S. Bureau of Labor Statistics",
    "bea": ("Source: U.S. Bureau of Economic Analysis. This product uses the Bureau of Economic "
            "Analysis (BEA) Data API but is not endorsed or certified by BEA."),
    "fed": "Source: Board of Governors of the Federal Reserve System",
    "treasury": "Source: U.S. Department of the Treasury, Fiscal Data",
    "gdelt": "Source: The GDELT Project (https://www.gdeltproject.org/)",
}

_COLUMNS = ("id", "kind", "symbols", "occurred_at", "title", "summary", "source",
            "links", "importance", "author", "meta", "summary_model", "summary_at")


@dataclass(frozen=True)
class Link:
    url: str
    domain: str
    at: datetime | None = None


@dataclass
class Item:
    id: str
    kind: str
    symbols: list[str]
    occurred_at: datetime
    title: str
    summary: str
    source: str
    links: list[Link]
    importance: int
    author: str          # "sec" | "template" | "model"
    meta: dict = field(default_factory=dict)
    summary_model: str = ""              # the model that wrote `summary` on request; "" for none
    summary_at: datetime | None = None   # when it was written (naive UTC)


def item_id(source: str, key: str) -> str:
    return hashlib.sha1(f"{source}:{key}".encode()).hexdigest()[:16]


def _naive_utc(dt: datetime) -> datetime:
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt


def _links_json(links: list[Link]) -> str:
    return json.dumps([{"url": l.url, "domain": l.domain, "at": l.at.isoformat() if l.at else None}
                       for l in links])


def _links_from_json(raw: str) -> list[Link]:
    return [Link(d["url"], d["domain"], datetime.fromisoformat(d["at"]) if d.get("at") else None)
            for d in json.loads(raw or "[]")]


def write_items(ch, items: list[Item]) -> int:
    """Insert items; re-writing an id replaces it (ReplacingMergeTree)."""
    if not items:
        return 0
    rows = [[i.id, i.kind, list(i.symbols), _naive_utc(i.occurred_at), i.title, i.summary, i.source,
             _links_json(i.links), int(i.importance), i.author, json.dumps(i.meta, sort_keys=True),
             i.summary_model, _naive_utc(i.summary_at) if i.summary_at else None]
            for i in items]
    ch.insert("news_items", rows, column_names=list(_COLUMNS))
    return len(rows)


def read_items(ch, *, symbol: str | None = None, kinds: tuple[str, ...] | None = None,
               since: datetime | None = None, until: datetime | None = None,
               limit: int = 50) -> list[Item]:
    """Newest first; `since` inclusive, `until` exclusive."""
    where, params = [], {"lim": int(limit)}
    if symbol is not None:
        where.append("has(symbols, {symbol:String})")
        params["symbol"] = symbol
    if kinds:
        where.append("kind IN {kinds:Array(String)}")
        params["kinds"] = list(kinds)
    if since is not None:
        where.append("occurred_at >= {since:DateTime}")
        params["since"] = _naive_utc(since)
    if until is not None:
        where.append("occurred_at < {until:DateTime}")
        params["until"] = _naive_utc(until)
    sql = (f"SELECT {', '.join(_COLUMNS)} FROM news_items FINAL"
           + (" WHERE " + " AND ".join(where) if where else "")
           + " ORDER BY occurred_at DESC, id DESC LIMIT {lim:UInt32}")
    return [_item(r) for r in ch.query(sql, parameters=params).result_rows]


def read_item(ch, item_id_: str) -> Item | None:
    """The item with this id, or None."""
    rows = ch.query(f"SELECT {', '.join(_COLUMNS)} FROM news_items FINAL WHERE id = {{id:String}}",
                    parameters={"id": item_id_}).result_rows
    return _item(rows[0]) if rows else None


def _at(v) -> datetime | None:
    return datetime.fromisoformat(v) if isinstance(v, str) and v else v or None


def _item(r) -> Item:
    return Item(id=r[0], kind=r[1], symbols=list(r[2]), occurred_at=r[3], title=r[4], summary=r[5],
                source=r[6], links=_links_from_json(r[7]), importance=int(r[8]), author=r[9],
                meta=json.loads(r[10] or "{}"), summary_model=r[11] or "", summary_at=_at(r[12]))


def credits_for(items: list[Item]) -> list[str]:
    """The credit lines the given items require: distinct, in CREDITS order."""
    used = {i.source for i in items}
    return [text for src, text in CREDITS.items() if src in used]


def log_rejection(ch, task: str, subject: str, reasons: list[str], raw: str) -> None:
    ch.insert("news_rejections", [[task, subject, list(reasons), raw]],
              column_names=["task", "subject", "reasons", "raw"])


def mark(ch, name: str, at: datetime) -> None:
    """Record that job `name` completed a read at `at` (news_marks)."""
    ch.insert("news_marks", [[name, _naive_utc(at)]], column_names=["name", "at"])


def last_mark(ch, name: str) -> datetime | None:
    """The latest `at` recorded for `name`, naive UTC, or None."""
    rows = ch.query("SELECT max(at), count() FROM news_marks WHERE name = {n:String}",
                    parameters={"n": name}).result_rows
    if not rows or not rows[0][1]:
        return None
    at = rows[0][0]
    return datetime.fromisoformat(at) if isinstance(at, str) else at
