"""Next-twelve-month revenue growth, from filings only.

Analyst consensus is a vendor's property, so the fair value's forward revenue
(`market_snapshot.forward_revenue_growth`) comes from two filed sources:

1. the company's own revenue guidance (`company_guidance`, read from 8-K
   earnings releases) for a fiscal year ending after today — off by default,
   see `load`;
2. otherwise findata's forecast: trailing growth, winsorised to the industry's
   5th-95th percentiles, faded halfway toward the industry median, because
   extreme growth does not persist.

A guided year that ends within the next twelve months covers only part of
them: the rest is the guided year's revenue grown at the forecast rate.
Fluence guided fiscal 2026 (to 30 September) at $2.9-3.1bn in August; read
on 1 September, eleven of the next twelve months lie in fiscal 2027.
"""
from __future__ import annotations

from datetime import date, timedelta

FADE = 0.5
#: An industry (two-digit SIC) needs this many companies with a trailing
#: growth rate before its own median and percentiles are used.
MIN_INDUSTRY = 10
#: Guidance older than this describes an outlook the company has had a chance
#: to revise; it is not used.
GUIDANCE_MAX_AGE_DAYS = 200


def forecast_growth(trailing: float | None, industry_median: float | None,
                    lo: float, hi: float) -> float | None:
    """Trailing growth held to the industry's percentiles, faded halfway to its median."""
    if trailing is None:
        return None
    g = min(max(trailing, lo), hi)
    if industry_median is None:
        return g
    return g + FADE * (industry_median - g)


def ntm_from_guidance(ttm_revenue: float, guided_fy_mid: float, filed_ytd: float,
                      months_left_in_fy: int, growth_after: float) -> float:
    """The guided year's unreported remainder, plus the months after it at
    the guided year's run-rate grown by `growth_after`."""
    left = max(guided_fy_mid - filed_ytd, 0.0)
    after = min(max(12 - months_left_in_fy, 0), 12)
    return left + guided_fy_mid * (1 + growth_after) * after / 12


def forward_growth(ttm_revenue: float | None, guidance: dict | None, trailing: float | None,
                   industry_median: float | None, lo: float,
                   hi: float) -> tuple[float | None, str | None]:
    """(next-twelve-month growth over TTM revenue, "guidance" | "forecast")."""
    if not ttm_revenue or ttm_revenue <= 0:
        return None, None
    fc = forecast_growth(trailing, industry_median, lo, hi)
    if guidance:
        ntm = ntm_from_guidance(ttm_revenue, guidance["fy_mid"], guidance["filed_ytd"],
                                guidance["months_left"], fc if fc is not None else 0.0)
        return ntm / ttm_revenue - 1, "guidance"
    return (fc, "forecast") if fc is not None else (None, None)


def months_left(fy_end: date, ttm_end: date) -> int:
    """Months of the guided year after the trailing twelve months end.

    Counted from the last filed quarter, not from today: the guided year's
    unfiled remainder is everything after that quarter, so counting from today
    stretched Lemonade's next twelve months to fifteen and read +86%.
    """
    return max(0, min(12, round((fy_end - ttm_end).days / 30.44)))


def _quantile(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    i = (len(xs) - 1) * q
    lo, hi = int(i), min(int(i) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (i - lo)


def industry_bands(trailing: dict[str, float], sic2: dict[str, str]) -> dict[str, tuple[float, float, float]]:
    """(median, p5, p95) of trailing growth per two-digit SIC; '' is the whole universe."""
    groups: dict[str, list[float]] = {"": list(trailing.values())}
    for s, g in trailing.items():
        if sic2.get(s):
            groups.setdefault(sic2[s], []).append(g)
    return {k: (_quantile(v, 0.5), _quantile(v, 0.05), _quantile(v, 0.95))
            for k, v in groups.items() if len(v) >= (MIN_INDUSTRY if k else 1)}


def _ttm_pairs(rows: list[tuple[date, float]]) -> tuple[float | None, float | None]:
    """(TTM, the TTM a year before) from quarterly revenue, newest last, when
    the eight quarters are consecutive."""
    if len(rows) < 4:
        return None, None
    last = rows[-8:]
    def chained(qs):
        return all(60 <= (b[0] - a[0]).days <= 120 for a, b in zip(qs, qs[1:]))
    cur = last[-4:]
    ttm = sum(v for _, v in cur) if chained(cur) else None
    prev = last[-8:-4] if len(last) == 8 else []
    prior = sum(v for _, v in prev) if len(prev) == 4 and chained(last) else None
    return ttm, prior


def load(ch, as_of: date, use_guidance: bool = False) -> list[dict]:  # pragma: no cover - db
    """One row per symbol: {symbol, forward_revenue_growth, forward_revenue_source}.

    The forecast alone by default. In the fair-value backtest (2026-10-14,
    scripts/fv_backtest.py) a filed outlook in place of the forecast moved the
    12-month IC from 0.0388 to 0.0375, and an earlier run found guided growth
    predicted returns the wrong way: what a company guides is already in its
    price. `use_guidance=True` keeps the guided path for display or research.
    """
    a = as_of.isoformat()
    q = ch.query(
        "SELECT symbol, period_end, argMax(value, filed) FROM financials_std "
        "WHERE field = 'revenue' AND period_type = 'quarterly' AND filed <= {a:Date} "
        "AND period_end > {a:Date} - INTERVAL 30 MONTH AND period_end <= {a:Date} "
        "GROUP BY symbol, period_end ORDER BY symbol, period_end",
        parameters={"a": a}).result_rows
    series: dict[str, list[tuple[date, float]]] = {}
    for s, pe, v in q:
        series.setdefault(s, []).append((pe, v))
    ann = ch.query(
        "SELECT symbol, period_end, argMax(value, filed) FROM financials_std "
        "WHERE field = 'revenue' AND period_type = 'annual' AND filed <= {a:Date} "
        "AND period_end > {a:Date} - INTERVAL 40 MONTH "
        "GROUP BY symbol, period_end ORDER BY symbol, period_end",
        parameters={"a": a}).result_rows
    annual: dict[str, list[tuple[date, float]]] = {}
    for s, pe, v in ann:
        annual.setdefault(s, []).append((pe, v))

    ttm: dict[str, float] = {}
    trailing: dict[str, float] = {}
    for s, rows in series.items():
        t, p = _ttm_pairs(rows)
        if t and t > 0:
            ttm[s] = t
            if p and p > 0:
                trailing[s] = t / p - 1
    # Annual-only filers (a 20-F, no 10-Q): their last two filed years.
    for s, rows in annual.items():
        if s in ttm or len(rows) < 1 or rows[-1][1] <= 0:
            continue
        if (as_of - rows[-1][0]).days > 550:
            continue
        ttm[s] = rows[-1][1]
        if len(rows) >= 2 and rows[-2][1] > 0 and 330 <= (rows[-1][0] - rows[-2][0]).days <= 400:
            trailing[s] = rows[-1][1] / rows[-2][1] - 1

    sic2 = {s: (str(sic)[:2] if sic else "") for s, sic in ch.query(
        "SELECT symbol, argMax(sic, fetched_at) FROM company_profiles WHERE symbol != '' "
        "GROUP BY symbol").result_rows}
    bands = industry_bands(trailing, sic2)

    guides: dict[str, dict] = {}
    for s, metric, pe, lo, hi in ch.query(
            "SELECT symbol, argMax(metric, filed), argMax(period_end, filed), argMax(low, filed), "
            "argMax(high, filed) FROM company_guidance "
            "WHERE metric IN ('revenue', 'revenue_growth') AND scope = 'year' "
            "AND period_end > {a:Date} AND filed <= {a:Date} "
            f"AND filed >= {{a:Date}} - {GUIDANCE_MAX_AGE_DAYS} GROUP BY symbol",
            parameters={"a": a}).result_rows:
        mid = (lo + hi) / 2
        start = pe - timedelta(days=365)
        if metric == "revenue_growth":
            prior = next((v for e, v in reversed(annual.get(s, [])) if abs((e - start).days) <= 15), None)
            if not prior:
                continue
            mid = prior * (1 + mid / 100)
        qs = series.get(s, [])
        ttm_end = qs[-1][0] if qs else (annual[s][-1][0] if annual.get(s) else None)
        if ttm_end is None or ttm_end >= pe:
            continue
        ytd = sum(v for e, v in qs if start < e <= ttm_end)
        guides[s] = {"fy_mid": mid, "filed_ytd": ytd, "months_left": months_left(pe, ttm_end)}

    out = []
    for s, t in ttm.items():
        band = bands.get(sic2.get(s, ""), bands.get(""))
        med, lo, hi = band if band else (None, -1.0, 10.0)
        g, src = forward_growth(t, guides.get(s) if use_guidance else None, trailing.get(s), med, lo, hi)
        if g is not None:
            out.append({"symbol": s, "forward_revenue_growth": g, "forward_revenue_source": src})
    return out
