"""Macro series (spec docs/superpowers/specs/2026-11-03-macro-series-design.md §5.2).

Public-domain U.S. government data, fetched from the publishing agencies
(`src/ingest/macro_series.py`), so every plan may read it; each response carries the
agencies' credits. Reads are point in time: `as_of` applies the vintage rule.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query

from src.api import auth, queries
from src.api.deps import get_client, require_plan
from src.api.routes.data import _rows
from src.ingest import macro_series as ms

router = APIRouter()

#: A rate older than this many days before `as_of` is not "today's" rate.
STALE_DAYS = 7
#: The rates valuations read: name -> series.
RATES = {"rf_3m": "ust_par_3m", "rf_10y": "ust_par_10y", "real_10y": "ust_real_10y", "effr": "effr"}
#: News macro release key -> the series it updates (for `next_release`).
_RELEASE_SERIES = {"cpi": ("cpi", "cpi_core", "cpi_nsa"), "payrolls": ("payrolls", "unrate"),
                   "ppi": ("ppi_fd",), "jolts": ("jolts_openings",),
                   "gdp": ("gdp_real_saar", "gdp_nominal"), "pce": ("pce_price", "pce_core_price")}


def _today() -> date:
    return datetime.now(timezone.utc).date()


def _credits(series_ids) -> list[str]:
    sources = {ms.SERIES[s].source for s in series_ids}
    return [c for k, c in ms.CREDITS.items() if k in sources] + [ms.NO_ENDORSEMENT]


def _points(client, ids: list[str], frm: date, to: date) -> dict[str, list[tuple]]:
    """{series: [(period, vintage, value, released_at, vintage_known)]}."""
    out: dict[str, list[tuple]] = {i: [] for i in ids}
    for sid, period, vintage, value, released_at, known in _rows(client, *queries.macro_points(ids, frm, to)):
        out.setdefault(sid, []).append((period, vintage, value, released_at, known))
    return out


def _as_known(rows: list[tuple], as_of: date | None) -> list[tuple]:
    """(period, value, released_at, vintage_known) per period, as known on `as_of`."""
    best: dict = {}
    for period, vintage, value, released_at, known in rows:
        if as_of is not None and vintage > as_of:
            continue
        if period not in best or vintage > best[period][0]:
            best[period] = (vintage, value, released_at, known)
    return [(p, v, r, k) for p, (_, v, r, k) in sorted(best.items())]


def _iso(v):
    return v.isoformat() if isinstance(v, (date, datetime)) else v


@router.get("/macro/rates")
def macro_rates(as_of: date | None = Query(None), plan: auth.Plan = Depends(require_plan),
                client=Depends(get_client)):
    """The rates valuations read, as fractions: the latest value on or before `as_of`,
    null when older than seven days. The 10-year breakeven is nominal less real on the
    latest date both legs share."""
    day = as_of or _today()
    frm = day - timedelta(days=STALE_DAYS)
    pts = _points(client, list(RATES.values()), frm, day)
    known = {sid: {p: v for p, v, _, _ in _as_known(rows, day)} for sid, rows in pts.items()}

    def last(sid):
        vals = known.get(sid, {})
        if not vals:
            return None
        p = max(vals)
        return {"value": round(vals[p] / 100, 6), "date": p.isoformat()}

    out = {name: last(sid) for name, sid in RATES.items()}
    both = sorted(set(known.get("ust_par_10y", {})) & set(known.get("ust_real_10y", {})))
    out["breakeven_10y"] = ({"value": round((known["ust_par_10y"][both[-1]] - known["ust_real_10y"][both[-1]]) / 100, 6),
                             "date": both[-1].isoformat()} if both else None)
    return {"as_of": day.isoformat(), **out, "credits": _credits(RATES.values())}


@router.get("/macro/series/{series_id}")
def macro_series(series_id: str, frm: date | None = Query(None, alias="from"),
                 to: date | None = Query(None), as_of: date | None = Query(None),
                 plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    if series_id not in ms.SERIES:
        raise HTTPException(404, f"unknown series {series_id!r}")
    s = ms.SERIES[series_id]
    rows = _points(client, [series_id], frm or date(1900, 1, 1), to or _today())[series_id]
    return {"id": series_id, "unit": s.unit,
            "points": [{"period": _iso(p), "value": v, "released_at": _iso(r), "vintage_known": bool(k)}
                       for p, v, r, k in _as_known(rows, as_of)],
            "credits": _credits([series_id])}


def _next_releases(client, today: date) -> dict[str, str]:
    """{series: next scheduled release time} from the news macro calendar."""
    try:
        from src.news import items as news_items
        its = news_items.read_items(client, kinds=("macro",), since=datetime.combine(today, datetime.min.time()),
                                    until=datetime.combine(today + timedelta(days=60), datetime.min.time()),
                                    limit=500)
    except Exception:  # noqa: BLE001 - the calendar is optional here
        return {}
    out: dict[str, str] = {}
    for it in sorted(its, key=lambda i: i.occurred_at):
        if it.meta.get("status") != "scheduled":
            continue
        for sid in _RELEASE_SERIES.get(it.meta.get("release", ""), ()):
            out.setdefault(sid, it.occurred_at.isoformat())
    return out


@router.get("/macro")
def macro_latest(as_of: date | None = Query(None), plan: auth.Plan = Depends(require_plan),
                 client=Depends(get_client)):
    """Every series' latest value, the change on the prior period and on a year earlier,
    and its next scheduled release where the macro calendar has one."""
    day = as_of or _today()
    ids = list(ms.SERIES)
    pts = _points(client, ids, day - timedelta(days=800), day)
    nxt = _next_releases(client, day)
    out = []
    for sid in ids:
        rows = _as_known(pts.get(sid, []), day)
        if not rows:
            continue
        by = {p: v for p, v, _, _ in rows}
        p, v, r, _ = rows[-1]
        prior = rows[-2][1] if len(rows) > 1 else None
        # The same period a year earlier: 365 or 366 days back, give or take a few for
        # daily series (no date arithmetic on Feb 29).
        year = next((by[q] for q in sorted(by, key=lambda q: abs((p - q).days - 365))
                     if abs((p - q).days - 365) <= 4), None)
        s = ms.SERIES[sid]
        out.append({"id": sid, "name": s.name, "unit": s.unit, "frequency": s.frequency,
                    "period": p.isoformat(), "value": v, "released_at": _iso(r),
                    "change_prior": round(v - prior, 6) if prior is not None else None,
                    "change_year": round(v - year, 6) if year is not None else None,
                    "next_release": nxt.get(sid)})
    return {"as_of": day.isoformat(), "series": out, "credits": _credits(ids)}
