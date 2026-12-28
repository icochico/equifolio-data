"""Financial ratios computed from the statements at read time.

The stored metric grid (`metric_values`) is built by a nightly compute over
whatever inputs each period had, and a ratio whose input was missing for the
latest quarter keeps its value from an older one: at the end of September
2026 only 8% of active filers had a return on invested capital as recent as
their latest filing, 22% an interest coverage — NVIDIA's dated April 2024 —
and 45% a gross margin. A reader asking for "the latest" got an old number and
no way to tell.

Computed here from the statements the request is already reading, a ratio is
exactly as fresh as the filing behind it, and each period says which periods
it used. Pure: the route supplies the statement rows and a price.

Conventions: margins, growth rates, returns and shares of revenue are
percentages; coverage, liquidity and leverage are multiples. A ratio whose
inputs are not filed is None — never zero, which is a number the filing
does not contain.
"""
from __future__ import annotations

from datetime import date

#: Flow fields: summed over four quarters for a trailing twelve months.
FLOWS = ("revenue", "cost_of_revenue", "gross_profit", "operating_income", "net_income", "profit_loss",
         "pretax_income", "income_tax_expense", "interest_expense", "operating_expenses",
         "research_and_development", "selling_general_admin", "operating_cash_flow",
         "investing_cash_flow", "financing_cash_flow", "capex", "capitalized_software",
         "depreciation_amortization", "sbc", "dividends_paid", "buybacks", "acquisitions")
#: Balance-sheet instants: the latest period's value, never summed.
INSTANTS = ("total_assets", "total_liabilities", "current_assets", "current_liabilities",
            "stockholders_equity", "cash_and_equivalents", "short_term_investments",
            "receivables", "inventory", "debt_current", "debt_noncurrent", "debt_total",
            "goodwill", "intangibles", "ppe_net", "deferred_revenue", "payables",
            "shares_outstanding", "redeemable_noncontrolling_interest", "minority_interest")
#: Fewer shares than this is a placeholder (a new holding company's nominal
#: shares, FOX's 1), never the shares in issue. The engine's rule
#: (metrics/engine/executors.MIN_LISTED_SHARES), which this module cannot import.
MIN_LISTED_SHARES = 10_000
#: A cover count under this share of the diluted count lists one class of
#: several or a placeholder (metrics/engine/executors.PARTIAL_COVER).
PARTIAL_COVER = 0.8
#: A cover this many days older than the period of the counts beside it is
#: stale (metrics/engine/executors.STALE_COVER_DAYS).
STALE_COVER_DAYS = 120
#: The statutory US rate, for a period whose own tax rate cannot be read.
DEFAULT_TAX = 0.21


def _pct(a, b):
    return None if a is None or not b else round(a / b * 100, 2)


def _ratio(a, b, digits: int = 2):
    return None if a is None or not b else round(a / b, digits)


def whole_company(v: dict) -> dict:
    """An Up-C's period with the whole company's income and equity in place of
    Class A's part (executors.WHOLE_NET_INCOME, WHOLE_EQUITY): its revenue,
    assets and market value are the whole company's. Quantinuum at 24 December
    2026 read 37x book on Class A's $454M, 5.8x on the company's $2.92bn."""
    out = dict(v)
    whole = v.get("profit_loss")
    if whole is None and None not in (v.get("pretax_income"), v.get("income_tax_expense")):
        whole = v["pretax_income"] - v["income_tax_expense"]
    if whole is not None:
        out["net_income"] = whole
    if v.get("stockholders_equity") is not None:
        out["stockholders_equity"] = (v["stockholders_equity"] + (v.get("minority_interest") or 0)
                                      + (v.get("redeemable_noncontrolling_interest") or 0))
    return out


def _share_growth(v: dict, prior: dict, minority_class: bool = False):
    """Diluted on diluted, unless the dilution swung between a profit and a
    loss and the cover counts confirm basic (executors.share_count_growth):
    one end a loss quarter whose diluted count is its basic one, the other a
    profit quarter diluted above it, the ratio moved by more than five points
    (IREN's convertible shares), and basic growth within ten points of the
    cover count's. Never for an Up-C (`minority_class`)."""
    b, pb = v.get("shares_basic"), prior.get("shares_basic")
    d, pd = v.get("shares_diluted"), prior.get("shares_diluted")
    ni, pni = v.get("net_income"), prior.get("net_income")
    # `_cover`: the cover count dated within 75 days after the period (the
    # route attaches it); else the period's own.
    c = v.get("_cover") or v.get("shares_outstanding")
    pc = prior.get("_cover") or prior.get("shares_outstanding")
    if not minority_class and b and pb and d and pd and c and pc \
            and ni is not None and pni is not None \
            and abs(d / b - pd / pb) > 0.05 and abs((b / pb - c / pc) * 100) <= 10 and (
                (ni < 0 and d <= b * 1.005 and pni > 0 and pd > pb * 1.005)
                or (pni < 0 and pd <= pb * 1.005 and ni > 0 and d > b * 1.005)):
        return _growth(b, pb)
    return _growth(d, pd)


def _growth(now, then):
    if now is None or then is None or then <= 0:
        return None
    return round((now / then - 1) * 100, 2)


def _d(s: str) -> date:
    return date.fromisoformat(s[:10])


def gross_profit(v: dict):
    gp = v.get("gross_profit")
    if gp is None and v.get("revenue") is not None and v.get("cost_of_revenue") is not None:
        gp = v["revenue"] - v["cost_of_revenue"]
    return gp


def debt(v: dict):
    """Total borrowings: current plus non-current, or the footnote total where
    that is larger. None when nothing is filed — which for a company with no
    borrowings is usually the truth, and `net_cash` treats it so."""
    parts = [v.get("debt_current"), v.get("debt_noncurrent")]
    lines = sum(x for x in parts if x is not None) if any(x is not None for x in parts) else None
    total = v.get("debt_total")
    if lines is None:
        return total
    return max(lines, total) if total is not None else lines


def leverage_debt(v: dict):
    """Borrowings complete enough to divide by, or None.

    A current-debt line with neither a non-current one nor the same period's
    footnote total is a half-mapped sheet, not a company with only short-term
    debt: JPMorgan's $72bn of current debt is mapped and its ~$400bn of
    long-term debt is not, and the sum read 0.19x debt to equity. No debt
    line at all is unknown too — a company with none and a bank whose
    borrowings sit on unmapped tags read the same, and 0.00x would be
    confidently wrong for the second. Lines filed at 0 are no debt. The rule
    is the API overview's (equifolio-api `apply_filed_fundamentals`) and the
    engine's `debt_to_equity`."""
    if (v.get("debt_current") is not None and v.get("debt_noncurrent") is None
            and v.get("debt_total") is None):
        return None
    return debt(v)


def year_before(periods: dict[str, dict], end: str, quarterly: bool) -> dict | None:
    """The same period a year earlier: 52/53-week years drift up to a week."""
    target = _d(end).toordinal() - 365
    best = None
    for pe, v in periods.items():
        gap = abs(_d(pe).toordinal() - target)
        if gap <= 24 and (best is None or gap < best[0]):
            best = (gap, v)
    return best[1] if best else None


def trailing(quarters: dict[str, dict], end: str) -> dict | None:
    """Flows summed over the four consecutive quarters ending at `end`, and the
    instants at `end`. None without four quarters a quarter apart."""
    ends = sorted(pe for pe in quarters if pe <= end)[-4:]
    if len(ends) < 4 or ends[-1] != end:
        return None
    gaps = [_d(b).toordinal() - _d(a).toordinal() for a, b in zip(ends, ends[1:], strict=False)]
    if not all(60 <= g <= 120 for g in gaps):
        return None
    out: dict = {"ttm_quarters": ends}
    for f in FLOWS:
        vals = [quarters[pe].get(f) for pe in ends]
        out[f] = sum(vals) if all(x is not None for x in vals) else None
    for f in INSTANTS:
        out[f] = quarters[end].get(f)
    out["shares_diluted"] = quarters[end].get("shares_diluted")
    return out


def period_ratios(v: dict, flows: dict, prior: dict | None, prior_flows: dict | None,
                  minority_class: bool = False) -> dict:
    """One period's ratios. `v` is the period as filed; `flows` the twelve
    months that returns are measured over (the period itself for a year, the
    trailing four quarters for a quarter); `prior` the same period a year
    earlier, for growth."""
    rev = v.get("revenue")
    gp = gross_profit(v)
    oi, ni = v.get("operating_income"), v.get("net_income")
    capex = v.get("capex")
    da = v.get("depreciation_amortization")
    fcf = _with_derived(v)["free_cash_flow"]
    ebitda = oi + da if oi is not None and da is not None else None
    opex = v.get("operating_expenses")
    if opex is None and gp is not None and oi is not None:
        opex = gp - oi

    # Returns over twelve months of flows against period-end capital.
    f_ni, f_oi = flows.get("net_income"), flows.get("operating_income")
    f_ocf = flows.get("operating_cash_flow")
    tax, pretax = flows.get("income_tax_expense"), flows.get("pretax_income")
    rate = tax / pretax if tax is not None and pretax and pretax > 0 else None
    rate = min(max(rate, 0.0), 0.5) if rate is not None else DEFAULT_TAX
    equity, assets = v.get("stockholders_equity"), v.get("total_assets")
    cash = (v.get("cash_and_equivalents") or 0) + (v.get("short_term_investments") or 0)
    borrowings = debt(v)
    balance_filed = assets is not None
    # Invested capital nets out cash, except where cash eats nearly all of
    # it: NetApp's $3.6bn of cash against $1.5bn of equity and $2.5bn of debt
    # left $0.4bn "invested" and a return of 352%, a number that says only
    # that the denominator is small. Below a quarter of equity plus debt the
    # return is measured on equity plus debt, and the row says which.
    gross_capital = (equity + (borrowings or 0)) if equity is not None else None
    invested = (gross_capital - cash) if gross_capital is not None else None
    roic_basis = "net of cash"
    if invested is not None and gross_capital and gross_capital > 0 and invested < 0.25 * gross_capital:
        invested, roic_basis = gross_capital, "equity plus debt"
    ca, cl = v.get("current_assets"), v.get("current_liabilities")
    quick = (ca - (v.get("inventory") or 0)) if ca is not None else None

    eps = v.get("eps_diluted")
    return {
        "revenue": rev, "gross_profit": gp, "operating_expenses": opex, "ebitda": ebitda,
        "free_cash_flow": fcf,
        "gross_margin": _pct(gp, rev), "operating_margin": _pct(oi, rev),
        "net_margin": _pct(ni, rev), "ebitda_margin": _pct(ebitda, rev),
        "fcf_margin": _pct(fcf, rev),
        "rd_pct_revenue": _pct(v.get("research_and_development"), rev),
        "sga_pct_revenue": _pct(v.get("selling_general_admin"), rev),
        "sbc_pct_revenue": _pct(v.get("sbc"), rev),
        "capex_pct_revenue": _pct(capex, rev),
        "effective_tax_rate": _pct(v.get("income_tax_expense"), v.get("pretax_income"))
        if (v.get("pretax_income") or 0) > 0 else None,
        "revenue_growth_yoy": _growth(rev, (prior or {}).get("revenue")),
        "gross_profit_growth_yoy": _growth(gp, gross_profit(prior) if prior else None),
        "operating_income_growth_yoy": _growth(oi, (prior or {}).get("operating_income")),
        "net_income_growth_yoy": _growth(ni, (prior or {}).get("net_income")),
        "eps_growth_yoy": _growth(eps, (prior or {}).get("eps_diluted")),
        "fcf_growth_yoy": _growth(fcf, (prior_flows or {}).get("free_cash_flow")),
        "share_count_growth_yoy": _share_growth(v, prior or {}, minority_class),
        "roe": _pct(f_ni, equity) if equity and equity > 0 else None,
        "roa": _pct(f_ni, assets),
        "roic": (_pct(f_oi * (1 - rate), invested)
                 if f_oi is not None and invested and invested > 0 else None),
        "roic_basis": roic_basis if f_oi is not None and invested and invested > 0 else None,
        "cash_conversion": _ratio(f_ocf, f_ni) if f_ni and f_ni > 0 else None,
        "interest_coverage": _ratio(oi, v.get("interest_expense"), 1)
        if (v.get("interest_expense") or 0) > 0 else None,
        "current_ratio": _ratio(ca, cl), "quick_ratio": _ratio(quick, cl),
        "debt": borrowings,
        # No borrowings filed on a filed balance sheet: no debt, not unknown.
        "net_cash": (cash - (borrowings or 0)) if balance_filed else None,
        "debt_to_equity": (_ratio(leverage_debt(v), equity)
                           if balance_filed and equity and equity > 0 else None),
        "debt_to_ebitda": (_ratio(leverage_debt(v), flows.get("_ebitda"))
                           if balance_filed and (flows.get("_ebitda") or 0) > 0 else None),
        "equity_to_assets": _pct(equity, assets),
        "shareholder_returns": _sum(flows.get("dividends_paid"), flows.get("buybacks")),
        "shareholder_returns_pct_fcf": (
            _pct(_sum(flows.get("dividends_paid"), flows.get("buybacks")), flows.get("_fcf"))
            if (flows.get("_fcf") or 0) > 0 else None),
    }


def _sum(*xs):
    got = [x for x in xs if x is not None]
    return sum(got) if got else None


def _with_derived(flows: dict) -> dict:
    ocf = flows.get("operating_cash_flow")
    oi, da = flows.get("operating_income"), flows.get("depreciation_amortization")
    # Capital spending is PP&E plus capitalised software, whichever were filed;
    # neither filed is unknown (the rule of executors.FCF).
    spend = _sum(flows.get("capex"), flows.get("capitalized_software"))
    fcf = ocf - spend if ocf is not None and spend is not None else None
    return {**flows,
            "_fcf": fcf,
            "_ebitda": oi + da if oi is not None and da is not None else None,
            "free_cash_flow": fcf}


def compute(periods: dict[str, dict], quarterly: bool, minority_class: bool = False,
            up_c: bool = False) -> list[dict]:
    """Every period's ratios, newest first. `periods` maps period end to the
    period's filed fields (income, balance and cash flow merged).
    `minority_class`: the listed class is a minority of the shares (an Up-C).
    `up_c`: ratios are the whole company's (`whole_company`); the period's own
    lines stay as filed."""
    filed = periods
    if up_c:
        periods = {pe: whole_company(v) for pe, v in periods.items()}
    out = []
    for end in sorted(periods, reverse=True):
        v = periods[end]
        if quarterly:
            flows = trailing(periods, end) or {}
        else:
            flows = dict(v)
        flows = _with_derived(flows)
        prior = year_before({pe: x for pe, x in periods.items() if pe < end}, end, quarterly)
        prior_end = next((pe for pe, x in periods.items() if x is prior), None)
        prior_flows = None
        if prior_end:
            prior_flows = _with_derived(dict(periods[prior_end]))
        # The period's own lines ride along, so a reader drawing it (a
        # revenue-to-profit flow, a capital-allocation split) needs nothing else.
        row = {"period_end": end, **{f: filed[end].get(f) for f in FLOWS},
               "shares_diluted": v.get("shares_diluted"), "eps_diluted": v.get("eps_diluted"),
               **period_ratios(v, flows, prior, prior_flows, minority_class)}
        if quarterly:
            row["ttm_quarters"] = flows.get("ttm_quarters")
        out.append(row)
    return out


def ttm(periods: dict[str, dict], up_c: bool = False) -> dict | None:
    """The latest trailing twelve months against the twelve before: flows, the
    balance sheet at its end, and their ratios. Needs four consecutive quarters;
    growth needs four more a year earlier."""
    if not periods:
        return None
    end = max(periods)
    filed = trailing(periods, end)
    if up_c:
        periods = {pe: whole_company(v) for pe, v in periods.items()}
    t = trailing(periods, end)
    if t is None:
        return None
    t = _with_derived(t)
    year_ago = year_before({pe: x for pe, x in periods.items() if pe < end}, end, True)
    prior_end = next((pe for pe, x in periods.items() if x is year_ago), None)
    prior_raw = trailing(periods, prior_end) if prior_end else None
    prior_t = _with_derived(prior_raw) if prior_raw else None
    # EPS does not add across quarters (the share count moves), so a trailing
    # EPS growth rate is left to the quarters themselves.
    row = period_ratios({**t, "eps_diluted": None}, t, prior_t, prior_t)
    return {"period_end": end, "quarters": t["ttm_quarters"],
            **{f: filed.get(f) for f in FLOWS}, **row}


def valuation(price: float | None, price_date: str | None, source: str | None,
              latest: dict | None, t: dict | None, adr_ratio: float | None = None,
              multi_class: bool = False, up_c: bool = False) -> dict | None:
    """Market value and multiples at the latest close, on the latest filed
    share count and trailing twelve months.

    The share count is the engine's (executors._value_shares): the cover
    count, unless it is under PARTIAL_COVER of the weighted basic count (the
    diluted where no basic is filed), so a cover listing one class of several
    (Mastercard, CME) or a placeholder does not shrink it, and a convertible
    the diluted count adds is not priced in (TMDX), nor taken for a partial
    cover (Core Scientific: 322.2M on the cover, 327.7M basic, 469.0M
    diluted). It is then put in traded shares: a 20-F counts ordinary shares
    while an ADS price is per depositary share, five of them for TSMC, whose
    market value and multiples otherwise read five times over. `shares` is in
    traded shares, so price x shares is the market value."""
    if not price or not latest:
        return None
    if up_c:
        latest, t = whole_company(latest), whole_company(t or {})
    cover = latest.get("shares_outstanding")
    cover = cover if cover and cover >= MIN_LISTED_SHARES else None
    diluted = latest.get("shares_diluted") or None
    basic = latest.get("shares_basic") or None
    ref = basic or diluted
    count = cover if cover and (ref is None or cover >= PARTIAL_COVER * ref) else (diluted or basic)
    # A cover filed once a year (a 6-K filer's 10-K or 20-F) gives way to a
    # higher basic count two quarters on: Nebius's 253.0M against 280.4M.
    cover_end, count_end = latest.get("_cover_end"), latest.get("_count_end")
    if count == cover and cover and basic and basic > cover and cover_end and count_end and (
            date.fromisoformat(str(count_end)[:10])
            - date.fromisoformat(str(cover_end)[:10])).days > STALE_COVER_DAYS:
        count = basic
    if not count:
        return None
    shares = count / (adr_ratio if adr_ratio and adr_ratio > 0 else 1)
    mcap = price * shares
    cash = (latest.get("cash_and_equivalents") or 0) + (latest.get("short_term_investments") or 0)
    borrowings = debt(latest) or 0
    # Redeemable noncontrolling interest (temporary equity) is a claim ahead
    # of the common, as in the engine's EV (executors._EV, compute._NCI):
    # Applied Digital's $2.01bn. Not for a multi-class cover (an Up-C's units
    # are its Class B shares, already priced) or a filer with no equity line.
    nci = latest.get("redeemable_noncontrolling_interest") or 0
    if multi_class or latest.get("stockholders_equity") is None:
        nci = 0
    ev = mcap + borrowings - cash + nci
    t = t or {}
    ni, rev, fcf = t.get("net_income"), t.get("revenue"), t.get("free_cash_flow")
    oi, da = t.get("operating_income"), t.get("depreciation_amortization")
    ebitda = oi + da if oi is not None and da is not None else None
    return {
        "price": price, "price_date": price_date, "price_source": source, "shares": shares,
        "market_cap": mcap, "enterprise_value": ev,
        "pe": _ratio(mcap, ni, 1) if ni and ni > 0 else None,
        "ps": _ratio(mcap, rev, 2) if rev and rev > 0 else None,
        "pfcf": _ratio(mcap, fcf, 1) if fcf and fcf > 0 else None,
        "ev_ebitda": _ratio(ev, ebitda, 1) if ebitda and ebitda > 0 else None,
        "ev_revenue": _ratio(ev, rev, 2) if rev and rev > 0 else None,
        "price_to_book": _ratio(mcap, latest.get("stockholders_equity"), 2)
        if (latest.get("stockholders_equity") or 0) > 0 else None,
        "fcf_yield": _pct(fcf, mcap) if fcf is not None else None,
        "earnings_yield": _pct(ni, mcap) if ni is not None else None,
        "dividend_yield": _pct(t.get("dividends_paid"), mcap) if t.get("dividends_paid") else None,
    }
