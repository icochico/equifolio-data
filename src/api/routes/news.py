"""GET /v1/news/*: the news feed — company, fund, market and macro pages.

Everything here is built from public filings, agency releases and our own
templated or model-written text over those facts. Model text exists only once
someone asked for it: an internal key's app calls POST /v1/news/write/prepare and
/accept (`src.news.ondemand`), and the pages list what may be written in
`writable`. The price-derived parts (why a stock moved, the movers, a fund's
comparison line) come from vendor EOD bars, so a resellable plan gets them nulled
and named in `withheld`: a 200, never a 403.
Nothing from `eightk_classifications` is read, and an item's `meta` is served
only as `figures` and `status` on macro items.
"""
from __future__ import annotations

import json
from types import SimpleNamespace
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse

from src.db.funds import FUND_TICKERS_SQL
from src.api import auth, cache, licensing, models
from src.api.deps import get_client, require_plan
from src.api.routes.data import _rows
from src.news import earnings_comment, ondemand
from src.news import items as news_items
from src.news.items import CREDITS, Item

router = APIRouter()

_ET = ZoneInfo("America/New_York")
_UTC = timezone.utc
_MACRO_MAX_DAYS = 400
_BIG_INDEX_DAY = 0.01
_GEO_TOP = 3
_MOVERS = 5
_TTL = 60   # seconds
_VERSION_KEY = cache.make_key("news", "version")
_VERSION_TTL = 86400


def _cached(parts: list, producer):
    """`data._cached` with the news feed's 60-second lifetime. Keys carry the store's version, which
    every stored text bumps, so a page shows new text at once (the cache has no delete)."""
    key = cache.make_key("news", cache.get(_VERSION_KEY) or 0, *parts)
    hit = cache.get(key)
    if hit is not None:
        return hit
    result = producer()
    cache.set(key, result, ttl=_TTL)
    return result


def _bump_version() -> None:
    cache.set(_VERSION_KEY, (cache.get(_VERSION_KEY) or 0) + 1, ttl=_VERSION_TTL)


def _now() -> datetime:
    """Now, naive UTC (the store's convention)."""
    return datetime.now(_UTC).replace(tzinfo=None)


def _et_midnight(d: date) -> datetime:
    """The start of calendar day `d` in New York, as naive UTC."""
    return datetime(d.year, d.month, d.day, tzinfo=_ET).astimezone(_UTC).replace(tzinfo=None)


def _et_today(now: datetime) -> date:
    return now.replace(tzinfo=_UTC).astimezone(_ET).date()


def _next_session(d: date) -> date:
    d += timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def _utc_z(dt: datetime | None) -> str | None:
    """A stored (naive UTC) time as ISO 8601 with a Z, so no client reads it as local time."""
    if dt is None:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(_UTC).replace(tzinfo=None)
    return dt.isoformat(timespec="seconds") + "Z"


def _item(i: Item, can_write: bool) -> dict:
    """An item; `writable` when `can_write` (an internal plan) and it is an SEC item with no summary."""
    out = {"id": i.id, "kind": i.kind, "symbols": i.symbols, "occurred_at": _utc_z(i.occurred_at),
           "title": i.title, "summary": i.summary, "source": i.source,
           "links": [{"url": l.url, "domain": l.domain, "at": _utc_z(l.at)} for l in i.links],
           "importance": i.importance, "author": i.author, "model": i.summary_model or None,
           "written_at": _utc_z(i.summary_at) if i.summary_model else None,
           "writable": can_write and i.source == "sec" and not i.summary}
    if i.kind == "macro":
        out["figures"] = i.meta.get("figures")
        out["status"] = i.meta.get("status")
    return out


def _credits(its: list, *, sec: bool = False, price: bool = False) -> list[str]:
    """Attribution for the sources shown; `price` adds the price-derived notice."""
    lines = news_items.credits_for(its)
    if sec and CREDITS["sec"] not in lines:
        lines = [CREDITS["sec"], *lines]
    if price and (note := licensing.attribution("news_prices")):
        lines = [*lines, note]
    return lines


def _referenced(client, rows: list[tuple]) -> dict[str, SimpleNamespace]:
    """The items served `why` rows cite or list as candidates, by id, with `source` (for credits),
    `title` and first `link` (for candidates and `cited`); one query. An id with no item row is absent."""
    ids = sorted(set().union(*(_cites(r) | set(r[9] or []) for r in rows))) if rows else []
    if not ids:
        return {}
    got = _rows(client, "SELECT id, source, title, links FROM news_items FINAL WHERE id IN {ids:Array(String)}",
                {"ids": ids})
    return {r[0]: SimpleNamespace(id=r[0], source=r[1], title=r[2], link=_first_link(r[3])) for r in got}


def _first_link(raw: str | None):
    links = news_items._links_from_json(raw)
    return links[0] if links else None


def _why(row: tuple, refs: dict[str, SimpleNamespace]) -> dict | None:
    """A news_why row (_WHY_COLS); None for a small move with no sentences (it only ranks movers).
    A large move is served even before anything is written, with its `candidates`."""
    sentences = [{"text": s["text"], "cites": list(s.get("cites", []))}
                 for s in json.loads(row[7] or "[]")]
    if not sentences and not row[5]:
        return None
    cited = list(dict.fromkeys(c for s in sentences for c in s["cites"] if c in refs))
    return {"session": str(row[1]), "ret": row[2], "spx_ret": row[3], "peer_ret": row[4],
            "large": bool(row[5]), "explained": bool(row[6]), "sentences": sentences,
            "written": bool(row[10]), "model": row[10] or None,
            "written_at": _utc_z(row[11]) if row[10] else None,
            "candidates": [{"id": c, "title": refs[c].title} for c in (row[9] or []) if c in refs],
            "cited": [{"id": c, "title": refs[c].title, "url": refs[c].link.url if refs[c].link else None,
                       "domain": refs[c].link.domain if refs[c].link else None} for c in cited],
            "author": "equifolio"}


def _cites(row: tuple) -> set[str]:
    """Every item id a news_why row cites."""
    return ({c for x in json.loads(row[7] or "[]") for c in x.get("cites", [])}
            | set(row[8] or []))


_WHY_COLS = ("symbol, session, ret, spx_ret, peer_ret, large, explained, sentences, cited_items, "
             "candidates, model, written_at")
_NOT_FUND = f"symbol NOT IN {FUND_TICKERS_SQL}"


def _latest_why(client, sym: str) -> tuple | None:
    rows = _rows(client, f"SELECT {_WHY_COLS} FROM news_why FINAL WHERE symbol = {{s:String}} "
                         "ORDER BY session DESC LIMIT 1", {"s": sym})
    return rows[0] if rows else None


def _is_fund(client, sym: str) -> bool:
    return bool(_rows(client, f"SELECT 1 FROM {FUND_TICKERS_SQL} WHERE ticker = {{s:String}} LIMIT 1", {"s": sym}))


def _macro_on(client, day: date) -> list[Item]:
    return news_items.read_items(client, kinds=("macro",), since=_et_midnight(day),
                                 until=_et_midnight(day + timedelta(days=1)), limit=200)


def _geo_top(client, now: datetime) -> list[Item]:
    geo = news_items.read_items(client, kinds=("geo",), since=now - timedelta(hours=24), until=None, limit=500)
    geo.sort(key=lambda i: (i.meta.get("score", 0), i.meta.get("articles", 0)), reverse=True)
    return geo[:_GEO_TOP]


def _merge(*groups: list[Item]) -> list[Item]:
    seen, out = set(), []
    for it in sorted((i for g in groups for i in g), key=lambda i: (i.occurred_at, i.id), reverse=True):
        if it.id not in seen:
            seen.add(it.id)
            out.append(it)
    return out


@router.get("/news/market", response_model=models.MarketNewsResponse)
def market_news(resellable: bool = Query(False), plan: auth.Plan = Depends(require_plan),
                client=Depends(get_client)):
    """The market page: the latest session's biggest movers with why, today's and
    the next session's macro, and the day's top geopolitical stories.
    `resellable=true` answers as a plan that may not redistribute `news_prices` would."""
    servable = licensing.servable_dataset(plan, "news_prices") and not resellable
    now = _now()

    def produce():
        today = _et_today(now)
        session = ondemand.market_session(client)
        macro = news_items.read_items(
            client, kinds=("macro",), since=_et_midnight(today),
            until=_et_midnight(_next_session(today) + timedelta(days=1)), limit=200)
        geo = _geo_top(client, now)
        gainers = losers = None
        served: list[tuple] = []
        refs: dict[str, SimpleNamespace] = {}
        withheld: list[str] = []
        if not servable:
            withheld.append("movers")
        elif session is not None:
            q = (f"SELECT {_WHY_COLS} FROM news_why FINAL WHERE session = {{d:Date}} AND {_NOT_FUND} "
                 "ORDER BY ret {o}, symbol LIMIT {n:UInt32}")
            def movers(order: str, cond: str) -> list[tuple]:
                rows = _rows(client, q.replace("{o}", order).replace("WHERE", f"WHERE {cond} AND", 1),
                             {"d": session, "n": _MOVERS})
                served.extend(rows)
                return rows
            up, down = movers("DESC", "ret > 0"), movers("ASC", "ret < 0")
            refs = _referenced(client, served)
            gainers, losers = ([{"symbol": r[0], "ret": r[2], "why": _why(r, refs)} for r in rows]
                               for rows in (up, down))
        else:
            gainers, losers = [], []
        shown = [*macro, *geo, *refs.values()]
        return {"session": str(session) if session else None, "gainers": gainers, "losers": losers,
                "macro": [_item(i, False) for i in macro], "geo": [_item(i, False) for i in geo],
                "credits": _credits(shown, price=bool(served)), "withheld": withheld}

    return _cached(["market", servable], produce)


@router.get("/news/macro", response_model=models.MacroResponse)
def macro_news(from_: date | None = Query(None, alias="from"), to: date | None = None,
               plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """Macro releases (scheduled and released) between two dates, inclusive."""
    today = _et_today(_now())
    start = from_ or today
    end = to or start + timedelta(days=14)
    if end < start:
        raise HTTPException(422, "'to' must not be before 'from'")
    if (end - start).days > _MACRO_MAX_DAYS:
        raise HTTPException(422, f"at most {_MACRO_MAX_DAYS} days between 'from' and 'to'")

    def produce():
        its = news_items.read_items(client, kinds=("macro",), since=_et_midnight(start),
                                    until=_et_midnight(end + timedelta(days=1)), limit=5000)
        return {"items": [_item(i, False) for i in its], "credits": _credits(its)}

    return _cached(["macro", str(start), str(end)], produce)


@router.get("/news/{symbol}", response_model=models.NewsResponse)
def symbol_news(symbol: str, limit: int = Query(50, ge=1, le=200), resellable: bool = Query(False),
                plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """A company's or fund's news page.

    Company: why it moved (latest session only), the latest earnings comment and
    its items. Fund: a one-line comparison plus that day's macro and the last 24h
    of geopolitics. A symbol with no news is an empty page, not a 404.
    `resellable=true` withholds what a plan that may not redistribute `news_prices` would not get
    (it only narrows; `can_write` still follows the key's plan).
    """
    sym = symbol.strip().upper()
    servable = licensing.servable_dataset(plan, "news_prices") and not resellable
    can_write = plan.internal       # only internal keys may write; internal plans are servable
    now = _now()

    def produce():
        session = ondemand.market_session(client)
        row = _latest_why(client, sym)
        fund = _is_fund(client, sym)
        # A reason older than the market's latest session would read as today's.
        row = row if row is not None and session is not None and row[1] == session else None
        withheld: list[str] = []
        if fund:
            if not servable:
                withheld.append("fund_line")
            own = [i for i in news_items.read_items(client, symbol=sym, limit=limit) if i.kind != "coverage"]
            merged = _merge(own, _macro_on(client, session) if session else [],
                            _geo_top(client, now))[:limit]
            sentences = json.loads(row[7] or "[]") if servable and row is not None else []
            line = sentences[0]["text"] if sentences else None
            return {"symbol": sym, "kind": "fund", "why": None, "fund_line": line,
                    "earnings_comment": None, "items": [_item(i, can_write) for i in merged],
                    "credits": _credits(merged, price=line is not None), "withheld": withheld,
                    "writable": []}
        if not servable:
            withheld.append("why_it_moved")
        own = news_items.read_items(client, symbol=sym, limit=limit)
        # The S&P move is price-derived: a resellable plan gets no macro merged by it.
        macro = (_macro_on(client, row[1])
                 if servable and row is not None and abs(row[3]) >= _BIG_INDEX_DAY else [])
        merged = _merge(own, macro)[:limit]
        today = _et_today(now)
        ec = _rows(client, "SELECT period_end, filed, text, model, written_at FROM news_earnings_comment FINAL "
                           "WHERE symbol = {s:String} ORDER BY period_end DESC LIMIT 1", {"s": sym})
        task = earnings_comment.task_for(client, sym, today)
        # As ondemand: the task's quarter is written when a comment on it was filed no earlier.
        latest = (bool(ec) and task is not None and ec[0][0] == task[0].period_end
                  and ec[0][1] >= task[0].filed)
        comment = ({"period_end": str(ec[0][0]), "filed": str(ec[0][1]),
                    "text": earnings_comment.with_stale_notice(ec[0][2], ec[0][0], today),
                    "model": ec[0][3] or None,
                    "written_at": _utc_z(ec[0][4]) if ec[0][3] else None, "latest_quarter": latest, "author": "equifolio"}
                   if ec else None)
        refs = _referenced(client, [row]) if servable and row is not None else {}
        why = _why(row, refs) if servable and row is not None else None
        writable: list[str] = []
        if can_write and why is not None and why["candidates"] and not why["written"]:
            writable.append("why")
        if can_write and task is not None and not latest:
            writable.append("earnings_comment")
        return {"symbol": sym, "kind": "company", "why": why,
                "fund_line": None, "earnings_comment": comment,
                "items": [_item(i, can_write) for i in merged],
                "credits": _credits([*merged, *(refs.values() if why is not None else [])], sec=comment is not None,
                                    price=why is not None), "withheld": withheld,
                "writable": writable}

    return _cached(["symbol", sym, limit, servable, can_write], produce)


# --- on-request writing (internal plans only) ----------------------------------------

def _require_internal(plan: auth.Plan) -> None:
    if not plan.internal:
        raise HTTPException(403, "writing news text is for internal keys only")


def _iso(v):
    return v.isoformat() if isinstance(v, (date, datetime)) else v


def _stored(s: ondemand.Stored) -> dict:
    text = s.text
    if s.task == "earnings_comment" and s.extra.get("period_end"):
        text = earnings_comment.with_stale_notice(text, s.extra["period_end"], _et_today(_now()))
    return {"status": "stored", "task": s.task, "subject": s.subject, "text": text,
            "sentences": s.sentences, "model": s.model, "written_at": _utc_z(s.written_at),
            "author": "equifolio",
            **{k: [str(x) for x in v] if isinstance(v, list) else _iso(v) for k, v in s.extra.items()}}


@router.post("/news/write/prepare", response_model=models.NewsWriteResult, response_model_exclude_unset=True)
def write_prepare(body: models.NewsWritePrepare, plan: auth.Plan = Depends(require_plan),
                  client=Depends(get_client)):
    """The subject's stored text, else the prompt for the app's model and the facts' fingerprint."""
    _require_internal(plan)
    try:
        got = ondemand.prepare(client, body.task, body.subject, _now())
    except ondemand.NothingToWrite as e:
        raise HTTPException(404, str(e)) from None
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    if isinstance(got, ondemand.Stored):
        return _stored(got)
    return {"status": "ready", "task": got.task, "subject": got.subject, "prompt": got.prompt,
            "fingerprint": got.fingerprint}


@router.post("/news/write/accept", response_model=models.NewsWriteResult, response_model_exclude_unset=True,
             responses={409: {"description": "stale: the facts changed since prepare"},
                        422: {"description": "rejected, with `reasons`; or an unknown task"}})
def write_accept(body: models.NewsWriteAccept, plan: auth.Plan = Depends(require_plan),
                 client=Depends(get_client)):
    """Check the model's reply against facts rebuilt now and store it; a text stored first wins."""
    _require_internal(plan)
    try:
        got = ondemand.accept(client, body.task, body.subject, body.fingerprint, body.raw, body.model, _now())
    except ondemand.NothingToWrite as e:
        raise HTTPException(404, str(e)) from None
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    if isinstance(got, ondemand.Stale):
        raise HTTPException(409, "stale")
    if isinstance(got, ondemand.Rejected):
        return JSONResponse(status_code=422, content={"detail": "rejected", "reasons": list(got.reasons)})
    _bump_version()
    return _stored(got)
