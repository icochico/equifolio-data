"""v1 data routes (auth-gated). Handlers build parameterized SQL via
`src.api.queries` and run it on the ClickHouse client dependency.
"""
from __future__ import annotations

import json
import logging
import math
import re
from datetime import date, timedelta

from fastapi import APIRouter, Depends, Header, HTTPException, Query

from src.api import auth, cache, catalog, licensing, models, peer_lists, queries, ratelimit
from src.api.deps import get_client, require_plan
from src.ingest import iex_hist, sic_overrides
from src.transform import market_snapshot as market_snapshot_tx
from src.transform.person_name import forward_name
from src.transform.private_companies import company_key, company_of, is_vehicle_name

router = APIRouter()


def _clean(v):
    # NaN/Inf aren't JSON-compliant; surface them as null
    return None if isinstance(v, float) and not math.isfinite(v) else v


def _rows(client, sql: str, params: dict) -> list[tuple]:
    return [tuple(_clean(v) for v in row)
            for row in client.query(sql, parameters=params).result_rows]


def _table_missing(exc: Exception) -> bool:
    """Whether `exc` is ClickHouse saying a table does not exist (code 60):
    a table read before its first build. Every other failure — a timeout, the
    memory limit — must reach the caller as an error, not as an empty answer."""
    return getattr(exc, "code", None) == 60 or "(UNKNOWN_TABLE)" in str(exc)


def _cached(parts: list, producer, ttl: int = cache.DEFAULT_TTL, keep=None):
    """Return a cached JSON response for `parts`, or run `producer` and cache
    it (unless `keep`, given, says this result is not to be kept)."""
    key = cache.make_key(*parts)
    hit = cache.get(key)
    if hit is not None:
        return hit
    result = producer()
    if keep is None or keep(result):
        cache.set(key, result, ttl=ttl)
    return result


def _require_metric(metric: str, plan: auth.Plan | None = None) -> None:
    if metric not in catalog.metric_ids():
        raise HTTPException(400, f"unknown metric '{metric}'")
    if plan is not None and not licensing.metric_is_servable(plan, metric):
        raise HTTPException(
            403, f"'{metric}' is computed from vendor prices licensed for internal use "
                 "only and is not available on this plan")


def _parse_filters(exprs: list[str]) -> list[tuple[str, str, float]]:
    out: list[tuple[str, str, float]] = []
    for e in exprs:
        parts = e.split(":")
        if len(parts) != 3 or parts[1] not in queries.SCREEN_OPS:
            raise HTTPException(
                400, f"bad filter '{e}'; use metric:op:value, op in {sorted(queries.SCREEN_OPS)}")
        try:
            out.append((parts[0], parts[1], float(parts[2])))
        except ValueError:
            raise HTTPException(400, f"bad numeric value in filter '{e}'") from None
    return out


@router.get("/catalog", response_model=models.CatalogResponse)
def catalog_route(category: str | None = None, plan: auth.Plan = Depends(require_plan)):
    items = [m for m in catalog.catalog().values()
             if category is None or m["category"] == category]
    items.sort(key=lambda m: (m["category"], m["id"]))
    return {"count": len(items), "metrics": items}


@router.get("/rank", response_model=models.RankResponse)
def rank(metric: str, desc: bool = True, limit: int = Query(50, le=500),
         offset: int = Query(0, ge=0),
         plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    _require_metric(metric, plan)
    no_daily = licensing.daily_grid_withheld(plan)

    def producer():
        sql, params = queries.rank(metric, limit, offset, desc, no_daily=no_daily)
        rows = _rows(client, sql, params)
        return {"metric": metric, "order": "desc" if desc else "asc",
                "limit": limit, "offset": offset,
                "attribution": licensing.valuation_attribution([metric]),
                "results": [{"rank": offset + i + 1, "symbol": s, "value": v}
                            for i, (s, v) in enumerate(rows)]}

    return _cached(["rank", metric, desc, limit, offset, no_daily], producer)


@router.get("/screen", response_model=models.ScreenResponse)
def screen(filter: list[str] = Query(default=[]), order_by: str | None = None,
           desc: bool = True, limit: int = Query(50, le=500), offset: int = Query(0, ge=0),
           plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    filters = _parse_filters(filter)
    if not filters:
        raise HTTPException(400, "at least one filter is required, e.g. filter=roe:gte:15")
    for m, _, _ in filters:
        _require_metric(m, plan)
    if order_by:
        _require_metric(order_by, plan)
    no_daily = licensing.daily_grid_withheld(plan)

    def producer():
        sql, params, metrics = queries.screen(filters, order_by, desc, limit, offset,
                                              no_daily=no_daily)
        rows = _rows(client, sql, params)
        results = [dict(zip(["symbol", *metrics], row, strict=True)) for row in rows]
        return {"filters": filter, "limit": limit, "offset": offset,
                "count": len(results), "results": results,
                "attribution": licensing.valuation_attribution(metrics)}

    return _cached(["screen", tuple(sorted(filter)), order_by, desc, limit, offset, no_daily],
                   producer)


@router.get("/compare", response_model=models.CompareResponse)
def compare(symbols: str, metrics: str, plan: auth.Plan = Depends(require_plan),
            client=Depends(get_client)):
    syms = [s.strip().upper() for s in symbols.split(",") if s.strip()]
    mets = [m.strip() for m in metrics.split(",") if m.strip()]
    if not syms or not mets:
        raise HTTPException(400, "both symbols and metrics are required (comma-separated)")
    if len(syms) > 50 or len(mets) > 50:
        raise HTTPException(400, "max 50 symbols and 50 metrics per request")
    for m in mets:
        _require_metric(m, plan)
    no_daily = licensing.daily_grid_withheld(plan)

    def producer():
        sql, params = queries.compare(syms, mets, no_daily=no_daily)
        rows = _rows(client, sql, params)
        matrix: dict[str, dict] = {s: {} for s in syms}
        as_of: dict[str, dict] = {}
        for sym, metric, v, d, pt in rows:
            matrix.setdefault(sym, {})[metric] = v
            if v is not None:
                as_of.setdefault(sym, {})[metric] = {"dt": str(d), "period_type": pt}
        data = [{"symbol": s, **{m: matrix.get(s, {}).get(m) for m in mets}} for s in syms]
        return {"symbols": syms, "metrics": mets, "data": data, "as_of": as_of,
                "attribution": licensing.valuation_attribution(mets)}

    return _cached(["compare", tuple(syms), tuple(mets), no_daily], producer)


@router.get("/explain/{symbol}", response_model=models.ExplainResponse)
def explain(symbol: str, metric: str, dt: str | None = None, period: str | None = None,
            plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """Trace a metric value back to the filing it came from: the formula, the
    standardized facts that fed it, each fact's source us-gaap tag, the period it
    covers, and when it was filed with the SEC.

    `dt` (with `period`) explains the value on that date — a point a chart drew —
    instead of the latest. A quarterly or annual value is traced to exactly that
    period's facts; a TTM or daily one to the quarters filed by then.
    """
    _require_metric(metric, plan)
    from src.api import lineage

    if period is not None and period not in _PERIOD_TYPES:
        raise HTTPException(400, f"unknown period '{period}'")
    # The same licence rule as /metrics: no daily row for a withheld key.
    no_daily = licensing.daily_grid_withheld(plan)
    if period == "daily" and no_daily:
        raise HTTPException(
            403, "price-derived metrics are not available on this plan: the "
                 "current price feed is licensed for internal use only")
    if dt is not None:
        try:
            date.fromisoformat(dt)
        except ValueError:
            raise HTTPException(400, "dt must be YYYY-MM-DD") from None
        sql, params = queries.metric_value_at(symbol, metric, dt, period, no_daily=no_daily)
    else:
        sql, params = queries.latest_metric_value(symbol, metric, no_daily=no_daily)
    rows = _rows(client, sql, params)
    value_row = rows[0] if rows else None

    facts = lineage.fact_inputs(metric)
    if value_row and metric in lineage.UP_C_FACTS and _is_up_c(client, symbol):
        facts = [*facts, *lineage.UP_C_FACTS[metric]]
    fact_rows: list[tuple] = []
    if facts and value_row:
        at, grid = str(value_row[0]), value_row[2]
        if dt is not None and grid in ("quarterly", "annual"):
            fsql, fparams = queries.fact_provenance(symbol, facts, period_end=at,
                                                    period_type=grid)
        else:
            fsql, fparams = queries.fact_provenance(symbol, facts, as_of=at)
        fact_rows = _rows(client, fsql, fparams)
    return {**lineage.build_explanation(symbol, metric, value_row, fact_rows),
            "attribution": licensing.valuation_attribution([metric])}


#: Grids a metric can be computed on. `period` filters to one of them.
_PERIOD_TYPES = {"quarterly", "annual", "ttm", "daily", "snapshot"}


@router.get("/metrics/{symbol}", response_model=models.MetricSeriesResponse)
def metric_series(symbol: str, metric: str, period: str | None = None,
                  plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """One metric's time series.

    A metric is computed on every grid its registry entry declares, so the same
    id can hold quarterly and annual rows (and a daily row per trading day for
    the price-derived ones). Pass `period` to get a single coherent series;
    omit it to see every grid, distinguished by each point's `period_type`.
    """
    if period is not None and period not in _PERIOD_TYPES:
        raise HTTPException(400, f"unknown period '{period}'")
    if not licensing.metric_is_servable(plan, metric):
        raise HTTPException(
            403, f"'{metric}' is computed from vendor prices licensed for internal use "
                 "only and is not available on this plan")
    # The daily grid is price-derived (P/E, market cap, EV/EBITDA). A derived
    # value does not launder its input's licence, so it is withheld from
    # customer keys while the configured price feed forbids redistribution.
    # Without a period every grid is served, so the daily one is left out.
    no_daily = licensing.daily_grid_withheld(plan)
    if period == "daily" and no_daily:
        raise HTTPException(
            403, "price-derived metrics are not available on this plan: the "
                 "current price feed is licensed for internal use only")
    sql, params = queries.metric_series(
        symbol, metric, since=auth.history_floor(plan), period_type=period, no_daily=no_daily)
    rows = _rows(client, sql, params)
    return {"symbol": symbol.upper(), "metric": metric,
            "points": [{"dt": str(dt), "value": v, "period_type": pt} for dt, v, pt in rows],
            "attribution": licensing.valuation_attribution([metric])}


#: Statement names as stored, and the spellings callers use for them. The
#: stock-comparison app asked for "cash_flow" while rows are stored as
#: "cashflow": every request matched nothing, came back as an empty list, and
#: the app fell back to vendor data for every company's cash flow.
#: `dei` is not a financial statement — it is the cover-page entity block, and
#: the only place the filed share count lives. It is served here because it is
#: stored alongside the statements and callers need it as a point-in-time
#: series: any per-share or percent-of-shares figure computed against *today's*
#: count misstates every earlier period for a company that has been buying back
#: or issuing stock.
_STATEMENTS = {"income": "income", "balance": "balance", "cashflow": "cashflow",
               "cash_flow": "cashflow", "cash-flow": "cashflow", "dei": "dei"}
_PERIODS = {"quarterly", "annual"}


def _is_up_c(client, symbol: str) -> bool:
    try:
        rows = _rows(client, *queries.up_c(symbol))
    except Exception as exc:  # noqa: BLE001 - before the cover parser's first run
        if not _table_missing(exc):
            raise
        return False
    return bool(rows and rows[0][0])


@router.get("/statements/{symbol}", response_model=models.StatementsResponse)
def statements(symbol: str, statement: str = "income", period: str = "quarterly",
               plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    # An unknown name is an error, not an empty statement: "no rows" reads as
    # "no coverage", which is how the misspelling above stayed invisible.
    stored = _STATEMENTS.get(statement.lower())
    if stored is None:
        raise HTTPException(
            400, f"unknown statement '{statement}' (income, balance, cashflow, dei)")
    if period not in _PERIODS:
        raise HTTPException(400, f"unknown period '{period}' (quarterly, annual)")
    statement = stored
    sql, params = queries.statements(symbol, statement, period, since=auth.history_floor(plan))
    rows = _rows(client, sql, params)
    return {"symbol": symbol.upper(), "statement": statement, "period": period,
            "rows": [{"period_end": str(pe), "field": f, "value": v, "filed": str(fl) if fl else None}
                     for pe, f, v, fl in rows]}


@router.get("/ratios/{symbol}", response_model=models.RatiosResponse)
def ratios(symbol: str, period: str = "quarterly",
           plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """Every period's ratios, computed from the statements now — never older
    than the latest filing — with the trailing twelve months and valuation at
    the latest close. See `api/fin_ratios.py` for the definitions."""
    from src.api import fin_ratios

    if period not in _PERIODS:
        raise HTTPException(400, f"unknown period '{period}' (quarterly, annual)")
    sym = symbol.strip().upper()
    since = auth.history_floor(plan)
    periods: dict[str, dict] = {}
    for stmt in ("income", "balance", "cashflow", "dei"):
        for pe, field, value, _filed in _rows(client, *queries.statements(sym, stmt, period, since=since)):
            periods.setdefault(str(pe), {})[field] = value
    if period == "quarterly":
        # A fiscal year's last quarter has no quarterly balance sheet: the
        # 10-K files the year-end one as annual. Microsoft's June quarter came
        # back with no equity, cash or debt, and no return, liquidity or
        # leverage ratio at all. The year-end instants are that quarter's.
        for stmt in ("balance", "dei"):
            for pe, field, value, _filed in _rows(client, *queries.statements(sym, stmt, "annual",
                                                                      since=since)):
                q = periods.get(str(pe))
                if q is not None and field not in q:
                    q[field] = value
    # Cover-page counts can sit on a date of their own; they belong to the
    # statement period they were filed with, and valuation wants the latest.
    covers = sorted((pe, v["shares_outstanding"]) for pe, v in periods.items()
                    if "shares_outstanding" in v)
    stmt_periods = {pe: v for pe, v in periods.items()
                    if {"revenue", "net_income", "total_assets"} & v.keys()}
    # Each period's cover count, dated up to 75 days after it, for share
    # count growth (fin_ratios._share_growth).
    for pe, v in stmt_periods.items():
        after = [c for d, c in covers if 0 <= (date.fromisoformat(d[:10])
                                                - date.fromisoformat(pe[:10])).days <= 75]
        if after:
            v["_cover"] = after[0]
    try:
        minority = _rows(client, *queries.minority_class(sym))
    except Exception as exc:  # noqa: BLE001 - before the cover parser's first run
        if not _table_missing(exc):
            raise
        minority = []
    minority_class = bool(minority and minority[0][0])
    up_c = minority_class and _is_up_c(client, sym)
    rows = fin_ratios.compute(stmt_periods, quarterly=period == "quarterly",
                              minority_class=minority_class, up_c=up_c)
    t = fin_ratios.ttm(stmt_periods, up_c=up_c) if period == "quarterly" else None

    latest = None
    if stmt_periods:
        end = max(stmt_periods)
        latest = dict(stmt_periods[end])
        balance_end = max((pe for pe, v in stmt_periods.items() if "total_assets" in v), default=end)
        latest.update({k: stmt_periods[balance_end].get(k) for k in fin_ratios.INSTANTS})
        if covers:
            latest["shares_outstanding"] = covers[-1][1]
            latest["_cover_end"], latest["_count_end"] = covers[-1][0], end
    sources = licensing.servable_eod_sources(plan)
    price = _rows(client, *queries.latest_close(sym, sources)) if sources != [] else []
    if not price:
        price = _rows(client, *queries.latest_mark(sym))
    px_date, px, px_source = price[0] if price else (None, None, None)
    adr = _rows(client, *queries.adr_ratio(sym)) if px else []
    try:
        multi = bool(px) and _rows(client, *queries.listed_classes(sym))[0][0] > 0
    except Exception as exc:  # noqa: BLE001 - before the cover parser's first run
        if not _table_missing(exc):
            raise
        multi = False
    valuation = fin_ratios.valuation(px, str(px_date) if px_date else None, px_source,
                                     latest, t, adr_ratio=adr[0][0] if adr else None,
                                     multi_class=multi, up_c=up_c)
    return {"symbol": sym, "period": period,
            "latest_period": max(stmt_periods) if stmt_periods else None,
            "periods": rows, "ttm": t, "valuation": valuation}


@router.get("/fundamentals", response_model=models.FundamentalsResponse)
def fundamentals(symbols: str = Query(..., description="Comma-separated, at most 60"),
                 plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """Trailing-twelve-month flows, prior-year flows, the latest balance sheet
    and share counts, from filed statements, for a page's worth of symbols.

    See `src/api/ttm.py` for how a trailing year is formed and labelled.
    """
    from datetime import date as _date

    from src.api import ttm

    syms = [s.strip().upper() for s in symbols.split(",") if s.strip()][:60]
    if not syms:
        return {"items": []}
    rows = _rows(client, *queries.fundamentals(syms, list(ttm.FIELDS)))
    by: dict[str, list[tuple]] = {}
    for sym, *rest in rows:
        by.setdefault(sym, []).append(tuple(rest))
    today = _date.today()
    # The prospectus fill is an enrichment of up to 60 companies' statements:
    # a failed read leaves them unfilled and is logged, rather than failing
    # the whole batch.
    try:
        listed, extra = _prospectus_rows(client, syms)
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).warning("fundamentals: prospectus fill read failed", exc_info=True)
        listed, extra = {}, {}
    items = []
    for sym in syms:
        filed = by.get(sym, [])
        # A new listing's prospectus fills only what its XBRL lacks, for a
        # year after the IPO (src/transform/listings.py).
        have = {(f, pt, pe) for f, pt, pe, *_ in filed}
        fill = [r for r in extra.get(sym, []) if (r[0], r[1], r[2]) not in have]
        t = ttm.trailing(filed + fill, today)

        def fig(d):
            return {k: {**v, "period_end": str(v["period_end"])} for k, v in d.items()}
        listing = None
        if sym in listed:
            ipo_date, accession = listed[sym]
            listing = {"ipo_date": str(ipo_date), "accession": accession, "from_prospectus": bool(fill)}
        items.append({"symbol": sym, "flows": fig(t["flows"]), "prior_flows": fig(t["prior_flows"]),
                      "balance": fig(t["balance"]), "shares": fig(t["shares"]),
                      "latest_filed": str(t["latest_filed"]) if t["latest_filed"] else None,
                      "listing": listing})
    return {"items": items}


def _prospectus_rows(client, syms: list[str]) -> tuple[dict, dict]:
    """({symbol: (ipo_date, accession)}, {symbol: rows}) for the symbols that
    listed by IPO within the last year, rows shaped like the fundamentals
    query's. Empty where the tables are not there yet."""
    from src.transform.listings import IPO_WINDOW_DAYS

    try:
        listed = {s: (d, a) for s, d, a in _rows(
            client, "SELECT symbol, argMax(ipo_date, as_of), argMax(accession, as_of) FROM listings "
            "WHERE symbol IN %(syms)s GROUP BY symbol "
            f"HAVING today() < argMax(ipo_date, as_of) + {IPO_WINDOW_DAYS}", {"syms": syms})}
        if not listed:
            return {}, {}
        rows = _rows(client, "SELECT symbol, field, period_type, period_end, argMax(value, filed), "
                     "min(first_filed) FROM prospectus_financials FINAL WHERE symbol IN %(syms)s "
                     "GROUP BY symbol, field, period_type, period_end", {"syms": list(listed)})
    except Exception as exc:  # noqa: BLE001 - tables not built yet
        if not _table_missing(exc):
            raise
        return {}, {}
    extra: dict[str, list[tuple]] = {}
    for sym, *rest in rows:
        extra.setdefault(sym, []).append(tuple(rest))
    return listed, extra


@router.get("/segments", response_model=models.SegmentsResponse)
def segments(symbols: str = Query(..., description="Comma-separated, at most 60"),
             plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """The reportable segments of companies that listed by IPO in the past
    year: each segment's share of revenue, growth, margins, and the listed
    companies in its business, so a company that is several businesses can be
    valued as the sum of them. Symbols outside the window, or reporting one
    segment, are left out.

    See `src/transform/segment_financials.py`.
    """
    from src.transform.listings import IPO_WINDOW_DAYS
    from src.transform.segment_financials import summary

    syms = [s.strip().upper() for s in symbols.split(",") if s.strip()][:60]
    if not syms:
        return {"items": []}
    try:
        listed = dict(_rows(client, "SELECT symbol, argMax(ipo_date, as_of) FROM listings "
                            "WHERE symbol IN %(syms)s GROUP BY symbol "
                            f"HAVING today() < argMax(ipo_date, as_of) + {IPO_WINDOW_DAYS}", {"syms": syms}))
        if not listed:
            return {"items": []}
        figs = _rows(client, "SELECT symbol, segment, field, period_end, months, argMax(value, filed), "
                     "min(filed) FROM segment_financials FINAL WHERE symbol IN %(syms)s "
                     "GROUP BY symbol, segment, field, period_end, months", {"syms": list(listed)})
        peers = _rows(client, "SELECT symbol, segment, peer, similarity, basis FROM segment_peers FINAL "
                      "WHERE symbol IN %(syms)s ORDER BY similarity DESC", {"syms": list(listed)})
    except Exception as exc:  # noqa: BLE001 - tables not built yet
        if not _table_missing(exc):
            raise
        return {"items": []}
    by: dict[str, list[tuple]] = {}
    for sym, *rest in figs:
        by.setdefault(sym, []).append(tuple(rest))
    peer_by: dict[tuple[str, str], list[dict]] = {}
    for sym, seg, peer, sim, basis in peers:
        peer_by.setdefault((sym, seg), []).append({"symbol": peer, "similarity": sim, "basis": basis})
    items = []
    for sym in syms:
        if sym not in listed:
            continue
        segs = summary(by.get(sym, []))
        if not segs:
            continue
        items.append({"symbol": sym, "ipo_date": str(listed[sym]), "segments": [
            {"name": x["segment"], "period_end": str(x["period_end"]), "months": x["months"],
             "revenue": x["revenue"], "revenue_share": x["revenue_share"],
             "revenue_growth": x["revenue_growth"], "operating_margin": x["operating_margin"],
             "gross_margin": x["gross_margin"], "peers": peer_by.get((sym, x["segment"]), [])}
            for x in segs]})
    return {"items": items}


@router.get("/revenue-breakdown/{symbol}", response_model=models.RevenueBreakdownResponse)
def revenue_breakdown(symbol: str, plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """Revenue by segment, product and region, and the customers that make up
    more than a tenth of it: the latest quarter, year to date and fiscal year,
    with up to eight quarters of history.

    A split is served only when its parts add up to the revenue the company
    reports. Growth is measured inside one filing, so a company that redrew its
    segments is compared on the new ones. See `src/transform/revenue_breakdown.py`.
    """
    from src.transform.revenue_breakdown import Filing, Row, summary

    sym = symbol.strip().upper()
    try:
        rows = _rows(client, *queries.revenue_breakdown(sym))
    except Exception as exc:  # noqa: BLE001 - table not built yet
        if not _table_missing(exc):
            raise
        rows = []
    filings: dict[str, Filing] = {}
    labels: dict[str, str] = {}
    for acc, form, filed, label, *fields in rows:  # newest filing first
        row = Row(*fields)
        filings.setdefault(acc, Filing(acc, form, filed, [])).rows.append(row)
        if label:
            labels.setdefault(row.member, label)
    return {"symbol": sym, **summary(list(filings.values()), labels)}


@router.get("/policy/{symbol}", response_model=models.PolicyResponse)
def policy(symbol: str, plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """US laws, rules and presidential actions that reach the company's sales,
    each with where it stands today and the share of revenue it puts at risk.

    The stage and dates are the official record's. The reading of each text and
    of the company's own report is a model's, kept only with a verbatim quote
    from each; `revenue_at_risk` is 0 where no quote sizes it. The country risk
    is context: it does not predict returns and sizes nothing.
    """
    from src.transform import policy_impact

    sym = symbol.strip().upper()
    today = date.today()
    cols = ("id", "source", "title", "url", "published", "stage", "stage_date", "effective_date",
            "delay_days",
            "status", "mechanism", "direction", "novelty", "summary", "quote", "country", "share",
            "band", "stated_pct", "excluded", "company_quote", "reason", "filing", "filing_url",
            "period_end", "assessed_at")
    measures = []
    for r in _optional_rows(client, *queries.policy_impacts(sym)):
        m = dict(zip(cols, r, strict=True))
        if policy_impact.is_open(m, today):
            measures.append({**m, **policy_impact.effect(m, m, today)})
    measures.sort(key=lambda m: (-m["revenue_at_risk"], m["status"] != "in_force", m["title"]))
    risk = []
    if exposed := policy_impact.exposures(_optional_rows(client, *queries.policy_geography(sym))):
        shares = next(iter(exposed.values())).shares
        index = {c: (p, m) for c, p, m in _optional_rows(client, *queries.country_risk())}
        risk = [{"country": c, "share": s, "percentile": index[c][0], "month": index[c][1]}
                for c, s in sorted(shares.items(), key=lambda x: -x[1])
                if c in index and c != "United States" and s >= 0.05]
    return {"symbol": sym, "measures": measures, "country_risk": risk}


@router.get("/customer-text/{symbol}", response_model=models.CustomerTextResponse)
def customer_text(symbol: str, plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """The sentences of the latest 10-K's business section about customers and
    competitors, verbatim: what a summary of who buys, and why, is written from."""
    sym = symbol.strip().upper()
    rows = _rows(client, *queries.customer_text(sym))
    text, accession, filed = rows[0] if rows else ("", "", None)
    return {"symbol": sym, "text": text, "accession": accession, "filed": filed}


@router.get("/management/{symbol}", response_model=models.ManagementResponse)
def management(symbol: str, plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """Who runs the company and how they have done: the officers named in its
    insider filings, its revenue against its own forecasts, what it did with its
    cash, and the filings on changes of leadership. See `src/transform/management.py`."""
    from src.transform import management as m

    sym = symbol.strip().upper()

    def producer():
        filers = [m.Filer(*r) for r in _rows(client, *queries.officer_filers(sym))]
        photos = [m.Photo(*r) for r in _rows(client, *queries.officer_photos(sym))]
        guided = [(r[2], int(r[3]), int(r[4]), r[5], r[7], r[8], r[11])
                  for r in _rows(client, *queries.company_guidance(sym, limit=2000))
                  if r[0] == "revenue" and r[6] == "usd"]
        # A bank's operating cash flow moves with its loans and deposits.
        sic = _rows(client, "SELECT sic FROM company_profiles FINAL WHERE symbol = {symbol:String} LIMIT 1", {"symbol": sym})
        lender = bool(sic) and "6000" <= (sic[0][0] or "") < "6500"
        shares = _rows(client, "SELECT argMax(value, dt), max(dt) FROM metric_values WHERE symbol = {symbol:String} "
                               "AND metric = 'share_count_growth' AND isFinite(value) HAVING max(dt) >= today() - 400",
                       {"symbol": sym})
        narrative = _rows(client, *queries.company_narrative(sym))
        return models.ManagementResponse(
            symbol=sym, officers=m.officers(filers, photos, date.today()),
            insiders_sold=sum(f.sold for f in filers), insiders_bought=sum(f.bought for f in filers),
            filings=[{"filed": f, "url": u, "item": i or None, "summary": s or None}
                     for f, _, u, i, s in _rows(client, *queries.leadership_filings(sym))],
            forecasts=m.forecasts(guided, _rows(client, *queries.revenue_actuals(sym)), date.today()),
            cash=None if lender else m.cash(_rows(client, *queries.cash_flows(sym))),
            share_count_growth=shares[0][0] if shares else None,
            employees=narrative[0][1] if narrative else None, turnover=narrative[0][4] if narrative else None,
        ).model_dump(mode="json")

    return _cached(["management", sym], producer)


@router.get("/moat-text/{symbol}", response_model=models.CustomerTextResponse)
def moat_text(symbol: str, plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """The sentences of the latest 10-K on what keeps rivals out (its business
    section), then on what could let them in (its risk factors), verbatim."""
    sym = symbol.strip().upper()
    rows = _rows(client, *queries.moat_text(sym))
    text, accession, filed = rows[0] if rows else ("", "", None)
    return {"symbol": sym, "text": text, "accession": accession, "filed": filed}


@router.get("/earnings/{symbol}", response_model=models.EarningsResponse)
def earnings(symbol: str, limit: int = Query(24, le=60),
             plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """Quarterly EPS as filed, newest first, each with the date it was filed.

    Per-share figures are on today's share basis: a quarter filed before a
    split is divided by the ratio, so the series does not step where the share
    count did. `split_factor` says what was applied.

    This is otherwise the *reported* figure, from the company's own filing. It is not the
    "actual" a market-data vendor prints next to a consensus estimate: that one
    is generally adjusted — excluding impairments, stock compensation or a
    one-off tax charge — and the two can differ by a multiple. Meta's September
    2025 quarter is $1.05 here and $7.25 at the vendors, the difference being a
    one-time tax charge the company really did report.
    """
    from src.transform.eps_forecast import Quarter, expectations

    sym = symbol.strip().upper()
    sql, params = queries.earnings(sym, since=auth.history_floor(plan), limit=limit)
    rows = _rows(client, sql, params)
    quarters = [
        {"period_end": str(pe), "eps_diluted": epsd, "eps_basic": epsb,
         "net_income": ni, "revenue": rev, "filed": str(filed) if filed else None,
         "split_factor": factor or 1.0}
        for pe, epsd, epsb, ni, rev, filed, factor in rows
    ]
    # The day a quarter reached the public is its earnings release, where we
    # hold one: Everpure announced its August 2026 quarter in an 8-K on
    # August 26 and filed the 10-Q on September 4. A release is an SEC filing
    # carrying the quarter, so it is the earliest one — an enrichment, and a
    # failure here leaves the statement dates standing.
    try:
        released = {str(pe): str(at)[:10] for pe, _fp, at, *_ in
                    _rows(client, *queries.earnings_dates(sym, limit=max(limit, 12) + 8))}
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).warning("earnings %s: earnings-dates read failed", sym, exc_info=True)
        released = {}
    for q in quarters:
        r = released.get(q["period_end"])
        if r and (q["filed"] is None or r < q["filed"]):
            q["filed"] = r

    # What was expected of each quarter. The company's own guidance where it
    # published one; otherwise a forecast from its filed history, which is ours
    # to give away where a consensus is not.
    model = expectations([
        Quarter(period_end=q["period_end"],
                eps=q["eps_diluted"] if q["eps_diluted"] is not None else q["eps_basic"],
                filed=q["filed"])
        for q in quarters
    ])
    # What each quarter earned on the basis the market quotes, from the
    # company's own release. An enrichment like guidance: a failure here leaves
    # the filed figures standing rather than failing the read.
    try:
        adjusted = _adjusted_by_quarter(client, sym, quarters)
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).warning("earnings %s: adjusted EPS read failed", sym, exc_info=True)
        adjusted = {}
    for q in quarters:
        if q["period_end"] in adjusted:
            q["eps_adjusted"] = adjusted[q["period_end"]]

    # Guidance is an enrichment: if it is unavailable the quarters still go
    # out, with the model's expectation, rather than the whole read failing.
    try:
        guided = _guidance_by_quarter(
            client, sym, [q["period_end"] for q in quarters],
            actuals=[q["eps_diluted"] or q["eps_basic"] for q in quarters],
        )
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).warning("earnings %s: guidance read failed", sym, exc_info=True)
        guided = {}
    for q in quarters:
        if (g := guided.get(q["period_end"])) is not None:
            q["expected_eps"], q["expected_source"], q["expected_basis"] = g
        elif q["period_end"] in model:
            q["expected_eps"], q["expected_source"] = model[q["period_end"]], "model"

    return {"symbol": sym, "quarters": quarters}


#: How far a release's GAAP EPS may sit from the XBRL figure for the same
#: quarter and still be taken as the same number. A cent of rounding, or 2%.
_RECONCILE_TOLERANCE = 0.02


def _share_basis(client, symbol: str):
    """filed date -> what a per-share figure given then is divided by to be on
    today's share basis, as `queries.earnings` puts the filed EPS: the splits
    in effect since."""
    from datetime import date

    done = [(str(dt), ratio) for dt, ratio in _rows(client, *queries.splits(symbol)) if str(dt) <= str(date.today())]

    def factor(filed) -> float:
        out = 1.0
        for dt, ratio in done:
            if dt > str(filed):
                out *= ratio
        return out

    return factor


def _adjusted_by_quarter(client, symbol: str, quarters: list[dict]) -> dict:
    """{period_end: adjusted EPS} from the company's own earnings releases.

    A release is matched to the quarter that ended most recently before it was
    filed, and then **gated**: the GAAP EPS the release states must reconcile
    with the XBRL figure for that quarter. That single test proves the whole
    read — right release, right quarter, right column, right scale — and a
    release that fails it has its adjusted figure refused with it, rather than
    quietly attached to the wrong period.
    """
    from datetime import date

    def parsed(d: str) -> date:
        return date(int(d[0:4]), int(d[5:7]), int(d[8:10]))

    filed_eps = {q["period_end"]: (q["eps_diluted"] if q["eps_diluted"] is not None
                                   else q["eps_basic"]) for q in quarters}
    ends = sorted(filed_eps, reverse=True)

    by_release: dict[str, dict[str, float]] = {}
    for filed, basis, eps, _accession in _rows(client, *queries.eps_reported(symbol)):
        key = str(filed)
        by_release.setdefault(key, {})[basis] = eps

    out: dict[str, float] = {}
    if not by_release:
        return out
    factor = _share_basis(client, symbol)
    for filed, bases in by_release.items():
        adjusted, gaap = bases.get("non-gaap"), bases.get("gaap")
        if adjusted is None or gaap is None:
            continue  # no GAAP figure to gate on
        # The filed EPS is on today's share basis, so the release's must be.
        adjusted, gaap = adjusted / factor(filed), gaap / factor(filed)
        filed_on = parsed(filed)
        target = next((e for e in ends if parsed(e) <= filed_on
                       and (filed_on - parsed(e)).days <= _GUIDANCE_WINDOW_DAYS), None)
        if target is None or target in out:
            continue
        reference = filed_eps.get(target)
        if reference is None:
            continue
        if abs(gaap - reference) > max(_RECONCILE_TOLERANCE, abs(reference) * 0.02):
            continue  # the release does not reconcile; neither figure is used
        out[target] = adjusted
    return out


#: A release guides the quarter it is published INTO: filed after the previous
#: quarter ended and before the guided one does. Wider than a quarter to allow
#: for the weeks between a quarter ending and its results.
_GUIDANCE_WINDOW_DAYS = 130


#: A quarter's guidance more than this multiple of what the company actually
#: earns in a quarter is a full-year figure that the sentence mislabelled.
#: AbbVie's release names its second quarter and guides the year at $14.08 -
#: $14.28, against quarterly earnings around $2.
_QUARTER_PLAUSIBILITY = 3.0


def _guidance_by_quarter(client, symbol: str, period_ends: list[str],
                         actuals: list[float] | None = None) -> dict:
    """{period_end: (eps, "guidance", basis)} for quarters a company guided.

    A quarter-scope release names no period end, so it is matched to the first
    quarter that had not yet finished when the release was filed. Year-scope
    guidance is not matched to a quarter at all: a full-year number set against
    one quarter's actual would read as a vast miss every time.

    Reading prose leaves one failure the parser cannot catch on its own — a
    sentence that names a quarter while guiding the year — so a figure far
    larger than this company's own quarterly earnings is dropped here, where
    those earnings are at hand.
    """
    from datetime import date

    def parsed(d: str) -> date:
        return date(int(d[0:4]), int(d[5:7]), int(d[8:10]))

    scale = max((abs(a) for a in (actuals or []) if a is not None), default=None)
    ends = sorted(period_ends)
    out: dict[str, tuple[float, str, str]] = {}
    guided = [r for r in _rows(client, *queries.eps_guidance(symbol)) if r[1] == "quarter"]
    if not guided:
        return out
    factor = _share_basis(client, symbol)
    for filed, _scope, basis, low, high, _evidence in guided:
        # On the basis the actual is served on, before it is judged against it.
        eps = (low + high) / 2 / factor(filed)
        if scale and abs(eps) > _QUARTER_PLAUSIBILITY * max(scale, 0.25):
            continue
        filed_on = filed if isinstance(filed, date) else parsed(str(filed))
        target = next((e for e in ends if parsed(e) > filed_on
                       and (parsed(e) - filed_on).days <= _GUIDANCE_WINDOW_DAYS), None)
        # The query orders GAAP first, so the first match for a quarter wins.
        if target and target not in out:
            out[target] = (eps, "guidance", basis)
    return out


@router.get("/holders/{symbol}", response_model=models.HoldersResponse)
def holders(symbol: str, limit: int = Query(25, le=100),
            plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    sql, params = queries.holders(symbol, limit)
    rows = _rows(client, sql, params)
    out: dict = {"symbol": symbol.upper(), "period": None, "prior_period": None, "filers": 0, "holders": []}
    for name, cik, shares, value, pct, before, period, prior, filers in rows:
        out["period"], out["filers"] = str(period), int(filers)
        out["prior_period"] = str(prior) if prior else None
        out["holders"].append({"name": name, "cik": cik, "shares": shares, "value": value,
                               "portfolio_pct": pct, "shares_prior": before})
    return out


@router.get("/holder-changes/{symbol}", response_model=models.HolderChangesResponse)
def holder_changes(symbol: str, limit: int = Query(3, ge=1, le=25),
                   plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """Who moved the institutional flow: the filers that added or cut the most
    shares between the settled quarter and the one before (Form 13F)."""
    out: dict = {"symbol": symbol.upper(), "period": None, "prior_period": None,
                 "source": "SEC EDGAR Form 13F", "buyers": [], "sellers": []}
    for side, direction in (("buyers", "up"), ("sellers", "down")):
        for name, cik, now, before, held, held_prior, period, prior in _rows(
                client, *queries.holder_changes(symbol, direction, limit)):
            change = float(now) - float(before)
            if (change > 0) != (side == "buyers"):
                continue  # fewer movers than the limit: the other side's rows
            out["period"], out["prior_period"] = str(period), str(prior)
            out[side].append({"name": name, "cik": int(cik) if cik else None,
                              "shares": float(now), "shares_prior": float(before),
                              "change": change, "new_position": bool(held) and not held_prior,
                              "exited": not held and bool(held_prior)})
    return out


@router.get("/benchmarks/institutional-flow", response_model=models.FlowBenchmarkResponse)
def flow_benchmark(plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """The S&P 500's net institutional flow in its latest settled quarter: the
    median and middle half, as a percentage of each company's shares, among
    13F filers that reported both quarters (`institutional_net_flow_pct`)."""
    rows = _rows(client, *queries.flow_benchmark())
    period, as_of, n, med, p25, p75 = rows[0] if rows else (None, None, 0, None, None, None)
    num = lambda x: None if x is None or (isinstance(x, float) and math.isnan(x)) else round(float(x), 4)  # noqa: E731
    has = period is not None and int(n or 0) > 0
    return {"index": "S&P 500", "period": str(period) if has else None,
            "members_as_of": str(as_of) if as_of else None, "companies": int(n or 0) if has else 0,
            "median_pct": num(med) if has else None, "p25_pct": num(p25) if has else None,
            "p75_pct": num(p75) if has else None,
            "source": "SEC EDGAR Form 13F",
            "membership_source": "Vanguard 500 Index Fund holdings, SEC Form N-PORT"}


#: The snapshot's text columns; every other column is a number.
_SNAPSHOT_TEXT = ("symbol", "price_source", "forward_revenue_source", "rote_basis", "book_lens_cohort")


@router.get("/market-snapshot", response_model=models.MarketSnapshotResponse)
def market_snapshot(symbols: str = Query(..., description="Comma-separated, at most 50"),
                    plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """Each symbol's latest resellable close and the valuation at it, for every
    plan: IEX (ten sessions), else SEC fails-to-deliver (45 days), else the 13F
    mark (120 days); never a vendor's bar. A mutual fund, which has no exchange
    price, is given its NAV as filed on N-PORT."""
    syms = [x.strip().upper() for x in symbols.split(",") if x.strip()]
    if len(syms) > 50:
        raise HTTPException(400, "at most 50 symbols")
    num = lambda x: None if x is None or (isinstance(x, float) and math.isnan(x)) else float(x)  # noqa: E731
    items = {}
    for row in _rows(client, *queries.market_snapshot(syms)):
        r = dict(zip(queries.MARKET_SNAPSHOT_COLUMNS, row))
        items[r["symbol"]] = {k: (str(v) if k in ("as_of", "price_date") and v is not None
                                  else (v or "") if k in _SNAPSHOT_TEXT
                                  else num(v)) for k, v in r.items()}
        if items[r["symbol"]].get("split_factor") is None:
            items[r["symbol"]]["split_factor"] = 1.0
    unpriced = [s for s in syms if not (s in items and items[s]["price"] is not None)]
    navs = _rows(client, *queries.latest_fund_navs(unpriced)) if unpriced else []
    for sym, as_of, nav in navs:
        # The same bound as a 13F mark: an N-PORT NAV older than that is no
        # current price for the fund.
        if nav and (date.today() - as_of).days <= market_snapshot_tx.MARK_DAYS:
            items[sym] = {"symbol": sym, "price": float(nav), "price_date": str(as_of),
                          "price_source": "nport_nav"}
    out = [items[s] for s in syms if s in items]
    iex = any(i.get("price_source") == "iex" for i in out)
    return {"items": out, "attribution": iex_hist.ATTRIBUTION if iex else None,
            "license": iex_hist.LICENSE if iex else None}


@router.get("/eod/{symbol}", response_model=models.EodResponse)
def eod(symbol: str, frm: str = Query(..., alias="from"), to: str = Query(...),
        sources: list[str] | None = Query(None),
        plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """End-of-day bars.

    Filtered to the price feeds this key is licensed to receive. Bars we hold
    under an internal-use-only licence back our own products and are withheld
    from customer keys — when that happens the response carries a `license`
    block saying so, so an empty series is never mistaken for missing coverage.

    `sources` (repeatable) narrows the feeds further, e.g. `sources=iex` for
    the redistributable IEX bars only. It can narrow a licence, never widen it.
    """
    allowed = licensing.servable_eod_sources(plan)
    if sources:
        sources = [x for x in sources if allowed is None or x in allowed]
    else:
        sources = allowed
    since = auth.history_floor(plan)
    sql, params = queries.eod(symbol, frm, to, since=since, sources=sources)
    rows = _rows(client, sql, params)

    notice = None
    if allowed is not None:
        wsql, wparams = queries.eod_withheld_count(symbol, frm, to, since=since,
                                                   sources=allowed)
        withheld = _rows(client, wsql, wparams)
        notice = licensing.withheld_notice(plan, withheld[0][0] if withheld else 0)

    bars = [{"dt": str(dt), "open": o, "high": h, "low": lo, "close": c, "volume": vol,
             "adj_close": ac, "source": src} for dt, o, h, lo, c, vol, ac, src in rows]
    credit = {}
    if any(b["source"] == iex_hist.SOURCE for b in bars):
        credit = {"attribution": iex_hist.ATTRIBUTION, "attribution_url": iex_hist.ATTRIBUTION_URL}
    return {"symbol": symbol.upper(), "bars": bars, "license": notice, **credit}


def _own_cap(client, symbol: str) -> float | None:
    rows = _rows(client, "SELECT argMax(value, dt) FROM metric_values WHERE metric = 'market_cap' "
                         "AND symbol = {symbol:String}", {"symbol": symbol})
    return rows[0][0] if rows and rows[0][0] else None


@router.get("/peers/{symbol}", response_model=models.PeersResponse)
def peers(symbol: str, limit: int = Query(10, le=50),
          plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """Comparable companies, by what they do, their SIC industry and size.

    Derived from filings rather than asserted: the business is the description
    the company files, the industry the code it files under and the size its
    market cap — all public domain, and the ordering reproducible by anyone
    holding the same data. Each peer says which of these put it on the list.
    """
    sym = symbol.strip().upper()
    # The subject's own classification, read directly — deriving it from the
    # first peer would label every peer "same industry" whenever the top match
    # came from the sector filler.
    ident = _rows(client, *queries.peer_identity(sym))
    own_sic, own_industry = (ident[0][0], ident[0][1]) if ident else ("", "")
    # Ranked by peer code (sic_overrides.peer_code): a listed miner's peers by
    # code are the other miners, not the lenders sharing its filed 6199. The
    # filed SIC is what each row serves.
    own_code = sic_overrides.peer_code(ident[0][3], own_sic) if ident else ""

    def coded(rows: list[dict]) -> list[dict]:
        return [dict(r, filed_sic=r["sic"], sic=sic_overrides.peer_code(r.get("cik"), r["sic"]))
                for r in rows]

    from src.transform.business_peers import merge_peers

    cols = ("symbol", "name", "sic", "industry", "sector", "market_cap", "cik")
    left_out = peer_lists.get(client)
    sql, params = queries.peers(sym, limit=max(limit * 3, 30), left_out=left_out)
    sic_rows = [dict(zip(cols, r)) for r in _rows(client, sql, params)]
    own_cap = _own_cap(client, sym)
    try:
        biz_rows = [dict(zip((*cols, "similarity"), r))
                    for r in _rows(client, *queries.business_peers(
                        sym, own_cap=own_cap, left_out=left_out))]
    except Exception as exc:  # noqa: BLE001 - before the first build the table is absent
        if not _table_missing(exc):
            raise
        biz_rows = []
    try:
        named_rows = [dict(zip((*cols, "named", "mentions"), r))
                      for r in _rows(client, *queries.named_competitors(
                          sym, own_cap=own_cap, left_out=left_out))]
    except Exception as exc:  # noqa: BLE001 - before the first build the table is absent
        if not _table_missing(exc):
            raise
        named_rows = []
    merged = merge_peers(own_code, coded(sic_rows), coded(biz_rows), limit, own_cap=own_cap,
                         named_rows=coded(named_rows))
    return {
        "symbol": sym,
        "sic": own_sic,
        "industry": own_industry,
        "peers": [{"symbol": r["symbol"], "name": r["name"], "sic": r["filed_sic"],
                   "industry": r["industry"], "sector": r["sector"],
                   "market_cap": r["market_cap"],
                   "same_industry": bool(r["sic"]) and r["sic"] == own_code,
                   "basis": r["basis"], "similarity": r.get("similarity")}
                  for r in merged],
        "attribution": licensing.valuation_attribution(["market_cap"]),
    }


@router.get("/events/{symbol}", response_model=models.EventsResponse)
def events(symbol: str, limit: int = Query(25, le=200),
           plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """Material events from the company's Form 8-K filings, newest first.

    Not news — the events a company was legally obliged to announce, named in
    the SEC's own wording. Public domain, so unlike a newswire it may be resold.
    """
    sym = symbol.strip().upper()
    sql, params = queries.events(sym, limit=limit)
    rows = _rows(client, sql, params)
    return {"symbol": sym,
            "events": [{"filed": str(f), "period": str(p or ""),
                        "accepted_at": str(a or ""), "items": i,
                        "url": u, "accession": acc}
                       for f, p, a, i, u, acc in rows]}


_EARNINGS_SOURCE = ("SEC EDGAR: Form 8-K Item 2.02 and 10-Q/10-K acceptance times; "
                    "projections carry the same quarter a year earlier forward")


@router.get("/earnings-calendar", response_model=models.EarningsCalendarResponse)
def earnings_calendar(start: str = Query(..., alias="from"), end: str = Query(..., alias="to"),
                      symbols: str | None = None,
                      plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """Earnings releases between two dates, from SEC filings.

    Reported dates are when the results were filed; the rest are projected
    from each company's own reporting rhythm and say so. Public domain, so
    unlike a vendor calendar it may be resold.
    """
    try:
        lo, hi = date.fromisoformat(start), date.fromisoformat(end)
    except ValueError:
        raise HTTPException(422, "from and to must be YYYY-MM-DD") from None
    if (hi - lo).days > 400 or hi < lo:
        raise HTTPException(422, "the range must run forwards and span at most 400 days")
    syms = [s.strip().upper() for s in symbols.split(",") if s.strip()] if symbols else None
    rows = _rows(client, *queries.earnings_calendar(lo.isoformat(), hi.isoformat(), syms))
    return {"start": lo.isoformat(), "end": hi.isoformat(), "source": _EARNINGS_SOURCE,
            "dates": [{"symbol": s, "name": n or "", "date": str(d), "session": ses,
                       "status": st, "period_end": str(p), "fiscal_period": fp,
                       "basis_released": "" if not b or str(b) == "1970-01-01" else str(b),
                       "market_cap": mc or None}
                      for s, d, ses, st, p, fp, b, n, mc in rows]}


@router.get("/earnings-dates/{symbol}", response_model=models.EarningsDatesResponse)
def earnings_dates(symbol: str, limit: int = Query(12, le=80),
                   plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """A company's earnings releases as filed, newest first, and the next ones
    projected from its reporting rhythm."""
    sym = symbol.strip().upper()
    hist = _rows(client, *queries.earnings_dates(sym, limit=limit))
    nxt = _rows(client, *queries.earnings_next(sym))
    return {"symbol": sym,
            "next": [{"period_end": str(p), "fiscal_period": fp, "expected_date": str(d),
                      "session": ses, "method": m, "basis_period_end": str(bp),
                      "basis_released": str(br)} for p, fp, d, ses, m, bp, br in nxt],
            "history": [{"period_end": str(p), "fiscal_period": fp, "released_at": str(t),
                         "session": ses, "form": f, "accession": a, "inferred_period": bool(i)}
                        for p, fp, t, ses, f, a, i in hist]}


@router.get("/earnings-reactions/{symbol}", response_model=models.EarningsReactionsResponse)
def earnings_reactions(symbol: str, limit: int = Query(4, ge=1, le=8),
                       plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """How the stock traded after its latest earnings releases: the close 1, 5
    and 21 trading days after the last close before the news, against SPY over
    the same days (`transform/earnings_reactions.py`). A foreign filer's
    quarters are dated by the 6-K that reported them. Every input is a filing
    or an IEX close, so every plan may receive it, with IEX's credit."""
    from src.transform import earnings_reactions as er

    sym = symbol.strip().upper()
    filed = [{"period_end": pe, "fiscal_period": fp, "release_date": rd, "session": ses, "form": f}
             for pe, fp, rd, ses, f in _rows(client, *queries.earnings_releases_latest(sym, limit))]
    six_k = er.six_k_releases(_rows(client, *queries.six_k_quarters(sym, limit)))
    releases = er.merge_releases(filed, six_k, limit)
    closes: dict[str, list] = {sym: [], "SPY": []}
    split_rows: list = []
    if releases:
        frm = min(r["release_date"] for r in releases) - timedelta(days=10)
        for s, dt, close in _rows(client, *queries.iex_closes([sym, "SPY"], frm, date.today())):
            closes.setdefault(s, []).append((dt, close))
        split_rows = [(dt, amt) for dt, amt in _rows(client, *queries.splits(sym))]
    out = [er.measure(r, closes[sym], closes["SPY"], split_rows) for r in releases]
    iso = (lambda v: v.isoformat() if isinstance(v, date) else v)  # noqa: E731
    nxt = _rows(client, *queries.earnings_next(sym))
    return {
        "symbol": sym,
        "as_of": iso(closes["SPY"][-1][0]) if closes["SPY"] else None,
        "horizons": list(er.HORIZONS),
        "releases": [{k: iso(v) for k, v in r.items()} for r in out],
        "average": er.average(out),
        "next": {"expected_date": iso(nxt[0][2]), "session": nxt[0][3]} if nxt else None,
        "attribution": iex_hist.ATTRIBUTION, "attribution_url": iex_hist.ATTRIBUTION_URL,
    }


_RISK_PROFILE_MAX_SYMBOLS = 60
_RISK_PROFILE_LOOKBACK_DAYS = 200
_RISK_PROFILE_TTL = 600


@router.get("/risk-profile", response_model=models.RiskProfileResponse,
            response_model_exclude_unset=True)
def risk_profile(symbols: str = Query(..., description="Comma-separated tickers, at most 60"),
                 benchmark: str = Query("SPY"), against: str | None = Query(None),
                 plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """Returns, volatility, beta against `benchmark`, and drawdown for each
    symbol, from split-adjusted IEX closes (`transform/risk_profile.py`); with
    `against`, also each symbol's correlation to that one. A symbol with no
    closes is a row of nulls. Every input is an IEX close, so every plan may
    receive it, with IEX's credit."""
    from src.transform import risk_profile as rp

    syms = list(dict.fromkeys(s.strip().upper() for s in symbols.split(",") if s.strip()))
    if not syms:
        raise HTTPException(422, "symbols must name at least one ticker")
    if len(syms) > _RISK_PROFILE_MAX_SYMBOLS:
        raise HTTPException(422, f"at most {_RISK_PROFILE_MAX_SYMBOLS} symbols")
    bench = benchmark.strip().upper() or "SPY"
    other = against.strip().upper() if against and against.strip() else None
    today = date.today()

    def produce() -> dict:
        wanted = list(dict.fromkeys([*syms, bench, *([other] if other else [])]))
        closes: dict[str, list] = {s: [] for s in wanted}
        frm = today - timedelta(days=_RISK_PROFILE_LOOKBACK_DAYS)
        for s, dt, close in _rows(client, *queries.iex_closes(wanted, frm, today)):
            closes.setdefault(s, []).append((dt, close))
        adjusted = {s: rp.split_adjust(closes[s], [(dt, amt) for dt, amt in
                                                   _rows(client, *queries.splits(s))])
                    if closes[s] else [] for s in wanted}
        rows = []
        for s in syms:
            row = rp.profile(adjusted[s], adjusted[bench],
                             adjusted[other] if other else None)
            row["as_of"] = row["as_of"].isoformat() if row["as_of"] else None
            rows.append({"symbol": s, **row})
        return {"rows": rows, "benchmark": bench, "attribution": iex_hist.ATTRIBUTION,
                "attribution_url": iex_hist.ATTRIBUTION_URL}

    return _cached(["risk-profile", today.isoformat(), tuple(sorted(syms)), bench, other],
                   produce, ttl=_RISK_PROFILE_TTL)


_OVERLAP_MIN_SYMBOLS, _OVERLAP_MAX_SYMBOLS = 2, 8
_OVERLAP_TTL = 600
_OVERLAP_PRICE_DAYS = 365


def _optional_rows(client, sql: str, params: dict) -> list[tuple]:
    """Rows of a table that may not be built yet (segment_markets,
    description_terms): none until it is."""
    try:
        return _rows(client, sql, params)
    except Exception as exc:  # noqa: BLE001 - only a missing table is tolerated
        if not _table_missing(exc):
            raise
        return []


def _usd_rates(client, years: dict[int, tuple[str, date]]) -> dict[int, float | None]:
    """{cik: US dollars per unit of its reporting currency, the average over
    the fiscal year ended then}. None when we hold no rate."""
    foreign = {c: y for c, y in years.items() if y[0] and y[0] != "USD"}
    out: dict[int, float | None] = {c: 1.0 for c in years if c not in foreign}
    if not foreign:
        return out
    from src.transform.fx import load_from_clickhouse
    try:
        fx = load_from_clickhouse(client)
    except Exception:  # noqa: BLE001 - no dollars, but the shares stand
        logging.getLogger(__name__).warning("compare-overlap: no FX rates", exc_info=True)
        return out | dict.fromkeys(foreign)
    for cik, (ccy, end) in foreign.items():
        conv = fx.to_usd(1.0, ccy, end.isoformat(), (end - timedelta(days=364)).isoformat())
        out[cik] = conv[0] if conv and conv[0] else None
    return out


def _compare_overlap(client, syms: list[str]) -> dict:
    from itertools import combinations

    from src.transform import compare_overlap as co
    from src.transform import risk_profile as rp
    from src.transform import segment_markets

    cik_of = {s: int(c) for s, c in _rows(client, *queries.overlap_ciks(syms)) if c}
    ciks = sorted(set(cik_of.values()))
    mapping: dict[int, dict[tuple[str, str], str]] = {}
    years: dict[int, dict] = {}
    usd: dict[int, float | None] = {}
    named: dict[tuple[int, int], int] = {}
    named_built: set[int] = set()
    docs: dict[int, str] = {}
    if ciks:
        for cik, kind, label, market in _optional_rows(
                client, *queries.overlap_market_labels(ciks)):
            mapping.setdefault(int(cik), {})[(kind, label)] = market
        years = segment_markets.read_years(
            _optional_rows(client, *queries.overlap_annual_breakdown(ciks)))
        usd = _usd_rates(client, {c: (y["currency"], y["period_end"]) for c, y in years.items()})
        named = {(int(c), int(k)): int(m)
                 for c, k, m in _rows(client, *queries.overlap_named(ciks))}
        named_built = {int(c) for (c,) in _rows(client, *queries.overlap_named_built(ciks))}
        docs = co.issuer_descriptions(_rows(client, *queries.overlap_descriptions(ciks)))

    companies = []
    for s in syms:
        cik = cik_of.get(s)
        year = years.get(cik)
        geo = year["splits"].get("geography") if year else None
        c = co.company_entry(
            s, cik, segment_markets.annual_split(year), mapping.get(cik, {}),
            (year["period_end"], [(i["name"], i["revenue"]) for i in geo["items"]])
            if geo else None, usd.get(cik))
        if c["status"] == "pending":
            # Its lines are matched to markets when someone asks for AI, never by a page load.
            c["status"] = "unmapped"
        companies.append(c)

    filers: dict[str, dict] = {}
    for s, quarter, n in _rows(client, *queries.overlap_filers(syms)):
        filers.setdefault(s, {})[quarter] = int(n)
    has = {s: co.reported_quarters(filers.get(s, {})) for s in syms}
    holders: dict[tuple[str, str], dict | None] = {}
    for a, b in combinations(syms, 2):
        quarter = co.common_quarter(has[a], has[b])
        if quarter is None:
            holders[(a, b)] = None
            continue
        na, nb, both = _rows(client, *queries.overlap_holders(a, b, quarter))[0]
        holders[(a, b)] = co.holders_entry(int(na), int(nb), int(both), quarter)

    today = date.today()
    raw: dict[str, list] = {s: [] for s in syms}
    for s, dt, close in _rows(client, *queries.iex_closes(
            syms, today - timedelta(days=_OVERLAP_PRICE_DAYS), today)):
        raw.setdefault(s, []).append((dt, close))
    closes = {s: rp.split_adjust(raw[s], [(dt, amt) for dt, amt in
                                          _rows(client, *queries.splits(s))])
              if raw[s] else [] for s in syms}

    etfs: dict[str, dict[str, tuple[str, float]]] = {}
    for fund, name, s, pct in _rows(client, *queries.overlap_etfs(syms)):
        if pct is not None:
            etfs.setdefault(s, {})[fund] = (name, float(pct))

    df: dict[str, int] = {}
    n_docs = 0
    terms = sorted(co.description_terms(docs))
    if terms:
        for term, n, total in _optional_rows(client, *queries.description_frequencies(terms)):
            df[term] = int(n)
            n_docs = max(n_docs, int(total))

    pairs = co.build_pairs(companies, holders=holders, closes=closes, named=named,
                           named_built=named_built, etfs=etfs,
                           docs=docs, df=df, n_docs=n_docs)
    return {"companies": companies, "pairs": pairs, "attribution": iex_hist.ATTRIBUTION,
            "attribution_url": iex_hist.ATTRIBUTION_URL}


@router.get("/compare-overlap", response_model=models.CompareOverlapResponse)
def compare_overlap(symbols: str = Query(..., description="Comma-separated tickers, 2 to 8"),
                    plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """How much each pair of companies overlaps: markets and regions they
    earn in, institutions holding both, how their prices move together,
    whether either names the other a competitor, ETFs holding both, and how
    alike their business descriptions read (`transform/compare_overlap.py`).

    Companies and pairs come in symbol order, whatever order was asked. A
    company whose segment labels have no market yet is "unmapped": reading
    them takes a model, which waits for someone to ask (`POST /ai/refresh`).

    Correlation is computed from IEX closes, hence IEX's credit."""
    syms = sorted(dict.fromkeys(s.strip().upper() for s in symbols.split(",") if s.strip()))
    if not _OVERLAP_MIN_SYMBOLS <= len(syms) <= _OVERLAP_MAX_SYMBOLS:
        raise HTTPException(422, f"between {_OVERLAP_MIN_SYMBOLS} and {_OVERLAP_MAX_SYMBOLS} "
                                 "distinct symbols")
    # Not kept while one is unmapped: the press that maps it shows at once.
    return _cached(["compare-overlap", tuple(syms)], lambda: _compare_overlap(client, syms),
                   ttl=_OVERLAP_TTL,
                   keep=lambda r: all(c["status"] != "unmapped" for c in r["companies"]))


_GUIDANCE_SOURCE = ("SEC EDGAR: the earnings release furnished under Form 8-K Item 2.02 "
                    "(EX-99). The company's own outlook, not analyst consensus.")


def _year_ago(actuals: dict[str, list[tuple[date, float]]], scope: str, end: date) -> float | None:
    """Filed revenue for the period one year before `end`.

    A quarter matches the quarter a year back, a little over three weeks
    either side: guided periods are dated to the month end and 52/53-week
    years close up to a week either side of it. A fiscal year takes the
    latest filed year ending 300-430 days before `end`, because a guide's
    stated end and the filed year-end can sit a month apart: Aehr's fiscal
    2027 guide ends 2027-06-30 (June 25, rolled), its fiscal 2026 closed
    2026-05-29."""
    if scope != "quarter":
        years = [(pe, v) for pe, v in actuals.get("annual", [])
                 if 300 <= (end - pe).days <= 430]
        return max(years)[1] if years else None
    series = actuals.get("quarterly", [])
    target = date(end.year - 1, end.month, min(end.day, 28))
    best = min(series, key=lambda pv: abs((pv[0] - target).days), default=None)
    return best[1] if best and abs((best[0] - target).days) <= 24 else None


_DILUTION_KIND = {"common_stock": "New shares", "at_the_market": "At-the-market program",
                  "convertible": "Convertible", "warrants": "Warrants"}


def chart_events_from(sym: str, since: str, earnings_rows, guidance_rows,
                      dilution_rows) -> list[dict]:
    """Earnings releases (with the outlook each stated), guidance from other
    filings, and dilutive share sales, oldest first. Pure: the route feeds it
    rows."""
    from src.api.discover import filing_url

    by_acc: dict[str, list[dict]] = {}
    filed_of: dict[str, tuple[str, str]] = {}
    for (metric, _basis, scope, _fy, _fq, pend, unit, low, high, plow, phigh,
         filed, acc, url, _ev) in guidance_rows:
        by_acc.setdefault(acc, []).append(
            {"metric": metric, "scope": scope, "period_end": str(pend), "unit": unit,
             "low": low, "high": high, "prior_low": plow, "prior_high": phigh})
        filed_of[acc] = (str(filed), url)

    events: list[dict] = []
    for pend, fperiod, released, _ses, form, acc, _inf in earnings_rows:
        day = str(released)[:10]
        if day < since:
            continue
        # fiscal_period is the filer's "Q" or "FY", which says nothing alone.
        span = "Year" if fperiod == "FY" else "Quarter"
        events.append({"date": day, "kind": "earnings", "title": "Earnings release",
                       "detail": f"{span} ended {pend}" + (f" · Form {form}" if form else ""),
                       "accession": acc,
                       "url": filed_of.get(acc, ("", ""))[1],
                       "guidance": by_acc.pop(acc, [])})
    for acc, figures in by_acc.items():
        day, url = filed_of[acc]
        if day >= since:
            events.append({"date": day, "kind": "guidance", "title": "Guidance update",
                           "detail": "Outside an earnings release", "accession": acc,
                           "url": url, "guidance": figures})
    for filed, kind, _conf, headline, cik, acc in dilution_rows:
        events.append({"date": str(filed), "kind": "dilution",
                       "title": _DILUTION_KIND.get(kind, kind), "detail": headline or "",
                       "accession": acc, "url": filing_url(cik, acc), "guidance": []})
    events.sort(key=lambda e: e["date"])
    return events


@router.get("/chart-events/{symbol}", response_model=models.ChartEventsResponse)
def chart_events(symbol: str, since: str | None = None,
                 plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """What a chart marks on its timeline: earnings releases with the outlook
    each gave, guidance from other filings, and new share issues. All from SEC
    filings; the share-issue rows are a classifier's reading of them and carry
    its resale condition."""
    sym = symbol.strip().upper()
    since = since or (date.today() - timedelta(days=365 * 10)).isoformat()
    try:
        date.fromisoformat(since)
    except ValueError:
        raise HTTPException(400, "since must be YYYY-MM-DD") from None
    earnings = _rows(client, *queries.earnings_dates(sym, limit=80))
    guidance = _rows(client, *queries.company_guidance(sym))
    dilution = _rows(client, *queries.dilution_filings(sym, since))
    events = chart_events_from(sym, since, earnings, guidance, dilution)
    restricted = any(e["kind"] == "dilution" for e in events)
    return {"symbol": sym, "since": since, "events": events,
            "use_restriction": (licensing.use_restriction("eightk_classifications")
                                if restricted else None)}


@router.get("/guidance/{symbol}", response_model=models.GuidanceResponse)
def guidance(symbol: str, plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """Revenue, EBITDA, free-cash-flow and gross-margin guidance from the company's earnings
    releases: the current outlook for each period not yet reported, and every
    statement before it, with the revision each made."""
    sym = symbol.strip().upper()
    rows = _rows(client, *queries.company_guidance(sym))
    actuals: dict[str, list[tuple[date, float]]] = {}
    for ptype, pend, value in _rows(client, *queries.revenue_actuals(sym)):
        actuals.setdefault(ptype, []).append((pend, float(value)))
    last_reported = max((p for p, _ in actuals.get("quarterly", [])), default=None)

    figures = []
    for (metric, basis, scope, fy, fq, pend, unit, low, high, plow, phigh,
         filed, acc, url, ev) in rows:
        mid = (low + high) / 2
        fig = {"metric": metric, "basis": basis, "scope": scope, "fiscal_year": int(fy),
               "fiscal_quarter": int(fq), "period_end": str(pend), "unit": unit,
               "low": low, "high": high, "mid": mid, "prior_low": plow, "prior_high": phigh,
               "revision": None, "year_ago": None, "implied_growth": None,
               "filed": str(filed), "accession": acc, "url": url, "evidence": ev,
               "_end": pend}
        if metric == "revenue":
            base = _year_ago(actuals, scope, pend)
            if base:
                fig["year_ago"] = base
                fig["implied_growth"] = (mid / base - 1) * 100
        elif metric == "revenue_growth":
            fig["implied_growth"] = mid
        figures.append(fig)

    # Revisions: each statement against the one before it for the same period.
    # Rows are newest first, so the previous statement is the next one down.
    # A December filer's fourth quarter and its year both end on 31 December:
    # without the scope they were one series, so only one of them was current
    # and the quarter's outlook was "revised" against the year's (Vertiv's
    # fourth-quarter sales read as a 68% cut).
    by_key: dict[tuple, list[dict]] = {}
    for f in figures:
        by_key.setdefault((f["metric"], f["basis"], f["scope"], f["period_end"]), []).append(f)
    for series in by_key.values():
        for newer, older in zip(series, [*series[1:], None], strict=True):
            ref = (older["mid"] if older else
                   (newer["prior_low"] + newer["prior_high"]) / 2
                   if newer["prior_low"] is not None and newer["prior_high"] is not None else None)
            if ref is None:
                continue
            if newer["unit"] == "pct":
                newer["revision"] = newer["mid"] - ref
            elif ref:
                newer["revision"] = newer["mid"] / abs(ref) - 1 if ref > 0 else None

    current = [series[0] for series in by_key.values()
               if last_reported is None or series[0]["_end"] > last_reported + timedelta(days=20)]
    current.sort(key=lambda f: (f["period_end"], f["metric"]))
    strip = lambda f: {k: v for k, v in f.items() if k != "_end"}  # noqa: E731
    return {"symbol": sym, "source": _GUIDANCE_SOURCE,
            "current": [strip(f) for f in current], "history": [strip(f) for f in figures]}


_DEALS_SOURCE = ("SEC EDGAR: Form 8-K Items 1.01 (agreement), 2.01 (completion) and 3.02 "
                 "(shares issued as consideration).")
#: An announcement with no completion after this long is not treated as pending:
#: most deals close within a year, and one that has not is stale or dead.
_PENDING_DAYS = 540


def _deal_key(name: str) -> str:
    """"Anysphere, Inc." -> "anysphere": enough to pair an announcement with
    its completion."""
    words = re.findall(r"[a-z0-9]+", name.lower())
    return words[0] if words else ""


@router.get("/deals/{symbol}", response_model=models.DealsResponse)
def deals(symbol: str, plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """Acquisitions and disposals from the company's 8-Ks, each marked pending
    (announced, not yet completed) or unreflected (completed after the latest
    balance sheet, so the filed statements do not include it yet)."""
    sym = symbol.strip().upper()
    rows = _rows(client, *queries.corporate_deals(sym))
    bs = _rows(client, *queries.latest_balance_sheet(sym))
    as_of, bs_filed = (bs[0][0], bs[0][1]) if bs else (None, None)
    cols = ("accession", "filed", "item", "status", "role", "counterparty", "agreement",
            "consideration", "consideration_basis", "cash", "contingent", "shares_issued",
            "per_share", "form", "evidence", "url")
    out = [dict(zip(cols, r, strict=True)) for r in rows]
    today = date.today()
    for d in out:
        filed = d["filed"]
        if d["status"] == "announced":
            key = _deal_key(d["counterparty"])
            closed = any(o["status"] == "completed" and o["filed"] >= filed
                         and (not key or _deal_key(o["counterparty"]) == key) for o in out)
            d["pending"] = not closed and (today - filed).days <= _PENDING_DAYS
        d["unreflected"] = d["status"] == "completed" and as_of is not None and filed > as_of
        d["in_share_count"] = d["status"] == "completed" and bs_filed is not None \
            and filed <= bs_filed
    for d in out:
        d["filed"] = str(d["filed"])
    return {"symbol": sym, "source": _DEALS_SOURCE,
            "balance_sheet_as_of": str(as_of) if as_of else None,
            "balance_sheet_filed": str(bs_filed) if bs_filed else None, "deals": out}


#: What `queries.sentiment_components` reads: vendor EOD bars' analytics and
#: Cboe's delayed options quotes, neither resellable.
_SENTIMENT_INPUTS = ("price_analytics", "options_sentiment")


def _refuse_sentiment_inputs(plan) -> None:
    """403 for a plan that may not receive the per-stock sentiment inputs, as
    `market_fear_greed` refuses the market-wide gauge built from the same feeds."""
    for dataset in _SENTIMENT_INPUTS:
        if not licensing.servable_dataset(plan, dataset):
            raise HTTPException(403, licensing.dataset_refusal(dataset))


@router.get("/fear-greed/{symbol}", response_model=models.FearGreedResponse)
def fear_greed(symbol: str, days: int = Query(400, le=2000),
               plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """A per-stock Fear & Greed score, 0-100, with the components behind it.

    A translation of CNN's index rather than a copy: four of its seven
    indicators are market aggregates with no single-stock meaning. What carries
    over is the part that makes it work — every component is scored against ITS
    OWN recent normal, so 40% volatility is unremarkable for one company and a
    panic for another.

    Not redistributable: the inputs are vendor EOD bars and Cboe delayed quotes.
    """
    from src.api import fear_greed as FG

    _refuse_sentiment_inputs(plan)
    sym = symbol.strip().upper()
    sql, params = queries.sentiment_components(sym, days=days)
    rows = _rows(client, sql, params)
    fields = ["rsi_14", "volatility_30d", "volatility_1y", "pct_off_52w_high",
              "pct_above_52w_low", "price_vs_sma_50", "price_vs_sma_200",
              "momentum_12_1", "return_1m", "return_3m", "avg_dollar_volume_30d",
              "put_call_volume", "put_call_oi", "iv_atm_put", "iv_atm_call",
              "iv_skew"]
    series = [
        {"dt": str(r[0]), **{name: (float(v) if v is not None else None)
                             for name, v in zip(fields, r[1:])}}
        for r in rows
    ]
    out = FG.compose(series)
    return {
        "symbol": sym,
        "score": out.score,
        "label": out.label,
        "components": [c.__dict__ for c in out.components],
        "missing": out.missing,
        "confidence": out.confidence,
        "history": FG.history_scores(series),
        "redistributable": False,
    }


def _market_today() -> date:
    """The US market's calendar date, which is what a session is dated by."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    return datetime.now(ZoneInfo("America/New_York")).date()


_MARKET_FG_SURVIVORSHIP = ("Breadth and strength before 2024 use today's listed stocks, "
                           "so they overstate survivors.")
_MARKET_FG_OPTIONS = ("Options positioning is left out: its source stopped allowing "
                      "our requests in November 2026.")


@router.get("/market/fear-greed", response_model=models.MarketFearGreedResponse)
def market_fear_greed(days: int = Query(400, ge=1, le=4000),
                      gspc: float | None = None, vix: float | None = None,
                      spy: float | None = None, ief: float | None = None,
                      plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """The market-wide Fear & Greed Index: six signals, each scored against its
    own previous three years, averaged on 0-100.

    With any of `gspc`, `vix`, `spy`, `ief` (live index levels), today's S&P
    momentum, VIX and safe-haven signals are recomputed from them, so the
    reading moves during the session; breadth, strength and put/call stay at
    the last close. Live levels are ignored on a weekend. Internal plans only:
    the inputs are vendor EOD bars and Cboe delayed quotes.
    """
    from datetime import timedelta

    from src.transform import market_fear_greed as M

    if not licensing.servable_dataset(plan, "market_fear_greed"):
        raise HTTPException(403, licensing.dataset_refusal("market_fear_greed"))
    today = _market_today()
    quotes = {k: v for k, v in (("^GSPC", gspc), ("^VIX", vix), ("SPY", spy), ("IEF", ief))
              if v is not None}
    wants_live = bool(quotes) and today.weekday() < 5

    def produce():
        rows = M.read_rows(client, max(days, 1200), today)
        floor = str(today - timedelta(days=days))
        history = [{"dt": r["dt"], "score": r["score"], "label": r["label"]}
                   for r in rows if r["dt"] > floor and r.get("score") is not None]
        live = False
        if wants_live and rows:
            signals = M.live_signals(M.read_bars(client, today), quotes)
            # Only levels that produced a signal make a live reading; a request
            # whose every level was unusable is the stored reading, undated today.
            live = any(v is not None for v in signals.values())
            if live:
                rows = M.apply_live(rows, signals, today=str(today))
        latest = M.score_rows(rows, start=rows[-1]["dt"])[-1] if rows else None
        notes = [_MARKET_FG_SURVIVORSHIP]
        if latest is None or latest["put_call_oi_score"] is None:
            notes.append(_MARKET_FG_OPTIONS)
        if latest is None:
            return {"dt": None, "score": None, "label": "Unavailable", "confidence": 0.0,
                    "components": [], "missing": ["no readings stored"], "history": [],
                    "live": False, "notes": notes, "redistributable": False,
                    "use_restriction": licensing.use_restriction("market_fear_greed")}
        components = [{"key": c.key, "label": c.label, "family": c.family,
                       "raw": round(latest[c.key], 6), "score": latest[f"{c.key}_score"],
                       "observations": latest["observations"][c.key],
                       "explanation": M.EXPLANATIONS[c.key]}
                      for c in M.SIGNALS if latest[f"{c.key}_score"] is not None]
        return {"dt": latest["dt"], "score": latest["score"], "label": latest["label"],
                "confidence": latest["confidence"], "components": components,
                "missing": latest["missing"], "history": history, "live": live,
                "notes": notes, "redistributable": False,
                "use_restriction": licensing.use_restriction("market_fear_greed")}

    # A live reading changes with every quote; a stored one only once a day.
    return produce() if wants_live else _cached(["market-fear-greed", days, today], produce)


@router.get("/sentiment/{symbol}", response_model=models.SentimentResponse)
def sentiment(symbol: str, days: int = Query(400, le=2000),
              plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """Per-stock sentiment inputs: price behaviour and options positioning.

    The COMPONENTS, not a score. A single 0-100 gauge is the easiest thing to
    read and the hardest to falsify, and the components differ in a way a score
    would hide: price measures carry years of history, options measures start
    the day capture began. `coverage` reports how many days each family actually
    returned so a caller can show where a series begins rather than implying it
    was flat before.

    Not redistributable. Price measures derive from `eod_bars` (Yahoo) and the
    options measures from CBOE's delayed feed; both are display-use only.
    """
    _refuse_sentiment_inputs(plan)
    sym = symbol.strip().upper()
    sql, params = queries.sentiment_components(sym, days=days)
    rows = _rows(client, sql, params)
    fields = ["rsi_14", "volatility_30d", "volatility_1y", "pct_off_52w_high",
              "pct_above_52w_low", "price_vs_sma_50", "price_vs_sma_200",
              "momentum_12_1", "return_1m", "return_3m", "avg_dollar_volume_30d",
              "put_call_volume", "put_call_oi", "iv_atm_put", "iv_atm_call",
              "iv_skew"]
    points = []
    coverage = {"price": 0, "options": 0}
    for r in rows:
        pt = {"dt": str(r[0])}
        for name, value in zip(fields, r[1:]):
            pt[name] = float(value) if value is not None else None
        if pt.get("rsi_14") is not None or pt.get("volatility_30d") is not None:
            coverage["price"] += 1
        if pt.get("put_call_oi") is not None or pt.get("iv_atm_put") is not None:
            coverage["options"] += 1
        points.append(pt)
    return {"symbol": sym, "points": points, "coverage": coverage}


@router.get("/insider-transactions/{symbol}",
            response_model=models.InsiderTransactionsResponse)
def insider_transactions(symbol: str, limit: int = Query(100, le=1000),
                         plan: auth.Plan = Depends(require_plan),
                         client=Depends(get_client)):
    """Section 16 insider transactions, most recent first.

    From the SEC's own Form 3/4/5 data sets — public domain, and absent from
    most vendor tiers at any price.
    """
    sym = symbol.strip().upper()
    sql, params = queries.insider_transactions(
        sym, limit=limit, since=auth.history_floor(plan))
    rows = _rows(client, sql, params)
    return {"symbol": sym,
            "transactions": [
                {"txn_date": str(d), "insider_name": n, "insider_role": r,
                 "code": c, "shares": sh, "price": p, "value": v, "filed": str(f),
                 "ownership": o}
                for d, n, r, c, sh, p, v, f, o in rows]}


@router.get("/insider-activity/{symbol}",
            response_model=models.InsiderActivityResponse)
def insider_activity(symbol: str, months: int = Query(24, ge=1, le=120),
                     plan: auth.Plan = Depends(require_plan),
                     client=Depends(get_client)):
    """Open-market insider buying and selling by month.

    The insider metrics served from `/v1/metrics` are point-in-time scores; this
    is the series they are struck from, for callers plotting the pattern rather
    than reading today's level. Grants, option exercises and tax withholdings
    are excluded — they are compensation mechanics, not decisions.
    """
    sym = symbol.strip().upper()
    sql, params = queries.insider_activity(
        sym, months=months, since=auth.history_floor(plan))
    rows = _rows(client, sql, params)
    return {"symbol": sym,
            "months": [
                {"month": str(m), "bought_value": bv, "sold_value": sv,
                 "bought_shares": bs, "sold_shares": ss,
                 "buyers": b, "sellers": se, "filings": f}
                for m, bv, sv, bs, ss, b, se, f in rows]}


@router.get("/option-positions/{symbol}",
            response_model=models.OptionPositionsResponse)
def option_positions(symbol: str, put_call: str | None = None,
                     limit: int = Query(25, ge=1, le=200),
                     plan: auth.Plan = Depends(require_plan),
                     client=Depends(get_client)):
    """Disclosed 13F option positions in one issuer, latest settled quarter.

    Not a list of short sellers. 13F covers long positions only and Form SHO
    keeps manager-level shorts confidential until 2028; on a large cap the top
    of the put list is market makers whose puts are inventory, not a view.
    """
    sym = symbol.strip().upper()
    sql, params = queries.option_positions(sym, put_call=put_call, limit=limit)
    rows = _rows(client, sql, params)
    return {"symbol": sym,
            "positions": [
                {"holder_name": n, "holder_cik": c, "put_call": pc,
                 "shares": sh, "value": v, "period_end": str(pe)}
                for n, c, pc, sh, v, pe in rows]}


@router.get("/fails-to-deliver/{symbol}",
            response_model=models.FailsToDeliverResponse)
def fails_to_deliver(symbol: str, limit: int = Query(500, ge=1, le=5000),
                     plan: auth.Plan = Depends(require_plan),
                     client=Depends(get_client)):
    """Settlement failures and the SEC's own closing price, newest first.

    The price here is published by the SEC and is therefore redistributable,
    unlike the vendor-scraped bars behind `/v1/eod`. Coverage is a side effect
    of trading — a security with no fails on a date is simply absent — so the
    series is dense for liquid names and sparse otherwise.

    `quantity` is not short interest. A fail is a delivery that did not happen,
    not a position anyone holds.
    """
    sym = symbol.strip().upper()
    sql, params = queries.fails_to_deliver(
        sym, limit=limit, since=auth.history_floor(plan))
    rows = _rows(client, sql, params)
    return {"symbol": sym,
            "points": [{"settlement_date": str(d), "quantity": q, "price": p}
                       for d, q, p in rows]}


@router.get("/public-closes/{symbol}", response_model=models.PublicClosesResponse)
def public_closes(symbol: str, interval: str = Query("day", pattern="^(day|week)$"),
                  plan: auth.Plan = Depends(require_plan),
                  client=Depends(get_client)):
    """Daily or weekly closes from the SEC's fails-to-deliver files.

    The resellable price line: public domain, served on every plan, unlike
    the vendor bars behind `/v1/eod`. Dense for liquid names, sparse for the
    rest, about a fortnight behind (the SEC publishes twice a month), and as
    traded rather than split-adjusted.
    """
    sym = symbol.strip().upper()
    sql, params = queries.public_closes(sym, interval=interval,
                                        since=auth.history_floor(plan))
    rows = _rows(client, sql, params)
    return {"symbol": sym, "interval": interval,
            "closes": [{"dt": str(d), "close": float(c)} for d, c in rows if c]}


@router.get("/symbols", response_model=models.SymbolsResponse)
def symbols(exchange: str | None = None, asset_type: str | None = None,
            limit: int = Query(50000, le=100000),
            plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """The tradable universe: operating companies and fund share classes.

    Companies come from their own SEC submissions, funds from the SEC's
    share-class ticker file — both public domain, so unlike a vendor's listing
    feed this may be redistributed.

    Filter with `?exchange=` (Nasdaq, NYSE, OTC, CBOE) — funds carry no exchange,
    since a share class is not listed on one — and `?asset_type=` with a
    comma-separated subset of `Stock,ETF,Fund`.
    """
    types = [t.strip() for t in asset_type.split(",") if t.strip()] if asset_type else None
    if types and not set(types) <= {"Stock", "ETF", "Fund"}:
        raise HTTPException(400, "asset_type must be a subset of Stock,ETF,Fund")

    def producer():
        sql, params = queries.symbols(exchange=exchange, asset_types=types, limit=limit)
        rows = _rows(client, sql, params)
        return {"count": len(rows),
                "symbols": [{"symbol": s, "name": n, "exchange": e, "asset_type": a}
                            for s, n, e, a in rows]}

    # The same public listing for every key, and it changes with the symbol
    # master, not by the minute.
    return _cached(["symbols", exchange, tuple(types or ()), limit], producer)


def fund_nav_view(navs: list[tuple], latest: tuple | None) -> dict | None:
    """The NAV per share to show for a fund. Pure.

    `navs`: (as_of, nav, shares, source, net_assets_then), newest first.
    `latest`: (period, net_assets) of the fund's newest N-PORT.

    The newest reported figure, unless an N-PORT is newer: then net assets at
    that period over the shares implied at the reported date — the report's own
    share count, or its net assets over its NAV. A fund that issues shares
    between the two dates makes this an estimate, and it says so.
    """
    if not navs:
        return None
    as_of, nav, shares, source, assets_then = navs[0]
    reported = {"per_share": nav, "as_of": str(as_of), "method": "reported", "source": source}
    if not latest or not latest[1] or str(latest[0]) <= str(as_of):
        return reported
    shares = shares or next((s for a, _n, s, _src, _na in navs if str(a) == str(as_of) and s), None)
    if not shares and assets_then:
        shares = assets_then / nav
    if not shares:
        return reported
    return {"per_share": latest[1] / shares, "as_of": str(latest[0]), "method": "estimated",
            "source": "nport", "reported_per_share": nav, "reported_as_of": str(as_of)}


def _cusip(c) -> str:
    """A FixedString(9) arrives as bytes, padded with NULs."""
    return (c.decode() if isinstance(c, bytes) else str(c)).strip("\x00 ")


def _previous_positions(rows) -> tuple[dict, dict, set]:
    """The previous period's positions, by key and by company.

    By company only where the company was one security in that period: a
    private security's key comes from its title, and filers reword titles
    between filings ("Revolut Group Holdings Ltd (United Kingdom) (Ordinary
    Shares)" was "… Ltd (Ordinary Shares)" a quarter earlier).

    The third element is every company held then, for telling a new position
    from one held under a different security or vehicle.
    """
    by_key: dict[str, tuple] = {}
    by_company: dict[str, list[tuple]] = {}
    for c, issuer, title, value, shares, period, vehicle_co in rows:
        entry = (value, shares, str(period))
        by_key[_cusip(c)] = entry
        by_company.setdefault(company_key(vehicle_co or company_of(issuer, title)), []).append(entry)
    return by_key, {k: v[0] for k, v in by_company.items() if len(v) == 1}, set(by_company)


#: A vehicle whose title names what it holds: "(economic exposure to SpaceX …)".
_VIA_VEHICLE = re.compile(r"\((?:economic exposure to|invested in|exposure to)\s", re.I)


@router.get("/etf-holdings/{symbol}", response_model=models.EtfHoldingsResponse)
def etf_holdings(symbol: str, limit: int = Query(50, le=500),
                 plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """A fund's equity holdings, from its own Form N-PORT filing.

    Works for an ETF ticker or a mutual-fund one: both name a share class of a
    series, and a series is the portfolio. Equity positions only — a fund's bond
    and derivative holdings are real but answer a different question. A listed
    venture fund's private positions are included, each with the company it is
    in (`company`), so a company held as several securities or through several
    vehicles can be added up; its cash is reported as `cash_pct`.
    """
    sym = symbol.strip().upper()
    sql, params = queries.etf_holdings(sym, limit=limit)
    rows = _rows(client, sql, params)
    cash = _rows(client, *queries.fund_cash(sym)) if rows else []
    assets = _rows(client, *queries.fund_net_assets(sym)) if rows else []
    navs = _rows(client, *queries.fund_nav(sym)) if rows else []
    prev = _previous_positions(_rows(client, *queries.fund_previous_holdings(sym))) if rows else ({}, {}, set())
    companies = [r[13] or company_of(r[1], r[9]) for r in rows]
    per_company: dict[str, int] = {}
    for name in companies:
        per_company[company_key(name)] = per_company.get(company_key(name), 0) + 1
    holdings = []
    for (t, i, c, sh, v, p, _pe, _fn, cat, title, level, restricted, country, vehicle_co), company in zip(
            rows, companies, strict=True):
        cusip = _cusip(c)
        via = bool(vehicle_co) or bool(_VIA_VEHICLE.search(title or ""))
        undisclosed = not via and cat == "OTHER" and is_vehicle_name(company)
        key = company_key(company)
        # By company only where it is one security now, as in `_previous_positions`.
        before = prev[0].get(cusip) or (prev[1].get(key) if per_company[key] == 1 else None)
        holdings.append({
            "ticker": t, "issuer": i, "cusip": cusip, "shares": sh, "value": v, "pct": p,
            "asset_cat": cat, "title": title, "company": company, "company_key": key,
            "private": bool(restricted) or level == "3" or cusip.startswith("~"),
            "via_vehicle": via or undisclosed, "undisclosed": undisclosed, "fair_value_level": level, "country": country,
            **({"prev_value": before[0], "prev_shares": before[1], "prev_period": before[2]} if before else {}),
            # Whether the fund held the company at all at its previous filing,
            # by any security or vehicle; None when there is no previous filing.
            "held_before": (key in prev[2]) if prev[2] else None,
        })
    return {
        "symbol": sym,
        "fund_name": str(rows[0][7]) if rows else "",
        "period_end": str(rows[0][6]) if rows else "",
        "holdings": holdings,
        "cash_pct": float(cash[0][0]) if cash and cash[0][0] else None,
        "net_assets": float(assets[0][1]) if assets else None,
        "nav": fund_nav_view(navs, assets[0] if assets else None),
    }


@router.get("/etf-exposure/{symbol}", response_model=models.EtfExposureResponse)
def etf_exposure(symbol: str, limit: int = Query(50, le=500),
                 plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """Which funds hold a stock, largest position first."""
    sym = symbol.strip().upper()
    sql, params = queries.etf_exposure(sym, limit=limit)
    rows = _rows(client, sql, params)
    return {"symbol": sym,
            "funds": [{"fund_ticker": ft, "fund_name": fn, "shares": sh,
                       "value": v, "pct": p, "period_end": str(pe),
                       "fund_type": queries.fund_type(ft),
                       "rank": int(rank) if rank else None,
                       "holdings_count": int(n) if n else None,
                       "net_assets": float(na) if na else None}
                      for ft, fn, sh, v, p, pe, rank, n, na in rows]}


@router.get("/ratings/{symbol}", response_model=models.RatingsResponse)
def ratings(symbol: str, plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """The Overview ratings: Growth Potential, Business Quality and Financial
    Health, each a 0..100 score from a model fitted to its own outcome
    (transform/ratings, metrics/config/ratings.yaml), with the inputs behind
    it ranked by their impact. `valuation_inputs` carries sector-relative
    yield percentiles for a caller that combines them with its own price.
    Every input is a filing or a resellable price (IEX, SEC fails-to-deliver,
    13F marks; spec §12), so every plan may receive them, with the credit
    IEX's terms ask for in `attribution`.
    """
    from src.transform.ratings.prices import ATTRIBUTION

    sym = symbol.strip().upper()
    sql, params = queries.ratings(sym)
    out = {}
    for rating, as_of, score, pred, ver, reason, factors in _rows(client, sql, params):
        out[rating] = {"as_of": str(as_of), "score": score, "prediction": pred, "model_version": ver,
                       "not_rated_reason": reason, "factors": json.loads(factors or "[]")}
    return {"symbol": sym, "ratings": out, "attribution": ATTRIBUTION}


@router.get("/growth-breakdown/{symbol}", response_model=models.GrowthBreakdownResponse)
def growth_breakdown(symbol: str, plan: auth.Plan = Depends(require_plan),
                     client=Depends(get_client)):
    """What kind of growth a company has: revenue growth in its latest fiscal
    year, the spend on acquisitions against the prior year's revenue, and
    organic growth where a filing states it, either the company's own figure
    from its earnings release or like-for-like growth from its pro forma
    disclosure. All from filings; a figure no filing gives is null."""
    from src.api import growth_breakdown as gb

    sym = symbol.strip().upper()
    annual = _rows(client, *queries.growth_annual(sym))
    revenue_rows = [r for r in annual if r[0] == "revenue" and r[3]]
    cik = max(revenue_rows, key=lambda r: r[1])[3] if revenue_rows else None
    # The two newer tables may be absent (DDL not applied) or fail: the revenue
    # and acquisitions lines must still be served, so each degrades to "none".
    pro_forma, organic = [], []
    if cik:
        try:
            pro_forma = _rows(client, *queries.proforma_revenue(cik))
        except Exception:
            logging.getLogger(__name__).warning("growth-breakdown: proforma_revenue read failed", exc_info=True)
    try:
        organic = _rows(client, *queries.organic_growth_stated(sym))
    except Exception:
        logging.getLogger(__name__).warning("growth-breakdown: organic_growth_stated read failed", exc_info=True)
    return gb.assemble(sym, annual, pro_forma, organic)


@router.get("/price-marks/{symbol}", response_model=models.PriceMarksResponse)
def price_marks(symbol: str, plan: auth.Plan = Depends(require_plan),
                client=Depends(get_client)):
    """Quarter-end closing prices derived from 13F filings.

    Every 13F holding reports a market value and a share count for the same
    quarter-end, so their ratio is that filer's arithmetic on the closing price;
    the median across filers recovers it. Public domain, and so the only US
    equity price data on this platform that may be redistributed.

    One mark per fiscal quarter, **as traded** — never adjusted backwards through
    later splits, because these are meant to sit beside the share counts and
    earnings actually reported for that quarter.
    """
    sym = symbol.strip().upper()
    sql, params = queries.price_marks(sym, since=auth.history_floor(plan))
    rows = _rows(client, sql, params)
    return {"symbol": sym, "adjusted": False,
            "marks": [{"dt": str(d), "close": c, "filers": f, "source": s}
                      for d, c, f, s in rows]}


@router.get("/short-interest/{symbol}", response_model=models.ShortInterestResponse)
def short_interest(symbol: str, plan: auth.Plan = Depends(require_plan),
                   client=Depends(get_client)):
    """Semi-monthly short interest, newest settlement first.

    FINRA data. Their terms forbid charging for it and forbid end users
    passing it on, so API plans — which hand customers the rows — are refused
    rather than silently served. A product may still display it inside a
    subscription at no incremental fee (`licensing.bundle_terms`). Wherever it
    is shown, FINRA must be named as the source.
    """
    if not licensing.servable_dataset(plan, "short_interest"):
        raise HTTPException(403, licensing.dataset_refusal("short_interest"))

    sym = symbol.strip().upper()
    sql, params = queries.short_interest(sym, since=auth.history_floor(plan))
    rows = _rows(client, sql, params)
    return {"symbol": sym,
            "points": [{"settlement_date": str(d), "short_interest": si,
                        "avg_daily_volume": adv, "days_to_cover": dtc}
                       for d, si, adv, dtc in rows],
            "attribution": licensing.attribution("short_interest") or ""}


@router.get("/usage", response_model=models.UsageResponse)
def usage(x_api_key: str = Header(None, alias="X-API-Key"),
          plan: auth.Plan = Depends(require_plan)):
    used = ratelimit.usage(auth.hash_key(x_api_key)) if x_api_key else 0
    return {"plan": plan.name, "daily_requests": plan.daily_requests,
            "used_today": used, "remaining": max(plan.daily_requests - used, 0),
            "history_years": plan.history_years}


@router.get("/filings/newest/{symbol}", response_model=models.NewestFilingResponse)
def newest_filing(symbol: str, after: date = Query(..., description="Filed later than this day"),
                  plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """Whether the company has filed a report or an 8-K since a day."""
    sym = symbol.strip().upper()
    rows = _rows(client, *queries.newest_filing(sym, after.isoformat()))
    if not rows:
        return {"symbol": sym}
    form, filed, url = rows[0]
    return {"symbol": sym, "form": form, "filed": filed, "url": url or None}


@router.get("/research/{symbol}", response_model=models.ResearchResponse)
def research(symbol: str, plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """Market categories a company is named a Leader in, by year.

    Curated dataset — no analyst firm publishes an API — so coverage is limited
    to companies whose sources have been registered and reviewed. An unknown
    symbol returns an empty series rather than an error.
    """
    sym = symbol.strip().upper()

    def producer():
        from src.transform.analyst_extract import Placement
        from src.transform.analyst_normalize import summarize

        sql = (
            "SELECT firm, report_type, category, year, tier, region, is_leader "
            "FROM analyst_placements FINAL WHERE symbol = %(symbol)s"
        )
        rows = _rows(client, sql, {"symbol": sym})
        placements = [
            Placement(
                firm=f, report_type=rt, category=c, category_raw=c, year=int(y), tier=t,
                region=rg, is_leader=bool(lead), in_scope=True, confidence=1.0, evidence="",
            )
            for f, rt, c, y, t, rg, lead in rows
        ]
        return summarize(sym, placements).to_dict()

    return _cached(["research", sym], producer)


@router.get("/profile/{symbol}", response_model=models.ProfileResponse)
def profile(symbol: str, plan: auth.Plan = Depends(require_plan), client=Depends(get_client)):
    """Sector, industry, exchange and fiscal year-end for one symbol.

    Sourced from the company's own SEC submissions, so it agrees with the
    filings the rest of this API is built from. An unknown symbol returns an
    empty profile rather than an error.
    """
    sym = symbol.strip().upper()

    def producer():
        sql = ("SELECT symbol, cik, name, sic, industry, sector, exchange, "
               "       fiscal_year_end, hq_city, hq_state, hq_street, hq_zip, "
               "       phone, state_of_incorporation, entity_type "
               # ReplacingMergeTree: until a merge runs, a re-ingested company
               # has two rows, and only the newest is current.
               "FROM company_profiles WHERE symbol = %(symbol)s "
               "ORDER BY ingested_at DESC LIMIT 1")
        rows = _rows(client, sql, {"symbol": sym})
        if not rows:
            return models.ProfileResponse(symbol=sym).model_dump()
        # _rows yields positional tuples, matching the SELECT above.
        (symbol, cik, name, sic, industry, sector, exchange, fy_end,
         hq_city, hq_state, hq_street, hq_zip, phone, incorp, entity) = rows[0]

        # The chief executive comes from Section 16 filings rather than the
        # submissions document, which does not name officers. Its absence is not
        # an error: a company whose officers have not filed a Form 4 in the
        # ingested window simply has no CEO on record here.
        ceo = ceo_title = ""
        officers = _rows(client, *queries.company_ceo(sym))
        if officers:
            # Form 4 files the owner surname first; the profile reads it forward.
            ceo, ceo_title = forward_name(officers[0][0]), officers[0][1]

        # Description and headcount are extracted from prose, so a company
        # whose 10-K did not parse simply has neither.
        description = employees = turnover = None
        source = ""
        narrative = _rows(client, *queries.company_narrative(sym))
        if narrative:
            description, employees, accession, _filed, turnover = narrative[0]
            source = f"10-K {accession}"

        adr_ratio, adr_source = 1.0, ""
        adr = _rows(client, *queries.adr_ratio(sym))
        if adr and adr[0][0] and adr[0][0] > 0:
            adr_ratio, adr_source = float(adr[0][0]), adr[0][2]

        # A listed non-lender's row may predate the list (sic_overrides.yaml).
        sector, industry, effective_sic = sic_overrides.served_classification(
            cik, sic, sector, industry)

        return models.ProfileResponse(
            symbol=symbol, cik=cik, name=name, sic=sic, effective_sic=effective_sic,
            industry=industry, sector=sector, exchange=exchange, fiscal_year_end=fy_end,
            hq_city=hq_city, hq_state=hq_state, hq_street=hq_street,
            hq_zip=hq_zip, phone=phone, state_of_incorporation=incorp,
            entity_type=entity, ceo=ceo, ceo_title=ceo_title,
            description=description or "", employees=employees, employee_turnover=turnover,
            description_source=source,
            adr_ratio=adr_ratio, adr_ratio_source=adr_source,
        ).model_dump()

    return _cached(["profile", sym], producer)
