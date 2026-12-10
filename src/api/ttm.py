"""Trailing-twelve-month fundamentals from filed statements, one call per page.

Every figure a stock page shows beside a price — revenue, EPS, margins, free
cash flow, the balance sheet a P/B divides by — used to come from a vendor
snapshot. Those disagreed with the filings the rest of this API is built from:
EPS of the wrong sign (CrowdStrike +$0.03 against a filed -$0.15), debt/equity
in percent read as a ratio, "free cash flow" on the vendor's own definition,
and no revenue at all. This computes them from `financials_std` instead.

A trailing year is formed, in order of preference:

* four consecutive quarters (each 70-110 days after the next), the latest
  ending within 200 days;
* a roll-forward — the latest fiscal year, plus the quarters filed since it,
  less the same quarters a year earlier — for filers with a quarter missing,
  usually the fourth, which a 10-K does not report separately;
* the same roll-forward from year-to-date figures — the fiscal year, plus the
  six or nine months since, less the same months a year earlier — where the
  quarters cannot be had: a new filer's 10-Q gives its cash flows only year to
  date, and a prospectus often only six months (`ytd6`, `ytd9` rows);
* the latest fiscal year itself, when it ended within fifteen months.

Each figure says which (`basis`) and to what date (`period_end`), so a reader
can tell a genuine trailing year from a fallback. Pure: `trailing()` takes rows,
the route runs the query.
"""
from __future__ import annotations

from datetime import date, timedelta

#: Flow fields summed over the trailing year.
FLOWS = ("revenue", "gross_profit", "cost_of_revenue", "operating_income", "net_income",
         "pretax_income", "income_tax_expense", "interest_expense", "operating_cash_flow",
         "capex", "capitalized_software", "sbc", "depreciation_amortization", "dividends_paid",
         "buybacks", "contract_liability_change")
#: Instant fields read at the latest balance sheet.
INSTANTS = ("stockholders_equity", "total_assets", "total_liabilities", "cash_and_equivalents",
            "short_term_investments", "debt_current", "debt_noncurrent", "debt_total",
            "current_assets", "current_liabilities")
#: shares_basic and shares_convertible bound and net the diluted count: the
#: fair value takes the shares convertible notes add back out of it, the notes
#: being in its net debt (equifolio-api `net_of_convertibles`).
SHARES = ("shares_diluted", "shares_outstanding", "shares_basic", "shares_convertible")
FIELDS = FLOWS + INSTANTS + SHARES

_QUARTER_GAP = (70, 110)
_MAX_QUARTER_AGE = 200
_MAX_ANNUAL_AGE = 460


def _contiguous(q: list[tuple[date, float]]) -> bool:
    return all(_QUARTER_GAP[0] <= (a[0] - b[0]).days <= _QUARTER_GAP[1] for a, b in zip(q, q[1:]))


def _ytd_rollforward(ytds: dict[int, list[tuple[date, float]]], fy_end: date, fy_value: float,
                     as_of: date) -> dict | None:
    """FY + YTD - the same YTD a year earlier, from the latest YTD after the year."""
    best = None
    for months, pts in ytds.items():
        cur = [p for p in pts if fy_end < p[0] <= as_of
               and abs((p[0] - fy_end).days - months * 30.44) <= 20]
        for end, value in cur:
            prior = [v for pe, v in pts if abs((end - pe).days - 364) <= 20]
            if prior and (best is None or end > best["period_end"]):
                best = {"value": fy_value + value - prior[0], "period_end": end, "basis": "rollforward"}
    return best


def trailing_flow(quarters: list[tuple[date, float]], years: list[tuple[date, float]],
                  as_of: date, ytds: dict[int, list[tuple[date, float]]] | None = None) -> dict | None:
    """One flow's trailing year at `as_of`: {value, period_end, basis} or None.

    `quarters` and `years` are (period_end, value), any order; only periods
    ending on or before `as_of` count. `ytds` maps a length in months (6, 9)
    to year-to-date (period_end, value) pairs.
    """
    q = sorted((p for p in quarters if p[0] <= as_of), reverse=True)
    a = sorted((p for p in years if p[0] <= as_of), reverse=True)
    q4 = q[:4]
    if len(q4) == 4 and (as_of - q4[0][0]).days <= _MAX_QUARTER_AGE and _contiguous(q4):
        return {"value": sum(v for _, v in q4), "period_end": q4[0][0], "basis": "quarters"}
    if not a or (as_of - a[0][0]).days > _MAX_ANNUAL_AGE:
        return None
    fy_end, fy_value = a[0]
    rolled = None
    since = [p for p in q if (p[0] - fy_end).days > 20]
    if since:
        prior = []
        for end, _ in since:
            match = [v for pe, v in q if abs((end - pe).days - 364) <= 20]
            if not match:
                break
            prior.append(match[0])
        else:
            rolled = {"value": fy_value + sum(v for _, v in since) - sum(prior),
                      "period_end": since[0][0], "basis": "rollforward"}
    by_ytd = _ytd_rollforward(ytds or {}, fy_end, fy_value, as_of)
    if by_ytd and (rolled is None or by_ytd["period_end"] > rolled["period_end"]):
        rolled = by_ytd
    return rolled or {"value": fy_value, "period_end": fy_end, "basis": "annual"}


def trailing(rows: list[tuple], today: date | None = None) -> dict:
    """Fundamentals for one symbol from (field, period_type, period_end, value, first_filed) rows."""
    today = today or date.today()
    by: dict[tuple[str, str], list[tuple[date, float]]] = {}
    filed: dict[str, date] = {}
    for field, ptype, end, value, first in rows:
        if value is None:
            continue
        by.setdefault((field, ptype), []).append((end, float(value)))
        if first and (field not in filed or first > filed[field]):
            filed[field] = first

    out: dict = {"flows": {}, "prior_flows": {}, "balance": {}, "shares": {}}
    for f in FLOWS:
        ytds = {m: by[(f, f"ytd{m}")] for m in (6, 9) if (f, f"ytd{m}") in by}
        cur = trailing_flow(by.get((f, "quarterly"), []), by.get((f, "annual"), []), today, ytds)
        if cur:
            out["flows"][f] = cur
            prev = trailing_flow(by.get((f, "quarterly"), []), by.get((f, "annual"), []),
                                 cur["period_end"] - timedelta(days=330), ytds)
            if prev and 330 <= (cur["period_end"] - prev["period_end"]).days <= 400:
                out["prior_flows"][f] = prev
    for f in INSTANTS + SHARES:
        pts = sorted(by.get((f, "quarterly"), []) + by.get((f, "annual"), [])
                     + by.get((f, "instant"), []), reverse=True)
        if pts and (today - pts[0][0]).days <= _MAX_ANNUAL_AGE:
            (out["shares"] if f in SHARES else out["balance"])[f] = {"value": pts[0][1], "period_end": pts[0][0]}
    _one_debt_balance_sheet(out["balance"])
    out["latest_filed"] = max(filed.values()) if filed else None
    return out


DEBT = ("debt_current", "debt_noncurrent", "debt_total")


def _one_debt_balance_sheet(balance: dict) -> None:
    """Keep only the debt figures of the newest balance sheet that files any.

    Each instant is its own latest, so a debt line a filing stopped carrying
    survived beside a newer total: Core Scientific's September 2026 10-Q has
    no current debt, and its profile showed March's $993.9M beside
    September's $4,385M total; CoreWeave's March lines summed to $24.9bn
    beside a $35.6bn June total. A total older than the lines (a repaid term
    loan's footnote) goes the same way."""
    ends = [balance[f]["period_end"] for f in DEBT if f in balance]
    if not ends:
        return
    for f in DEBT:
        if f in balance and balance[f]["period_end"] < max(ends):
            del balance[f]
