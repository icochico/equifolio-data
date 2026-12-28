"""Hand-written executors for metrics the pure-arithmetic compiler can't express.

First family: return-on-capital (ROE/ROA/ROCE/ROIC) — a trailing-twelve-month
flow divided by an AVERAGE balance. Both need window functions:

    flow_ttm    = SUM(flow) over the 4 quarters ending at the current row
    avg_balance = (balance_now + balance_at_start_of_the_4q_window) / 2   # (begin+end)/2

Input relation `financials_q`: one row per (symbol, period_end) with the
standardized fact columns, ALREADY point-in-time-resolved (each fact is the value
from the latest filing with filed <= as_of; restatements superseded). The window
`w4` needs a full 4 quarters, else the metric is NULL.

Run:  python metrics/engine/executors.py            # prints ROE
      python metrics/engine/executors.py roic
"""
from __future__ import annotations

import sys

W4 = "PARTITION BY symbol ORDER BY period_end ROWS BETWEEN 3 PRECEDING AND CURRENT ROW"
ENOUGH = "count(*) OVER w4 = 4"  # require a complete trailing year


def ttm(expr: str) -> str:
    """Trailing-twelve-month sum of a flow expression, NULL unless all four
    quarters filed it.

    ENOUGH counts quarters, not values, and `sum()` skips NULLs, so a quarter
    without the line made the sum a part of the year: ASML's 6-K quarters since
    Q2 2025 file revenue, gross profit and net income but no operating line, so
    its trailing EBIT to December 2025 was the first quarter's alone (ROIC 24%,
    ROCE 9.5%, against 65% and 24% a year before), and its inventory turnover
    read three quarters of cost of revenue as one."""
    return f"if(count({expr}) OVER w4 = 4, sum({expr}) OVER w4, NULL)"


#: The trailing year and the quarter before it: a year's opening balance is the
#: prior year's closing one, the fifth quarter-end back.
W5 = "PARTITION BY symbol ORDER BY period_end ROWS BETWEEN 4 PRECEDING AND CURRENT ROW"


def avg_bal(expr: str) -> str:
    """(begin + end)/2 average of a balance over the TTM window, begin being
    the balance a year before the period end. The window's own first row is
    three quarters back: NVDA's ROE read 110.9% against 117.2%. Without a fifth
    quarter, that first row stands in."""
    begin = (f"if(count(*) OVER w5 = 5, first_value({expr}) OVER w5, "
             f"first_value({expr}) OVER w4)")
    return f"(({expr}) + {begin}) / 2"


def _return_on(metric_id: str, numerator: str, denominator: str) -> str:
    return (
        f"-- {metric_id}: trailing flow / average balance (percent)\n"
        f"SELECT\n"
        f"    symbol,\n"
        f"    period_end,\n"
        f"    if({ENOUGH},\n"
        # A return on a negative or zero base is not a return: Match Group's
        # negative equity turned a profit into a -307% ROE. The registry
        # declares these not meaningful when the average balance is <= 0;
        # NaN marks the period as such (see compute._insert_metric). An
        # unknown base is NULL, not NaN: the period is unknown, and a stored
        # NaN would shadow the prior period's value.
        f"       if(({denominator}) IS NULL, NULL,\n"
        f"          if(({denominator}) > 0, ({numerator}) / ({denominator}) * 100, nan)),\n"
        f"       NULL) AS {metric_id}\n"
        f"FROM financials_q\n"
        f"WINDOW w4 AS ({W4}), w5 AS ({W5})\n"
        f"ORDER BY symbol, period_end"
    )


# Same rule as the total_debt metric and the valuation snapshot: one missing
# side must not erase the figure, and a filer with no debt line at all has no
# debt. `debt_current + debt_noncurrent` alone left ROIC NULL for every
# debt-free company (Doximity among them) and for any filer with one side.
_TOTAL_DEBT = (
    "coalesce(greatest(coalesce(debt_current + debt_noncurrent, debt_current, debt_noncurrent), "
    "debt_total), coalesce(debt_current + debt_noncurrent, debt_current, debt_noncurrent), "
    "debt_total, 0)"
)
# No interest line is no interest expense: a debt-free filer does not tag a
# zero, and the bare sum made its EBIT, NOPAT and ROIC NULL.
# EBIT is operating income. Pretax income plus interest counted investment
# gains and interest income as operating earnings: Alphabet's trailing EBIT read
# $290.7bn against $157.0bn of operating income (above its own EBITDA), and a
# cash-rich operating loser such as CrowdStrike showed positive EBIT and ROIC.
# A filer with no operating line (Fluence, most banks) keeps pretax + interest,
# less the non-operating income it files (interest income, other gains).
_EBIT = ("coalesce(operating_income, pretax_income + coalesce(interest_expense, 0)"
         " - coalesce(nonoperating_income, 0))")

#: Free cash flow: operating cash flow less capital spending, where capital
#: spending is PP&E purchases plus capitalised software, whichever were filed.
#:
#: A software company's capital spending is mostly software it builds. Doximity
#: files $0 of PP&E purchases and $8.9M of PaymentsToDevelopSoftware for fiscal
#: 2026, and leaves the PP&E line out of most 10-Qs altogether. Read as PP&E
#: alone, its FCF was overstated and three of every four quarters had none, so
#: every trailing figure built on it was NULL or a single quarter: its FCF yield
#: stopped at October 2025 and its rule of 40 counted one quarter's cash flow.
#: NULL only when neither line was filed — unknown, not zero.
FCF = "(operating_cash_flow - coalesce(capex + capitalized_software, capex, capitalized_software))"
# Effective tax rate on a TTM basis, clamped to [0, 0.35], default 0.21 when N/A.
# Over the quarters that file both lines: `sum()` skips NULLs, so a window with
# pretax income in four quarters and tax in none read 0/pretax, a 0% rate, and
# NOPAT was untaxed EBIT. ASML's 6-K quarters file neither line since Q2 2025.
_TAXED = "(income_tax_expense IS NOT NULL AND pretax_income IS NOT NULL)"
# The NULL is kept by hand: ClickHouse's greatest() skips a NULL argument, so
# greatest(NULL, 0) is 0 and a filer with no tax line was taxed at 0%, never at
# the 0.21 default.
_RATE = (f"sum(if({_TAXED}, income_tax_expense, NULL)) OVER w4 "
         f"/ nullIf(sum(if({_TAXED}, pretax_income, NULL)) OVER w4, 0)")
_TAX_RATE = f"if(({_RATE}) IS NULL, NULL, least(greatest({_RATE}, 0), 0.35))"
# A trailing year of EBIT needs EBIT in all four quarters, as rule_of_40 needs
# four of cash flow. ENOUGH counts quarters, and `sum()` skips the NULLs, so
# ASML's four quarters to December 2025, of which only the first filed an
# operating line, gave one quarter's EBIT as the year's: ROIC 24% and ROCE 9.5%
# against 65% and 24% a year before.
_TTM_EBIT = ttm(_EBIT)
_NOPAT = f"({_TTM_EBIT}) * (1 - ifNull({_TAX_RATE}, 0.21))"


def roe() -> str:
    return _return_on("roe", ttm("net_income"), avg_bal("stockholders_equity"))


def roa() -> str:
    return _return_on("roa", ttm("net_income"), avg_bal("total_assets"))


def roce() -> str:
    return _return_on("roce", _TTM_EBIT, avg_bal("total_assets - current_liabilities"))


def roic() -> str:
    return _return_on(
        "roic", _NOPAT, avg_bal(f"{_TOTAL_DEBT} + stockholders_equity - cash_and_equivalents")
    )


# --- Growth / CAGR family (time-lag over the period series) ------------------
# Relations: financials_q (quarterly) and financials_a (annual), each already
# PIT-resolved, one row per (symbol, period_end).

_ORD = "PARTITION BY symbol ORDER BY period_end"


def _cagr(metric_id: str, col: str, n: int) -> str:
    """(value[t] / value[t-n])^(1/n) - 1, on the ANNUAL relation, in percent."""
    return (
        f"-- {metric_id}: {n}-year CAGR of ({col})\n"
        f"SELECT symbol, period_end,\n"
        f"    if(prev > 0 AND cur > 0, (pow(cur / prev, 1.0 / {n}) - 1) * 100, NULL) AS {metric_id}\n"
        f"FROM (\n"
        f"    SELECT symbol, period_end, ({col}) AS cur,\n"
        f"        lagInFrame(({col}), {n}) OVER ({_ORD}) AS prev\n"
        f"    FROM financials_a\n"
        f") t\n"
        f"ORDER BY symbol, period_end"
    )


def _yoy_ttm(metric_id: str, flow: str) -> str:
    """YoY growth of the TTM flow (this trailing year vs the prior), in percent.

    Each trailing year is four reported, consecutive quarters of the flow
    itself, and the prior one sits a year back. Counting rows let quarters that
    carried other fields but not this one into the sum: Nebius, whose 2024
    quarters held only net income, read 768% revenue growth.
    """
    contiguous = "dateDiff('day', min(period_end) OVER w4, period_end) <= 300"
    return (
        f"-- {metric_id}: YoY growth of TTM {flow}\n"
        f"SELECT symbol, period_end,\n"
        f"    if(cur IS NOT NULL AND prev > 0 AND dateDiff('day', prev_end, period_end) BETWEEN 350 AND 380,\n"
        f"       (cur / prev - 1) * 100, NULL) AS {metric_id}\n"
        f"FROM (\n"
        f"    SELECT symbol, period_end, cur,\n"
        f"        lagInFrame(cur, 4) OVER ({_ORD}) AS prev,\n"
        f"        lagInFrame(period_end, 4) OVER ({_ORD}) AS prev_end\n"
        f"    FROM (\n"
        f"        SELECT symbol, period_end,\n"
        f"            if(count({flow}) OVER w4 = 4 AND {contiguous}, sum({flow}) OVER w4, NULL) AS cur\n"
        f"        FROM financials_q WINDOW w4 AS ({W4})\n"
        f"    )\n"
        f") t\n"
        f"ORDER BY symbol, period_end"
    )


def _yoy_simple(metric_id: str, col: str, lag: int) -> str:
    """Growth of a point value vs `lag` quarters ago (e.g. share count YoY)."""
    return (
        f"-- {metric_id}: {col} vs {lag}q ago\n"
        f"SELECT symbol, period_end,\n"
        f"    if(prev > 0, (cur / prev - 1) * 100, NULL) AS {metric_id}\n"
        f"FROM (\n"
        f"    SELECT symbol, period_end, ({col}) AS cur,\n"
        f"        lagInFrame(({col}), {lag}) OVER ({_ORD}) AS prev\n"
        f"    FROM financials_q\n"
        f") t\n"
        f"ORDER BY symbol, period_end"
    )


def revenue_growth_yoy() -> str:
    return _yoy_ttm("revenue_growth_yoy", "revenue")


def revenue_growth_qoq() -> str:
    return _yoy_simple("revenue_growth_qoq", "revenue", 1)


def revenue_cagr_3y() -> str:
    return _cagr("revenue_cagr_3y", "revenue", 3)


def eps_cagr_3y() -> str:
    return _cagr("eps_cagr_3y", "eps_diluted_on_basis", 3)


def fcf_cagr_3y() -> str:
    return _cagr("fcf_cagr_3y", FCF, 3)


#: How far the diluted-to-basic ratio may move between the two ends before
#: the diluted counts are taken to be on different footings.
SHARE_DILUTION_FLIP = 0.05

#: Symbols (every listing of the issuer) whose listed class is under 90% of
#: the company's shares: an Up-C, whose basic count is its Class A alone.
MINORITY_CLASS_SQL = (
    "SELECT symbol FROM class_shares FINAL GROUP BY symbol\n"
    "           HAVING argMax(shares, as_of) < 0.9 * argMax(total_shares, as_of)\n"
    "           UNION DISTINCT SELECT symbol FROM company_profiles FINAL WHERE cik IN (\n"
    "             SELECT cik FROM class_shares FINAL WHERE cik > 0 GROUP BY cik\n"
    "             HAVING argMax(shares, as_of) < 0.9 * argMax(total_shares, as_of))"
)


#: Symbols of an Up-C: the public owns Class A, the founders or former parent
#: own units of the operating company beside a Class B or C share without
#: economic rights. The cover counts every class and the weighted basic count,
#: which earnings per share divides by, only Class A. A dual-class company's
#: basic count covers both classes (Meta: 2,552M weighted, 2,556M on the cover,
#: 2,214M Class A), so the weighted count must lie within a third of the way
#: from the listed classes to the full count. True ones sit at 0 to 0.26;
#: Watsco, whose noncontrolling interest is Carrier's part of joint ventures
#: and no unit of its own, at 0.48. An issuer's listed classes count together:
#: Berkshire's A and B are the whole company.
UP_C_SQL = (
    "SELECT u.symbol FROM (SELECT symbol, sum(one) OVER (PARTITION BY who) AS listed, every FROM (\n"
    "      SELECT symbol, if(any(cik) > 0, toString(any(cik)), symbol) AS who,\n"
    "        argMax(shares, as_of) AS one, argMax(total_shares, as_of) AS every\n"
    "      FROM class_shares GROUP BY symbol)) AS u\n"
    "    INNER JOIN (SELECT symbol AS ws, argMax(value, (period_end, filed)) AS weighted\n"
    "      FROM financials_std WHERE field = 'shares_basic' AND period_type = 'quarterly'\n"
    "        AND value > 0 AND symbol IN (SELECT symbol FROM class_shares) GROUP BY symbol) AS w\n"
    "    ON u.symbol = w.ws\n"
    "    WHERE u.listed > 0 AND u.listed < 0.9 * u.every\n"
    "      AND w.weighted - u.listed < (u.every - u.listed) / 3"
)
#: What an Up-C's ratios read for the whole company, beside facts_wide's
#: columns (compute.build_views). For every other company they are the parent's.
WHOLE_NET_INCOME = (f"if(symbol IN ({UP_C_SQL}), "
                    "coalesce(profit_loss, pretax_income - income_tax_expense, net_income), net_income)")
WHOLE_EQUITY = (f"if(symbol IN ({UP_C_SQL}), stockholders_equity + coalesce(minority_interest, 0)"
                " + coalesce(redeemable_noncontrolling_interest, 0), stockholders_equity)")


#: How close, in points, basic growth must come to the cover count's over the
#: same year for the swing to basic to stand.
SHARE_COVER_AGREEMENT = 10.0


def share_count_growth() -> str:
    """Diluted shares vs four quarters ago, unless the dilution swung between
    a profit and a loss and the cover count confirms basic; then basic on
    basic. A profitable quarter's diluted count adds the shares its
    convertible notes would convert into and a loss quarter's leaves them out
    (antidilutive), so diluted on diluted read IREN's 47% growth to September
    2026 as 10.2% (361.7M diluted against 270.7M basic in a profit quarter,
    398.6M both in a loss quarter). Its cover count grew 49.7%.

    Basic only where all of these hold:
    - one end is a loss quarter whose diluted count is its basic one, the
      other a profit quarter diluted above it, and the ratio moved by more
      than five points;
    - each end has a cover count (dei, dated within 75 days after it) and
      basic growth is within ten points of the cover count's growth;
    - the company's listed class is not a minority of its shares (an Up-C in
      `class_shares`, on any of its symbols).
    An Up-C's Class A grows as units are exchanged: OpFi read +202% on basic
    against a cover count that fell 2%. Wherever any test fails, diluted on
    diluted, as before."""
    flip = SHARE_DILUTION_FLIP
    agree = SHARE_COVER_AGREEMENT
    swing = ("((cur_ni < 0 AND cur_d <= cur_b * 1.005 AND prev_ni > 0 AND prev_d > prev_b * 1.005)"
             "\n        OR (prev_ni < 0 AND prev_d <= prev_b * 1.005"
             " AND cur_ni > 0 AND cur_d > cur_b * 1.005))")
    return (
        "-- share_count_growth: diluted shares vs 4q ago; basic across a profit/loss swing\n"
        "-- the cover count confirms\n"
        "WITH cov AS (\n"
        "    SELECT symbol, period_end AS d, argMax(value, filed) AS c FROM financials_std\n"
        "    WHERE statement = 'dei' AND field = 'shares_outstanding' AND value > 0\n"
        "    GROUP BY symbol, period_end\n"
        ")\n"
        "SELECT symbol, period_end,\n"
        "    if(cur_b > 0 AND prev_b > 0 AND cur_d > 0 AND prev_d > 0\n"
        f"       AND abs(cur_d / cur_b - prev_d / prev_b) > {flip}\n"
        f"       AND {swing}\n"
        "       AND cur_c > 0 AND prev_c > 0\n"
        f"       AND abs((cur_b / prev_b - cur_c / prev_c) * 100) <= {agree}\n"
        f"       AND symbol NOT IN ({MINORITY_CLASS_SQL}),\n"
        "       (cur_b / prev_b - 1) * 100,\n"
        "       if(cur_d > 0 AND prev_d > 0, (cur_d / prev_d - 1) * 100, NULL))\n"
        "    AS share_count_growth\n"
        "FROM (\n"
        "    SELECT symbol, period_end, cur_b, cur_d, cur_ni, cur_c,\n"
        f"        lagInFrame(cur_b, 4) OVER ({_ORD}) AS prev_b,\n"
        f"        lagInFrame(cur_d, 4) OVER ({_ORD}) AS prev_d,\n"
        f"        lagInFrame(cur_ni, 4) OVER ({_ORD}) AS prev_ni,\n"
        f"        lagInFrame(cur_c, 4) OVER ({_ORD}) AS prev_c\n"
        "    FROM (\n"
        "        SELECT f.symbol AS symbol, f.period_end AS period_end,\n"
        "            f.shares_basic_on_basis AS cur_b, f.shares_diluted_on_basis AS cur_d,\n"
        "            f.net_income AS cur_ni,\n"
        "            if(dateDiff('day', f.period_end, cov.d) BETWEEN 0 AND 75, cov.c, NULL)\n"
        "                AS cur_c\n"
        "        FROM financials_q AS f\n"
        "        ASOF LEFT JOIN cov ON cov.symbol = f.symbol AND cov.d >= f.period_end\n"
        "    )\n"
        ") t\n"
        "ORDER BY symbol, period_end"
    )


# Metric id -> renderer. compile_sql imports this to know which "unhandled"
# metrics now have an executor.
EXECUTORS = {
    "roe": roe, "roa": roa, "roce": roce, "roic": roic,
    "revenue_growth_yoy": revenue_growth_yoy,
    "revenue_growth_qoq": revenue_growth_qoq,
    "revenue_cagr_3y": revenue_cagr_3y,
    "eps_cagr_3y": eps_cagr_3y,
    "fcf_cagr_3y": fcf_cagr_3y,
    "share_count_growth": share_count_growth,
}


# --- 13F institutional family (over institutional_holdings) ------------------
# Aggregate per (symbol, period_end). PIT: the caller filters filed <= as_of.
#
# Every executor below reads `_HOLD` rather than the table, because the newest
# quarter present is never the newest quarter *reported*. 13F-HR is due 45 days
# after quarter-end and our own ingest of the SEC's bulk windows lags further,
# so a quarter in progress holds a handful of early filers: Apple's newest
# quarter carried 244 filers against the 6,013 of the quarter before it, and
# every metric computed over it was wrong in the same direction — 4.0%
# institutional ownership against a true 63.8%, an aggregate share count that
# looks like a mass exodus, a holder count off by an order of magnitude.
#
# A quarter counts as settled when its filer coverage is at least half this
# symbol's best-covered quarter. The gap between a settled quarter and one in
# progress is an order of magnitude, so the halfway line is a wide margin rather
# than a tuned threshold. Unsettled quarters produce no rows at all: a metric
# absent for the most recent quarter is a true statement about what has been
# filed, while a number computed from 4% of filers is not.
#
# Coverage is judged over all filings rather than `filed <= as_of` on purpose —
# settledness describes what we have ingested, not what was knowable on a date.
#
# FINAL on the rows, because nightly loads re-read the last week of partitions
# and ReplacingMergeTree only collapses the copies when it next merges. Until
# then every sum below read each holding once per load: 25.5M raw rows against
# 9.2M distinct, and institutional ownership up to 2.8x its true value.
#: Days after a quarter's end before its 13F holdings are read: the 45-day
#: filing deadline, and a few days for the last filings to load. The filer
#: count alone admitted a quarter long before the large managers filed:
#: on 4 November 2026, 30 September read MU at 5.4% institutional ownership
#: and MRVL at 5.6% (79.3% at 30 June) on two thousand early small filers.
THIRTEEN_F_DUE_DAYS = 50

_HOLD = f"""(
    SELECT h.symbol, h.holder_cik, h.period_end, h.shares, h.value, h.filed
    FROM institutional_holdings AS h FINAL
    INNER JOIN (
        SELECT symbol, period_end FROM (
            SELECT symbol, period_end, filers,
                max(filers) OVER (PARTITION BY symbol) AS peak
            FROM (
                SELECT symbol, period_end, count(DISTINCT holder_cik) AS filers
                FROM institutional_holdings
                WHERE period_end <= today() - {THIRTEEN_F_DUE_DAYS}
                GROUP BY symbol, period_end
            )
        ) WHERE filers >= peak / 2
    ) AS s ON h.symbol = s.symbol AND h.period_end = s.period_end
)"""


def institutional_holders_count() -> str:
    return (
        "-- institutional_holders_count: distinct 13F filers per quarter\n"
        "SELECT symbol, period_end, uniqExact(holder_cik) AS institutional_holders_count\n"
        f"FROM {_HOLD}\n"
        "GROUP BY symbol, period_end\n"
        "ORDER BY symbol, period_end"
    )


#: Fewer shares than this is not a listed company's float but a placeholder: a
#: new holding company's nominal shares before a conversion or reorganisation.
MIN_LISTED_SHARES = 10_000


def institutional_ownership_pct() -> str:
    """13F shares as a share of shares outstanding.

    The denominator comes from `financials_std`, not the `shares_outstanding`
    table. That table has never been populated — the figure it would hold is
    already in the standardised facts, filed by every registrant on the cover
    page of its 10-K/10-Q as the XBRL `dei` section's `shares_outstanding`
    (6,071 symbols). Joining the empty table produced zero rows for every symbol
    while the input sat one `WHERE` clause away.

    `argMax(value, filed)` keeps the latest version of each cover-page count.
    The count is interpolated to the quarter's end, between the cover dates on
    either side of it (the next one within 120 days). Taking the last count on
    or before the quarter end overstated ownership wherever the share count
    was growing: Viavi's was 233.9M on 25 April 2026 and 246.7M on 28 July, so
    June's 241.9M 13F shares read as 103.4% of the April count and are 99.7%
    of the count at the quarter end. With no later count, the last one stands.

    For a company with more than one class of stock, the total is scaled to
    the listed class a 13F position holds (`class_shares`, from the cover's
    per-class counts): Fluence's 184.6M total covers 143.2M Class A shares,
    which trade, and 41.4M Class B-1, which do not, and its institutions held
    88% of FLNC rather than the 68% of the total. The class's share of the
    total is taken from the nearest cover at or before the quarter, else the
    earliest after it, so one cover corrects a company's whole history.

    A 13F counts what the manager holds — ADSs, for a foreign issuer — while the
    cover-page count is ordinary shares, so holdings are scaled by the ADS ratio.

    A count below `MIN_LISTED_SHARES` is not a listed company's float but a new
    holding company's nominal shares (Columbia Financial's 100 before its
    conversion, HQ's 1): dividing 13F holdings by it gave ownership in the
    millions of percent, so such counts are skipped.
    """
    return _over_quarter_end_shares(
        "institutional_ownership_pct", "13F shares / shares outstanding (dei)",
        f"SELECT symbol, period_end, sum(shares) AS insh FROM {_HOLD}\n    GROUP BY symbol, period_end")


def _over_quarter_end_shares(metric_id: str, what: str, agg_sql: str) -> str:
    """`agg_sql`'s `insh` (13F shares per symbol and quarter) as a percentage of
    the shares outstanding at the quarter's end: the cover-page count
    interpolated as `institutional_ownership_pct` describes and scaled to the
    listed class, holdings scaled from depositary to ordinary shares by the
    ADS ratio.

    Where an issuer lists more than one class, filers sometimes report one
    class under the other's CUSIP: Fox's managers held 258.9M FOXA against
    199.4M Class A shares in issue (130%) and 140.7M FOX against 220.2M Class B
    (64%), 95% of the two together. When a listed class's holdings exceed its
    shares while the listed classes' together do not, the split between them
    is not to be trusted, and every listed class of that issuer takes the
    combined figure, for the flow as for the holding. A split that holds
    together keeps its classes apart: GOOGL 80%, GOOG 61%."""
    return (
        f"-- {metric_id}: {what}\n"
        "WITH agg AS (\n"
        f"    {agg_sql}\n"
        "), hold AS (\n"
        f"    SELECT symbol, period_end, sum(shares) AS held FROM {_HOLD}\n"
        "    GROUP BY symbol, period_end\n"
        "), so AS (\n"
        "    SELECT symbol, period_end, argMax(value, filed) AS shares\n"
        "    FROM financials_std\n"
        f"    WHERE statement = 'dei' AND field = 'shares_outstanding' AND value >= {MIN_LISTED_SHARES}\n"
        "    GROUP BY symbol, period_end\n"
        "), adr AS (\n"
        "    SELECT symbol, argMax(ratio, ingested_at) AS ratio FROM adr_ratios GROUP BY symbol\n"
        "), cls AS (\n"
        "    SELECT symbol, as_of,\n"
        "        argMax(shares, filed) / nullIf(argMax(total_shares, filed), 0) AS ratio\n"
        "    FROM class_shares FINAL GROUP BY symbol, as_of\n"
        "), issuer AS (\n"
        "    SELECT symbol, argMax(cik, as_of) AS issuer_cik\n"
        "    FROM class_shares FINAL GROUP BY symbol\n"
        "), per AS (\n"
        # Aliased: with several relations joined, ClickHouse leaves an output
        # column named `a.symbol`, and the next step selects `symbol`.
        "    SELECT a.symbol AS symbol, a.period_end AS period_end,\n"
        "        a.insh * if(adr.ratio > 0, adr.ratio, 1) AS num,\n"
        "        hd.held * if(adr.ratio > 0, adr.ratio, 1) AS hld,\n"
        "        multiIf(s.shares > 0 AND n.shares > 0\n"
        "                  AND dateDiff('day', a.period_end, n.period_end) <= 120,\n"
        "               s.shares + (n.shares - s.shares)\n"
        "                   * dateDiff('day', s.period_end, a.period_end)\n"
        "                   / dateDiff('day', s.period_end, n.period_end),\n"
        # No count on or before the quarter end (a cover dated just after it,
        # as Brown-Forman's and Shake Shack's are): the next one, if near.
        "               s.shares > 0, s.shares,\n"
        "               n.shares > 0 AND dateDiff('day', a.period_end, n.period_end) <= 120,\n"
        "               n.shares, 0)\n"
        "            * if(cb.ratio > 0, cb.ratio, if(ca.ratio > 0, ca.ratio, 1)) AS den,\n"
        "        iss.issuer_cik AS grp\n"
        "    FROM agg AS a\n"
        "    ASOF LEFT JOIN so AS s\n"
        "      ON a.symbol = s.symbol AND a.period_end >= s.period_end\n"
        "    ASOF LEFT JOIN so AS n\n"
        "      ON a.symbol = n.symbol AND a.period_end < n.period_end\n"
        "    LEFT JOIN adr ON a.symbol = adr.symbol\n"
        "    ASOF LEFT JOIN cls AS cb ON a.symbol = cb.symbol AND a.period_end >= cb.as_of\n"
        "    ASOF LEFT JOIN cls AS ca ON a.symbol = ca.symbol AND a.period_end < ca.as_of\n"
        "    LEFT JOIN hold AS hd ON a.symbol = hd.symbol AND a.period_end = hd.period_end\n"
        "    LEFT JOIN issuer AS iss ON a.symbol = iss.symbol\n"
        "), combined AS (\n"
        # An issuer's listed classes together, where one reads over 100% and
        # the whole does not.
        "    SELECT grp, period_end, sum(num) / sum(den) AS pooled\n"
        "    FROM per WHERE grp > 0 AND den > 0\n"
        "    GROUP BY grp, period_end\n"
        "    HAVING count() > 1 AND max(hld / den) > 1 AND sum(hld) <= sum(den)\n"
        ")\n"
        "SELECT p.symbol AS symbol, p.period_end AS period_end,\n"
        "    if(c.grp > 0, c.pooled, p.num / nullIf(p.den, 0)) * 100\n"
        f"        AS {metric_id}\n"
        "FROM per AS p\n"
        "LEFT JOIN combined AS c ON p.grp = c.grp AND p.period_end = c.period_end\n"
        "ORDER BY p.symbol, p.period_end"
    )


#: Each settled quarter per symbol with the one before it, for `_MATCHED_FLOW`.
_QUARTER_PAIRS = (
    "(SELECT symbol, period_end, assumeNotNull(prior) AS prior FROM (\n"
    "        SELECT symbol, period_end, lagInFrame(toNullable(period_end)) OVER (" + _ORD + ") AS prior\n"
    "        FROM (SELECT DISTINCT symbol, period_end FROM " + _HOLD + "))\n"
    "     WHERE prior IS NOT NULL AND dateDiff('day', prior, period_end) BETWEEN 80 AND 100)"
)


#: What the prior quarter's share count is multiplied by to be on this one's
#: basis, as `k`, for the quarters a split fell in; other quarters have no row.
#:
#: 13F counts are as reported, so Netflix's 10-for-1 read as institutions
#: buying 70% of the company in one quarter. The recorded date cannot say which
#: quarter that was: CrowdStrike's 4-for-1 is dated 2026-06-03, yet its holders
#: reported four times the shares only in September. The holders can: a recorded
#: split within reach of the quarter counts where the median holder's change is
#: nearer to it than to no change at all.
SPLIT_REACH_DAYS = 130
_SPLIT_STEP = (
    "(SELECT m.symbol AS symbol, m.period_end AS period_end, argMin(c.amount, abs(log(m.med / c.amount))) AS k\n"
    "     FROM (SELECT q.symbol AS symbol, q.period_end AS period_end, any(q.prior) AS prior,\n"
    "               quantileExact(0.5)(n.shares / b.shares) AS med\n"
    f"           FROM {_QUARTER_PAIRS} AS q\n"
    f"           INNER JOIN {_HOLD} AS n ON n.symbol = q.symbol AND n.period_end = q.period_end\n"
    f"           INNER JOIN {_HOLD} AS b\n"
    "             ON b.symbol = q.symbol AND b.period_end = q.prior AND b.holder_cik = n.holder_cik\n"
    "           WHERE n.shares > 0 AND b.shares > 0\n"
    "             AND q.symbol IN (SELECT symbol FROM corporate_actions WHERE kind = 'split')\n"
    "           GROUP BY q.symbol, q.period_end) AS m\n"
    "     INNER JOIN (SELECT symbol, dt, amount FROM corporate_actions FINAL\n"
    "                 WHERE kind = 'split' AND amount > 0) AS c ON c.symbol = m.symbol\n"
    f"     WHERE c.dt BETWEEN m.prior - {SPLIT_REACH_DAYS} AND m.period_end + {SPLIT_REACH_DAYS}\n"
    "       AND abs(log(m.med / c.amount)) < abs(log(m.med))\n"
    "     GROUP BY m.symbol, m.period_end)"
)


def _side(held_in: str, filed_in: str) -> str:
    """Shares held at quarter `held_in` ('period_end' or 'prior') by filers that
    also reported a 13F at `filed_in`, per symbol and quarter pair. A list with
    no shares in it is no report: Norges Bank withheld its September 2026 list
    behind one blank row, which read as a sale of its $1tn book."""
    return (
        "(SELECT q.symbol AS symbol, q.period_end AS period_end, sum(h.shares) AS s\n"
        f"     FROM {_QUARTER_PAIRS} AS q\n"
        f"     INNER JOIN {_HOLD} AS h ON h.symbol = q.symbol AND h.period_end = q.{held_in}\n"
        "     INNER JOIN (SELECT DISTINCT holder_cik, period_end FROM institutional_holdings WHERE shares > 0) AS f\n"
        f"       ON f.holder_cik = h.holder_cik AND f.period_end = q.{filed_in}\n"
        "     GROUP BY q.symbol, q.period_end)"
    )


#: The quarter's net 13F flow per symbol, as `insh`, among filers that reported a
#: 13F for both quarters. A manager that files every other quarter (Norges Bank:
#: June and December) otherwise reads as buying its whole book one quarter and
#: selling it the next, and one that starts or stops filing as a buyer or seller
#: of everything it holds: on all filers, the S&P 500's median June 2026 flow was
#: +1.8% of shares; among filers reporting both quarters it is +0.5%. The same
#: rule `/v1/holder-changes` follows, so the names it gives agree with the figure.
#: No row for the first quarter on file or across a missing quarter.
_MATCHED_FLOW = (
    "SELECT q.symbol AS symbol, q.period_end AS period_end, \n"
    "        coalesce(nw.s, 0) - coalesce(bf.s, 0) * if(sp.k > 0, sp.k, 1) AS insh\n"
    f"    FROM {_QUARTER_PAIRS} AS q\n"
    f"    LEFT JOIN {_side('period_end', 'prior')} AS nw ON nw.symbol = q.symbol AND nw.period_end = q.period_end\n"
    f"    LEFT JOIN {_side('prior', 'period_end')} AS bf ON bf.symbol = q.symbol AND bf.period_end = q.period_end\n"
    f"    LEFT JOIN {_SPLIT_STEP} AS sp ON sp.symbol = q.symbol AND sp.period_end = q.period_end"
)


def institutional_net_flow_pct() -> str:
    """The quarter's net 13F flow (`_MATCHED_FLOW`) as a percentage of shares
    outstanding. A share count does not compare across companies (Apple has
    ~15bn shares, a small S&P member ~100M); a percentage does."""
    return _over_quarter_end_shares(
        "institutional_net_flow_pct", "QoQ change in 13F shares / shares outstanding", _MATCHED_FLOW)


def institutional_net_flow() -> str:
    return (
        "-- institutional_net_flow: QoQ change in 13F shares, filers reporting both quarters\n"
        "SELECT symbol, period_end, insh AS institutional_net_flow\n"
        f"FROM ({_MATCHED_FLOW})\n"
        "ORDER BY symbol, period_end"
    )


def ownership_concentration() -> str:
    return (
        "-- ownership_concentration: top-10 holders' share of 13F holdings\n"
        "SELECT symbol, period_end,\n"
        "    sum(if(rn <= 10, shares, 0)) / nullIf(sum(shares), 0) * 100 AS ownership_concentration\n"
        "FROM (\n"
        "    SELECT symbol, period_end, shares,\n"
        "        row_number() OVER (PARTITION BY symbol, period_end ORDER BY shares DESC) AS rn\n"
        f"    FROM {_HOLD}\n"
        ") t\n"
        "GROUP BY symbol, period_end\n"
        "ORDER BY symbol, period_end"
    )


EXECUTORS.update({
    "institutional_holders_count": institutional_holders_count,
    "institutional_ownership_pct": institutional_ownership_pct,
    "institutional_net_flow": institutional_net_flow,
    "institutional_net_flow_pct": institutional_net_flow_pct,
    "ownership_concentration": ownership_concentration,
})


# --- Efficiency / turnover family (TTM flow vs average balance) --------------
def _win_ratio(metric_id: str, num: str, den: str, scale: int = 1) -> str:
    s = f" * {scale}" if scale != 1 else ""
    return (
        f"-- {metric_id}\n"
        f"SELECT symbol, period_end,\n"
        f"    if({ENOUGH}, ({num}) / nullIf({den}, 0){s}, NULL) AS {metric_id}\n"
        f"FROM financials_q\n"
        f"WINDOW w4 AS ({W4}), w5 AS ({W5})\n"
        f"ORDER BY symbol, period_end"
    )


def asset_turnover() -> str:
    return _win_ratio("asset_turnover", ttm("revenue"), avg_bal("total_assets"))


def inventory_turnover() -> str:
    return _win_ratio("inventory_turnover", ttm("cost_of_revenue"), avg_bal("inventory"))


def days_sales_outstanding() -> str:
    return _win_ratio("days_sales_outstanding", f"365 * {avg_bal('receivables')}", ttm("revenue"))


def days_inventory() -> str:
    return _win_ratio("days_inventory", f"365 * {avg_bal('inventory')}", ttm("cost_of_revenue"))


def days_payable() -> str:
    return _win_ratio("days_payable", f"365 * {avg_bal('payables')}", ttm("cost_of_revenue"))


#: Every flow the accrual ratio sums, in all four quarters. An earnings release
#: carries the quarter's income but no cash-flow statement, and a windowed sum
#: skips the missing quarter: NVDA's year read four quarters of net income
#: against three of cash flow (68.1% for 57.9%). Unknown instead, so the prior
#: quarter's reading stands until the 10-Q.
_ACCRUAL_FLOWS = "count(net_income) OVER w4 = 4 AND count(operating_cash_flow) OVER w4 = 4"
#: Free cash flow with no capex line read as none spent. Income less this, not
#: less operating plus investing cash flow: buying securities is not an accrual
#: (NVDA's $58bn of FY26 purchases read as 57.9% of assets in accruals; 28.6%
#: on this). Stockopedia's and Simply Wall St's accrual ratio; out of sample it
#: ranked future profitability better (docs/ratings/fit-report.md, v9).
_FCF_NO_CAPEX_IS_NONE = ("(operating_cash_flow - coalesce(capex + capitalized_software, capex, "
                         "capitalized_software, 0))")


def accrual_ratio() -> str:
    accruals = f"{ttm('net_income')} - {ttm(_FCF_NO_CAPEX_IS_NONE)}"
    num = f"if({_ACCRUAL_FLOWS}, {accruals}, NULL)"
    return _win_ratio("accrual_ratio", num, avg_bal("total_assets"), scale=100)


def cash_conversion_cycle() -> str:
    dso = f"365 * {avg_bal('receivables')} / nullIf({ttm('revenue')}, 0)"
    dio = f"365 * {avg_bal('inventory')} / nullIf({ttm('cost_of_revenue')}, 0)"
    dpo = f"365 * {avg_bal('payables')} / nullIf({ttm('cost_of_revenue')}, 0)"
    return (
        "-- cash_conversion_cycle: DSO + DIO - DPO\n"
        "SELECT symbol, period_end,\n"
        f"    if({ENOUGH}, ({dso}) + ({dio}) - ({dpo}), NULL) AS cash_conversion_cycle\n"
        f"FROM financials_q WINDOW w4 AS ({W4}), w5 AS ({W5})\n"
        "ORDER BY symbol, period_end"
    )


def nopat() -> str:
    return (
        "-- nopat: EBIT * (1 - clamped effective tax rate)\n"
        f"SELECT symbol, period_end, if({ENOUGH}, {_NOPAT}, NULL) AS nopat\n"
        f"FROM financials_q WINDOW w4 AS ({W4})\n"
        "ORDER BY symbol, period_end"
    )


def rule_of_40() -> str:
    # Four quarters that all have a free cash flow, as for revenue. `sum()`
    # skips NULLs, so three quarters without one left the latest quarter's cash
    # flow standing in for the year: Doximity's FCF margin read 6.4%, not 47%.
    fcf_margin = (f"if(count({FCF}) OVER w4 = 4, ({ttm(FCF)}) / nullIf({ttm('revenue')}, 0) * 100, "
                  "NULL)")
    return (
        "-- rule_of_40: revenue growth % (TTM YoY) + FCF margin %\n"
        "SELECT symbol, period_end,\n"
        "    if(full AND prev > 0, (cur / prev - 1) * 100, NULL) + fcf_margin AS rule_of_40\n"
        "FROM (\n"
        "    SELECT symbol, period_end, cur, full, fcf_margin,\n"
        f"        lagInFrame(cur, 4) OVER ({_ORD}) AS prev\n"
        "    FROM (\n"
        f"        SELECT symbol, period_end, {ttm('revenue')} AS cur, ({ENOUGH}) AS full,\n"
        f"            {fcf_margin} AS fcf_margin\n"
        f"        FROM financials_q WINDOW w4 AS ({W4})\n"
        "    )\n"
        ") t\n"
        "ORDER BY symbol, period_end"
    )


EXECUTORS.update({
    "nopat": nopat,
    "rule_of_40": rule_of_40,
    "asset_turnover": asset_turnover,
    "inventory_turnover": inventory_turnover,
    "days_sales_outstanding": days_sales_outstanding,
    "days_inventory": days_inventory,
    "days_payable": days_payable,
    "accrual_ratio": accrual_ratio,
    "cash_conversion_cycle": cash_conversion_cycle,
})


# --- Tier-2 valuation (daily price x latest-filed fundamentals) --------------
# `fundamentals_snapshot(symbol, filed, shares_outstanding, net_debt,
#  stockholders_equity, total_assets, total_liabilities, retained_earnings,
#  working_capital, ttm_eps, ttm_revenue, ttm_ebitda, ttm_ebit, ttm_fcf,
#  ttm_dividends)` is built by the derived engine. The ASOF join takes, for each
# price date, the latest snapshot with filed <= dt (the look-ahead guard).

# `prices`, NOT eod_bars. The view is where the symbol batch, the history window
# and the sampling frequency are applied, so reading the base table here made
# these executors ignore all three: a three-symbol batch recomputed ~1,900
# symbols on a full daily grid, producing 13.5M rows and exhausting the server.
# Every relation a metric reads must go through the view that scopes it.
#
# One snapshot per filing date, the latest period it reports. A 20-F or a
# first 10-K lands several fiscal years under one `filed` date, and an ASOF
# join over tied keys picks among them arbitrarily: Nebius's 2026 20-F carries
# FY2023-FY2025, and its P/S read 3,926x off FY2023's $9.8m of revenue on one
# date and 848x off FY2024's on the next, against $530m for FY2025.
_VAL_FROM = (
    "FROM prices AS p\n"
    "ASOF LEFT JOIN (\n"
    # A comparative first filed after a newer period never replaces it.
    # Quantinuum's results release put its September 2026 quarter on file on
    # 5 November and its first 10-Q the September 2025 comparatives on the
    # 10th: by filing date alone its enterprise value read year-old cash
    # ($617M for $1.94bn) and its price to book year-old equity.
    "    SELECT * EXCEPT (newest_period) FROM (\n"
    "    SELECT *, max(period_end) OVER (PARTITION BY symbol ORDER BY filed\n"
    "        RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS newest_period FROM (\n"
    "    SELECT * FROM fundamentals_snapshot\n"
    "    ORDER BY symbol, filed, period_end DESC\n"
    "    LIMIT 1 BY symbol, filed\n"
    "    )) WHERE period_end = newest_period\n"
    ") AS f\n"
    "  ON p.symbol = f.symbol AND p.dt >= f.filed\n"
    "ASOF LEFT JOIN (\n"
    # `sh`: an alias named like the column it aggregates shadows it.
    "    SELECT symbol, known, max(sh) AS shares, argMax(last_filed, sh) AS shares_filed,\n"
    "        argMax(cover_end, sh) AS cover_end\n"
    "    FROM (SELECT symbol, known, shares AS sh, last_filed, cover_end FROM cover_shares)\n"
    "    GROUP BY symbol, known\n"
    ") AS c\n"
    "  ON p.symbol = c.symbol AND p.dt >= c.known\n"
    "LEFT JOIN (\n"
    "    SELECT symbol AS adr_symbol, argMax(ratio, ingested_at) AS ratio\n"
    "    FROM adr_ratios GROUP BY symbol\n"
    ") AS r ON p.symbol = r.adr_symbol\n"
    "LEFT JOIN (\n"
    "    SELECT symbol AS split_symbol, groupArray((dt, amount)) AS splits\n"
    "    FROM corporate_actions FINAL WHERE kind = 'split' AND amount > 0 GROUP BY symbol\n"
    ") AS s ON p.symbol = s.split_symbol"
)


def _K(filed: str) -> str:
    """What a share count filed on `filed` is multiplied by to be on the price
    date's basis: the splits after the filing and on or before the price date,
    over the splits after the price date and on or before the filing.

    A price mark is as traded; a filed count is on its filing date's basis.
    A 10-Q filed after a split restates its comparative quarters onto the new
    one: ServiceNow's 5-for-1 of December 2025 put the restated Q1-Q3 2025
    counts beside pre-split prices, market cap $1.0T against $164bn and P/E
    ~580 against ~93. The other way, its 2025-12-31 mark sat on Q3 2025's
    pre-split count until the 10-K and read 5x low. A recorded split was
    corroborated by filed counts (ingest/splits.py), so it is no spin-off. The
    live point keeps its own guard: an IEX close is withheld while a
    split-sized move waits for the filing (`_LATEST_IEX_CLOSE_SQL`).

    A split counts as in a price dated on or after its `dt`, taken as the
    ex-date. `dt` is an XBRL context date and can sit days before the true
    ex-date (ServiceNow: 2025-12-05 against ~18 December); a price between the
    two reads k high, as in facts_wide and /statements."""
    def prod(cond: str) -> str:
        hit = f"arrayFilter(x -> {cond}, s.splits)"
        return f"if(empty({hit}), 1.0, arrayProduct(arrayMap(x -> x.2, {hit})))"
    return (f"({prod(f'x.1 > {filed} AND x.1 <= p.dt')} / "
            f"{prod(f'x.1 > p.dt AND x.1 <= {filed}')})")


# Ordinary shares per traded share. A 20-F's share count and EPS are per
# ordinary share while an ADS price is per depositary share: TSMC's ADS is five
# shares, Banco de Chile's two hundred, whose P/E read in the thousands. No row
# (the LEFT JOIN's 0) is ratio 1, as before the table existed.
_R = "if(r.ratio > 0, r.ratio, 1)"
# Shares for market value: the larger of the snapshot's diluted count and the
# latest cover-page count filed by that date. The cover is the current count,
# where the diluted figure is last quarter's weighted average — Karyopharm's
# doubled share count showed up a quarter late. But a cover can list one class
# of several (Mastercard, CME, Interactive Brokers) or a placeholder (1 share
# for FOX), and then it is far BELOW the real count. The larger of the two
# takes the cover when issuance raised it and ignores it when it is partial;
# after buybacks the two sit within a percent of each other. A missing cover
# joins as 0, which leaves the diluted count.
#
# The larger of the two, though, priced shares a convertible would add into
# market cap: TMDX read 17% above its 34.7M shares outstanding (40.7M diluted),
# LEU 10%, RKLB 5%. Market value is the shares outstanding, so the cover count
# stands unless it is under PARTIAL_COVER of the diluted count, which is how a
# one-class cover or a placeholder looks (200 of 5,839 filers); then the
# diluted count. Above it (4,318 within 5%), the cover is the current count.
#
# The test is against the weighted BASIC count where one is filed, not the
# diluted: a profitable quarter's diluted count adds a convertible's
# if-converted shares. Core Scientific's Q3 2026 read 469.0M diluted against
# 327.7M basic and 322.2M on the cover, so the cover looked partial and its
# market value was struck on the diluted count, $5.97bn against $4.10bn.
PARTIAL_COVER = 0.8


#: A cover this many days older than the quarter the snapshot's weighted
#: counts describe is stale. A foreign filer files a cover once a year, with
#: its 20-F or 10-K, and lands it on the fiscal year (`cover_end`); its 6-K
#: releases file the counts each quarter. Nebius's cover of April 2026
#: (253.0M, landed on 2025-12-31) still stood after its Q2 2026 6-K counted
#: 280.4M basic shares, and its market value read $35.8bn against ~$39.7bn.
#: Q1's counts (90 days on) are about as old as the cover itself; Q2's (181)
#: are newer. A domestic filer lands a cover on each 10-Q's quarter and is
#: never this far behind unless two covers in a row are missing.
STALE_COVER_DAYS = 120
_STALE_COVER = f"(dateDiff('day', c.cover_end, f.count_end) > {STALE_COVER_DAYS})"


def _value_shares(diluted: str, cover: str, basic: str = "NULL", stale: str = "0") -> str:
    """The shares a market value is struck on (see PARTIAL_COVER): the cover,
    unless it is under PARTIAL_COVER of the basic count (the diluted count
    where no basic is filed); then the diluted count, else the basic. With
    neither count the cover stands, as greatest() let it: IREN's
    fiscal-year-end row carries none (its Q4 count is in the 10-K only), and a
    NULL comparison cost it its market cap: `x >= k * NULL` is NULL, not false.

    A `stale` cover (STALE_COVER_DAYS) gives way to a higher weighted BASIC
    count, never to a diluted one (Prologis's and Digital Realty's diluted
    counts add operating-partnership units: +3.9% and +8.1% where their 10-Q
    covers are missing), never to a lower one and never to none (On
    Holding's 6-K quarters carry no count: NULL there erased its market
    value in a first draft of this rule): after buybacks
    the old cover is the nearer, and a one-class basic count (an Up-C's Class
    A) under an all-class cover must not shrink it."""
    ref = f"coalesce({basic}, {diluted})"
    return (f"if({_cover_stands(diluted, cover, basic, stale)}, {cover}, "
            f"if({cover} >= {PARTIAL_COVER} * {ref}, {basic}, coalesce({diluted}, {basic})))")


def _cover_stands(diluted: str, cover: str, basic: str = "NULL", stale: str = "0") -> str:
    """Whether the cover count is the market value's (`_value_shares`)."""
    ref = f"coalesce({basic}, {diluted})"
    return (f"(({ref} IS NULL OR {cover} >= {PARTIAL_COVER} * {ref})"
            f" AND NOT ({stale} AND ifNull({basic} > {cover}, 0)))")


# A filer with no cover joins as 0, and with no other count on the row "the
# cover stood": PDD, BIDU, BP and Sea were worth nothing. No count is no value.
COVER = "nullIf(c.shares, 0)"
_SH = _value_shares(f"f.shares_outstanding * {_K('f.shares_filed')}", f"{COVER} * {_K('c.shares_filed')}",
                    f"f.weighted_basic * {_K('f.shares_filed')}", _STALE_COVER)
_MC = f"(p.close * {_SH} / {_R})"  # market cap
# A filer with no debt line is debt-free, not of unknown value: the bare
# `f.net_debt` is NULL there, which blanked EV, EV/EBITDA and EV/revenue for
# every debt-free company. The rule the market snapshot already applies.
# Redeemable noncontrolling interest is a claim ahead of the common too
# (`compute._NCI`, the snapshot's `nci_claims`): Applied Digital's subsidiary
# preferred, $2.01bn in temporary equity, was missing from its EV.
# Not for an issuer whose cover lists several classes (`class_shares`): in an
# Up-C the redeemable units belong to the holders of the paired Class B or C
# shares the cover count already prices (Intuitive Machines $1.19bn, EVgo,
# ProKidney); added, the claim counted twice.
_NCI_EV = "if(p.symbol IN (SELECT symbol FROM class_shares), 0, coalesce(f.nci_claims, 0))"
_EV = (f"({_MC} + coalesce(f.net_debt, 0 - coalesce(f.cash_and_equivalents, 0)"
       f" - coalesce(f.short_term_investments, 0)) + {_NCI_EV})")  # enterprise value


# Book value on the same owners as the market value. An Up-C's market value
# counts every unit through the cover, its stockholders' equity is Class A's
# part alone: Quantinuum's $17.0bn over $454M read 37x book, over the whole
# company's $2.92bn 5.8x. The partners' part is the noncontrolling interest,
# in or outside permanent equity.
_BOOK = (f"(f.stockholders_equity + if(p.symbol IN ({UP_C_SQL}), "
         "coalesce(f.minority_interest, 0) + coalesce(f.nci_claims, 0), 0))")


#: A snapshot filed longer ago than this describes a company that has stopped
#: filing. Advantest deregistered in 2015; priced on its fiscal 2015 statements
#: its P/E read 349 and its P/S 123 against today's market cap.
STALE_SNAPSHOT_DAYS = 548


def _valuation(metric_id: str, expr: str) -> str:
    fresh = f"if(dateDiff('day', f.filed, p.dt) <= {STALE_SNAPSHOT_DAYS}, {expr}, NULL)"
    return (
        f"-- {metric_id} (Tier 2)\n"
        f"SELECT p.symbol AS symbol, p.dt AS dt,\n    {fresh} AS {metric_id}\n"
        f"{_VAL_FROM}\n"
        f"ORDER BY p.symbol, p.dt"
    )


_VALUATION = {
    "market_cap": _MC,
    "enterprise_value": _EV,
    "pe_ratio": f"if(f.ttm_eps > 0, p.close / (f.ttm_eps / {_K('f.shares_filed')} * {_R}), NULL)",
    "ev_ebitda": f"if(f.ttm_ebitda > 0, {_EV} / f.ttm_ebitda, NULL)",
    "ev_revenue": f"if(f.ttm_revenue > 0, {_EV} / f.ttm_revenue, NULL)",
    "price_to_sales": f"if(f.ttm_revenue > 0, {_MC} / f.ttm_revenue, NULL)",
    "price_to_book": f"if({_BOOK} > 0, {_MC} / {_BOOK}, NULL)",
    "price_to_fcf": f"if(f.ttm_fcf > 0, {_MC} / f.ttm_fcf, NULL)",
    "fcf_yield": f"if({_MC} > 0, f.ttm_fcf / {_MC} * 100, NULL)",
    "dividend_yield": f"if({_MC} > 0, f.ttm_dividends / {_MC} * 100, NULL)",
    "altman_z_score": (
        "if(f.total_assets > 0 AND f.total_liabilities > 0,\n"
        "   1.2 * (f.working_capital / f.total_assets)\n"
        "   + 1.4 * (f.retained_earnings / f.total_assets)\n"
        "   + 3.3 * (f.ttm_ebit / f.total_assets)\n"
        f"   + 0.6 * ({_MC} / f.total_liabilities)\n"
        "   + 1.0 * (f.ttm_revenue / f.total_assets), NULL)"
    ),
}

EXECUTORS.update({mid: (lambda e=expr, m=mid: _valuation(m, e)) for mid, expr in _VALUATION.items()})


# --- Stability / consistency (dispersion over a trailing 20-quarter window) ---
_W20 = "PARTITION BY symbol ORDER BY period_end ROWS BETWEEN 19 PRECEDING AND CURRENT ROW"
_MINP = 12  # need >= 12 usable periods

# Reusable YoY-revenue-growth series (per quarter), for the growth-based metrics.
_YOY_SERIES = (
    "    SELECT symbol, period_end,\n"
    "        if(full AND prev > 0, (cur / prev - 1) * 100, NULL) AS g\n"
    "    FROM (\n"
    "        SELECT symbol, period_end, cur, full,\n"
    f"            lagInFrame(cur, 4) OVER ({_ORD}) AS prev\n"
    "        FROM (\n"
    f"            SELECT symbol, period_end, {ttm('revenue')} AS cur, ({ENOUGH}) AS full\n"
    f"            FROM financials_q WINDOW w4 AS ({W4})\n"
    "        )\n"
    "    )"
)


#: The damping term in `1 - stddev / (D + |mean|)`, in the series' own units.
#: The registry's formula is written for fractions (D = 1); a series held in
#: percent needs D = 100, or a steady 10% grower whose growth moves 15 points
#: scores 1 - 15/11, clamped to 0. That is what happened: revenue and FCF
#: stability read 0 for most of the universe, NVIDIA's included.
PERCENT_DAMPING = 100


def _stability_direct(metric_id: str, value_expr: str, damped: bool = True,
                      damping: float = 1) -> str:
    avg = "avg(m) OVER w20"
    denom = f"({damping} + abs({avg}))" if damped else avg
    return (
        f"-- {metric_id}: 1 - dispersion (CV) over trailing 20q (>= {_MINP} periods)\n"
        f"SELECT symbol, period_end,\n"
        f"    if(count(m) OVER w20 >= {_MINP},\n"
        f"       greatest(least(1 - stddevPop(m) OVER w20 / nullIf({denom}, 0), 1), 0),\n"
        f"       NULL) AS {metric_id}\n"
        f"FROM (\n"
        f"    SELECT symbol, period_end, ({value_expr}) AS m FROM financials_q\n"
        f") s\n"
        f"WINDOW w20 AS ({_W20})\n"
        f"ORDER BY symbol, period_end"
    )


def margin_stability() -> str:
    return _stability_direct(
        "margin_stability", "operating_income / nullIf(revenue, 0) * 100", damped=False
    )


def fcf_stability() -> str:
    return _stability_direct(
        "fcf_stability", f"{FCF} / nullIf(revenue, 0) * 100",
        damping=PERCENT_DAMPING,
    )


def eps_stability() -> str:
    return _stability_direct("eps_stability", "eps_diluted_on_basis")


def revenue_stability() -> str:
    return (
        "-- revenue_stability: 1 - CV of YoY revenue growth over 20q\n"
        "SELECT symbol, period_end,\n"
        f"    if(count(g) OVER w20 >= {_MINP},\n"
        f"       greatest(least(1 - stddevPop(g) OVER w20 / nullIf({PERCENT_DAMPING} + abs(avg(g) OVER w20), 0), 1), 0),\n"
        "       NULL) AS revenue_stability\n"
        "FROM (\n"
        f"{_YOY_SERIES}\n"
        ") s\n"
        f"WINDOW w20 AS ({_W20})\n"
        "ORDER BY symbol, period_end"
    )


def growth_consistency_score() -> str:
    return (
        "-- growth_consistency_score: fraction of 20q periods with positive YoY growth\n"
        "SELECT symbol, period_end,\n"
        f"    if(count(g) OVER w20 >= {_MINP},\n"
        "       sum(g > 0) OVER w20 / count(g) OVER w20, NULL) AS growth_consistency_score\n"
        "FROM (\n"
        f"{_YOY_SERIES}\n"
        ") s\n"
        f"WINDOW w20 AS ({_W20})\n"
        "ORDER BY symbol, period_end"
    )


EXECUTORS.update({
    "margin_stability": margin_stability,
    "fcf_stability": fcf_stability,
    "eps_stability": eps_stability,
    "revenue_stability": revenue_stability,
    "growth_consistency_score": growth_consistency_score,
})


# --- Insider (Form 4) family, trailing 180d as-of {as_of} (a bind param) ------
# Open-market only: buys code 'P', sells code 'S'. filed <= as_of (PIT).
# FINAL: a reloaded partition holds each filing twice until the table merges,
# and a sum over both doubles it.
_INS_FROM = (
    "FROM insider_transactions FINAL\n"
    "WHERE filed <= {as_of} AND txn_date > {as_of} - INTERVAL 180 DAY\n"
    "  AND txn_date <= {as_of}"
)
_CEO = "(insider_role ILIKE '%chief executive%' OR insider_role ILIKE '%CEO%')"


def _insider(metric_id: str, expr: str) -> str:
    return (
        f"-- {metric_id} (trailing 180d as of {{as_of}})\n"
        f"SELECT symbol, {expr} AS {metric_id}\n"
        f"{_INS_FROM}\n"
        f"GROUP BY symbol\n"
        f"ORDER BY symbol"
    )


def net_insider_shares() -> str:
    return _insider("net_insider_shares", "sumIf(shares, code = 'P') - sumIf(shares, code = 'S')")


def net_insider_value() -> str:
    return _insider("net_insider_value", "sumIf(value, code = 'P') - sumIf(value, code = 'S')")


def insider_buy_sell_ratio() -> str:
    return _insider("insider_buy_sell_ratio",
                    "sumIf(value, code = 'P') / nullIf(sumIf(value, code = 'S'), 0)")


def ceo_net_buying() -> str:
    return _insider("ceo_net_buying",
                    f"sumIf(value, code = 'P' AND {_CEO}) - sumIf(value, code = 'S' AND {_CEO})")


def avg_insider_buy_price() -> str:
    return _insider("avg_insider_buy_price",
                    "sumIf(shares * price, code = 'P') / nullIf(sumIf(shares, code = 'P'), 0)")


# --- Activist (13D/13G) family, as-of {as_of} --------------------------------
def _activist_latest() -> str:
    # latest reported pct per (symbol, filer) with filed <= as_of
    return (
        "SELECT symbol, filer_name, argMax(pct_of_class, filed) AS latest_pct, "
        "argMax(filing_type, filed) AS ft\n"
        "    FROM activist_positions FINAL WHERE filed <= {as_of}\n"
        "    GROUP BY symbol, filer_name"
    )


def activist_ownership_pct() -> str:
    return (
        "-- activist_ownership_pct: largest current 5%+ stake\n"
        "SELECT symbol, max(latest_pct) AS activist_ownership_pct\n"
        f"FROM (\n    {_activist_latest()}\n)\nGROUP BY symbol\nORDER BY symbol"
    )


def activist_position_count() -> str:
    return (
        "-- activist_position_count: distinct current 5%+ filers\n"
        "SELECT symbol, countIf(latest_pct >= 5) AS activist_position_count\n"
        f"FROM (\n    {_activist_latest()}\n)\nGROUP BY symbol\nORDER BY symbol"
    )


def new_activist_position() -> str:
    return (
        "-- new_activist_position: new 13D activist filings in trailing 90d\n"
        # Distinct (filed, filer): a reloaded partition holds each filing twice
        # until the table merges, and a row count would double it.
        "SELECT symbol, uniqExactIf((filed, filer_name), filing_type = '13D') AS new_activist_position\n"
        "FROM activist_positions\n"
        "WHERE filed <= {as_of} AND filed > {as_of} - INTERVAL 90 DAY\n"
        "GROUP BY symbol\nORDER BY symbol"
    )


# --- Institutional new positions (cross-quarter via per-holder lag) -----------
def institutional_new_positions() -> str:
    return (
        "-- institutional_new_positions: filers opening a position this quarter\n"
        "SELECT symbol, period_end, countIf(held AND NOT held_prev) AS institutional_new_positions\n"
        "FROM (\n"
        "    SELECT symbol, holder_cik, period_end,\n"
        "        sh > 0 AS held,\n"
        "        lagInFrame(sh > 0) OVER (PARTITION BY symbol, holder_cik ORDER BY period_end) AS held_prev\n"
        "    FROM (\n"
        "        SELECT symbol, holder_cik, period_end, sum(shares) AS sh\n"
        f"        FROM {_HOLD} WHERE filed <= {{as_of}}\n"
        "        GROUP BY symbol, holder_cik, period_end\n"
        "    )\n"
        ") t\n"
        "GROUP BY symbol, period_end\nORDER BY symbol, period_end"
    )


# --- Piotroski F-Score: 9 YoY fundamental-strength signals (0..9) ------------
#: The figures a Piotroski year must carry: four quarters of the two flows its
#: profitability signals sum, and the assets they are scaled by.
_F_SCORE_INPUTS = ("count(net_income) OVER w4 = 4 AND count(operating_cash_flow) OVER w4 = 4 "
                   "AND total_assets IS NOT NULL")


def piotroski_f_score() -> str:
    gp = "coalesce(gross_profit, revenue - cost_of_revenue)"
    return (
        "-- piotroski_f_score: sum of 9 binary signals (each vs one year ago)\n"
        "SELECT symbol, period_end,\n"
        "    if(full AND full_prev AND roa_prev IS NOT NULL,\n"
        "         ifNull(ni_ttm > 0, 0)\n"
        "       + ifNull(ocf_ttm > 0, 0)\n"
        "       + ifNull(roa > roa_prev, 0)\n"
        "       + ifNull(ocf_ttm > ni_ttm, 0)\n"
        "       + ifNull(leverage < leverage_prev, 0)\n"
        "       + ifNull(current_ratio > current_ratio_prev, 0)\n"
        "       + ifNull(shares_diluted <= shares_diluted_prev, 0)\n"
        "       + ifNull(gross_margin > gross_margin_prev, 0)\n"
        "       + ifNull(asset_turnover > asset_turnover_prev, 0),\n"
        "       NULL) AS piotroski_f_score\n"
        "FROM (\n"
        "    SELECT symbol, period_end, full, ni_ttm, ocf_ttm, shares_diluted,\n"
        "        roa, leverage, current_ratio, gross_margin, asset_turnover,\n"
        "        lagInFrame(full, 4) OVER wsym AS full_prev,\n"
        "        lagInFrame(roa, 4) OVER wsym AS roa_prev,\n"
        "        lagInFrame(leverage, 4) OVER wsym AS leverage_prev,\n"
        "        lagInFrame(current_ratio, 4) OVER wsym AS current_ratio_prev,\n"
        "        lagInFrame(shares_diluted, 4) OVER wsym AS shares_diluted_prev,\n"
        "        lagInFrame(gross_margin, 4) OVER wsym AS gross_margin_prev,\n"
        "        lagInFrame(asset_turnover, 4) OVER wsym AS asset_turnover_prev\n"
        "    FROM (\n"
        # On one share basis: a reverse split is no buyback (Energous' 1-for-30
        # passed the "no dilution" test while it tripled its share count).
        "        SELECT symbol, period_end, shares_diluted_on_basis AS shares_diluted,\n"
        # A year is scored on its figures, not on four rows: Nebius's 6-K
        # quarters carry revenue alone (2024's net income alone), every signal
        # on a missing figure counted as a fail, and it read 0/9.
        f"            ({ENOUGH} AND {_F_SCORE_INPUTS}) AS full,\n"
        f"            {ttm('net_income')} AS ni_ttm,\n"
        f"            {ttm('operating_cash_flow')} AS ocf_ttm,\n"
        f"            {ttm('net_income')} / nullIf(total_assets, 0) AS roa,\n"
        "            (debt_current + debt_noncurrent) / nullIf(total_assets, 0) AS leverage,\n"
        "            current_assets / nullIf(current_liabilities, 0) AS current_ratio,\n"
        f"            {ttm(gp)} / nullIf({ttm('revenue')}, 0) AS gross_margin,\n"
        f"            {ttm('revenue')} / nullIf(total_assets, 0) AS asset_turnover\n"
        f"        FROM financials_q WINDOW w4 AS ({W4})\n"
        "    )\n"
        f"    WINDOW wsym AS ({_ORD})\n"
        ") t\n"
        "ORDER BY symbol, period_end"
    )


# --- Beneish M-Score: eight year-over-year indices of manipulation ------------
#: The yearly flows a Beneish year sums over four quarters, each filed in all
#: four (alias: source). Named apart from the columns they sum.
_M_FLOWS = {
    "rev_y": "revenue",
    "gp_y": "coalesce(gross_profit, revenue - cost_of_revenue)",
    "sga_y": "selling_general_admin",
    "dep_y": "depreciation_amortization",
    "ni_y": "net_income",
    "ocf_y": "operating_cash_flow",
}
#: Balances read at each year's end.
_M_BALANCES = ("receivables", "current_assets", "ppe_net", "total_assets",
               "current_liabilities", "debt_noncurrent")


def beneish_m_score() -> str:
    flows = ",\n".join(f"            if(count({src}) OVER w4 = 4, {ttm(src)}, NULL) AS {a}"
                        for a, src in _M_FLOWS.items())
    cols = tuple(_M_FLOWS) + _M_BALANCES
    lags = ",\n".join(f"            lagInFrame({c}, 4) OVER wsym AS {c}_p" for c in cols)
    idx = {
        "dsri": "(receivables / nullIf(rev_y, 0)) / nullIf(receivables_p / nullIf(rev_y_p, 0), 0)",
        "gmi": "(gp_y_p / nullIf(rev_y_p, 0)) / nullIf(gp_y / nullIf(rev_y, 0), 0)",
        "aqi": ("(1 - (current_assets + ppe_net) / nullIf(total_assets, 0))"
                " / nullIf(1 - (current_assets_p + ppe_net_p) / nullIf(total_assets_p, 0), 0)"),
        "sgi": "rev_y / nullIf(rev_y_p, 0)",
        "depi": "(dep_y_p / nullIf(dep_y_p + ppe_net_p, 0)) / nullIf(dep_y / nullIf(dep_y + ppe_net, 0), 0)",
        "sgai": "(sga_y / nullIf(rev_y, 0)) / nullIf(sga_y_p / nullIf(rev_y_p, 0), 0)",
        "lvgi": ("((current_liabilities + debt_noncurrent) / nullIf(total_assets, 0))"
                 " / nullIf((current_liabilities_p + debt_noncurrent_p) / nullIf(total_assets_p, 0), 0)"),
        "tata": "(ni_y - ocf_y) / nullIf(total_assets, 0)",
    }
    m = ("-4.84 + 0.920 * dsri + 0.528 * gmi + 0.404 * aqi + 0.892 * sgi + 0.115 * depi"
         " - 0.172 * sgai + 4.679 * tata - 0.327 * lvgi")
    return (
        "-- beneish_m_score: eight indices, this trailing year against the one before\n"
        # A missing index is no score: a NULL anywhere makes the sum NULL.
        f"SELECT symbol, period_end, if(isFinite({m}), {m}, NULL) AS beneish_m_score\n"
        "FROM (\n"
        "    SELECT symbol, period_end,\n"
        + ",\n".join(f"        {e} AS {k}" for k, e in idx.items()) + "\n"
        "    FROM (\n"
        "        SELECT symbol, period_end, " + ", ".join(cols) + ",\n"
        + lags + "\n"
        "        FROM (\n"
        "            SELECT symbol, period_end,\n"
        + flows + ",\n"
        + ",\n".join(f"            {b}" for b in _M_BALANCES) + "\n"
        f"            FROM financials_q WINDOW w4 AS ({W4})\n"
        "        )\n"
        f"        WINDOW wsym AS ({_ORD})\n"
        "    )\n"
        ") t\n"
        "ORDER BY symbol, period_end"
    )


EXECUTORS.update({
    "piotroski_f_score": piotroski_f_score,
    "beneish_m_score": beneish_m_score,
    "net_insider_shares": net_insider_shares,
    "net_insider_value": net_insider_value,
    "insider_buy_sell_ratio": insider_buy_sell_ratio,
    "ceo_net_buying": ceo_net_buying,
    "avg_insider_buy_price": avg_insider_buy_price,
    "activist_ownership_pct": activist_ownership_pct,
    "activist_position_count": activist_position_count,
    "new_activist_position": new_activist_position,
    "institutional_new_positions": institutional_new_positions,
})


# --- Institutional closed positions (gap detection over each holder's series) -
def institutional_closed_positions() -> str:
    """Filers that fully exited a position this quarter.

    A closed position leaves no row, so it has to be inferred from an absence.
    The obvious way to do that is a (symbol x holder x quarter) grid, and that
    is what this did — which was affordable at 342 filers and is not at 9,247:
    14.6k symbols x 9.2k holders x 79 quarters is ~10 billion rows, and the
    query dies on the memory limit before producing anything.

    The same absence is visible without materialising it. Number the quarters,
    then walk each (symbol, holder) series: a holder who reports at quarter `i`
    and next reports later than `i + 1` — or never again — closed at `i + 1`.
    That is linear in the rows we actually hold.

    A holder whose last report is the newest quarter in the data is *not*
    counted as having closed: we have no filing yet either way, and a data gap
    must not read as a sale.

    **The quarter grid is per symbol, because settledness is.** `_HOLD` admits a
    quarter that carries at least half the filers that symbol's best quarter
    does, and that test lands differently for each one: 12,892 symbols count
    2026-03-31 as settled, but only the 416 thinly-held ones clear the bar on
    2026-06-30, where filings are still arriving. Numbering the quarters over
    all symbols at once let that in-progress quarter into every symbol's grid,
    and each holder who had simply not filed yet was charged an exit into it —
    NVDA reported 5,740 closures for 2026-06-30, which was not an exodus but its
    entire prior-quarter filer base. Partitioning the grid and the
    last-quarter guard by symbol keeps each series inside the quarters that
    symbol actually has.
    """
    return (
        "-- institutional_closed_positions: filers that fully exited this quarter\n"
        "WITH agg AS (\n"
        "    SELECT symbol, holder_cik, period_end, sum(shares) AS sh\n"
        f"    FROM {_HOLD} WHERE filed <= {{as_of}}\n"
        "    GROUP BY symbol, holder_cik, period_end\n"
        "    HAVING sh > 0\n"
        "),\n"
        "qs AS (\n"
        "    SELECT symbol, period_end,\n"
        "        row_number() OVER (PARTITION BY symbol ORDER BY period_end) AS qi\n"
        "    FROM (SELECT DISTINCT symbol, period_end FROM agg)\n"
        "),\n"
        "seq AS (\n"
        "    SELECT a.symbol AS symbol, a.holder_cik AS holder_cik, q.qi AS qi\n"
        "    FROM agg AS a INNER JOIN qs AS q\n"
        "      ON a.symbol = q.symbol AND a.period_end = q.period_end\n"
        "),\n"
        "ev AS (\n"
        "    SELECT symbol, qi,\n"
        "        leadInFrame(qi, 1, 0) OVER (PARTITION BY symbol, holder_cik ORDER BY qi\n"
        "            ROWS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING) AS nxt\n"
        "    FROM seq\n"
        "),\n"
        "last_q AS (SELECT symbol, max(qi) AS mq FROM qs GROUP BY symbol)\n"
        "SELECT q.period_end AS period_end, e.symbol AS symbol,\n"
        "    count() AS institutional_closed_positions\n"
        "FROM ev AS e\n"
        "INNER JOIN qs AS q ON q.symbol = e.symbol AND q.qi = e.qi + 1\n"
        "INNER JOIN last_q AS l ON l.symbol = e.symbol\n"
        # A next report two or more quarters later is a gap; none at all is an
        # exit, unless this is simply the newest quarter we hold.
        "WHERE (e.nxt = 0 AND e.qi < l.mq) OR e.nxt > e.qi + 1\n"
        "GROUP BY e.symbol, q.period_end\n"
        "ORDER BY symbol, period_end"
    )


# --- Opinionated ownership composites (config-driven, cross-sectional) --------
def _smart_money_ciks() -> list[int]:
    import os

    import yaml
    path = os.path.join(os.path.dirname(__file__), "..", "config", "smart_money.yaml")
    return [f["cik"] for f in yaml.safe_load(open(path)).get("funds", [])]


def smart_money_score() -> str:
    ciks = ", ".join(str(c) for c in _smart_money_ciks())
    return (
        "-- smart_money_score: cross-sectional percentile of net accumulation by a\n"
        "-- curated fund whitelist (see metrics/config/smart_money.yaml). Opinionated.\n"
        "WITH agg AS (\n"
        "    SELECT symbol, period_end, sum(shares) AS sh\n"
        f"    FROM institutional_holdings FINAL WHERE filed <= {{as_of}} AND holder_cik IN ({ciks})\n"
        # A whitelisted fund that has not filed the quarter yet is no seller.
        f"      AND addDays(period_end, {THIRTEEN_F_DUE_DAYS}) <= {{as_of}}\n"
        "    GROUP BY symbol, period_end\n"
        "),\n"
        "flow AS (\n"
        "    SELECT t.symbol AS symbol, t.period_end AS period_end,\n"
        "        t.sh - t.prev * if(sp.k > 0, sp.k, 1) AS nf\n"
        f"    FROM (SELECT symbol, period_end, sh, lagInFrame(sh) OVER ({_ORD}) AS prev FROM agg) AS t\n"
        f"    LEFT JOIN {_SPLIT_STEP} AS sp ON sp.symbol = t.symbol AND sp.period_end = t.period_end\n"
        ")\n"
        "SELECT symbol, period_end,\n"
        "    round(100 * (rank() OVER (PARTITION BY period_end ORDER BY nf) - 1)\n"
        "          / nullIf(count() OVER (PARTITION BY period_end) - 1, 0), 1) AS smart_money_score\n"
        "FROM flow WHERE nf IS NOT NULL\nORDER BY symbol, period_end"
    )


def insider_confidence_score() -> str:
    # 0.7 * percentile(net insider $) + 0.3 * percentile(distinct buyers), 0..100.
    return (
        "-- insider_confidence_score: net buying + buyer breadth, percentiled. Opinionated.\n"
        "WITH ins AS (\n"
        "    SELECT symbol,\n"
        "        sumIf(value, code = 'P') - sumIf(value, code = 'S') AS net_val,\n"
        "        uniqExactIf(insider_name, code = 'P') AS buyers\n"
        "    FROM insider_transactions FINAL\n"
        "    WHERE filed <= {as_of} AND txn_date > {as_of} - INTERVAL 180 DAY\n"
        "    GROUP BY symbol\n"
        ")\n"
        "SELECT symbol, round(100 * (0.7 * pv + 0.3 * pb), 1) AS insider_confidence_score\n"
        "FROM (\n"
        "    SELECT symbol,\n"
        "        (rank() OVER (ORDER BY net_val) - 1) / nullIf(count() OVER () - 1, 0) AS pv,\n"
        "        (rank() OVER (ORDER BY buyers) - 1) / nullIf(count() OVER () - 1, 0) AS pb\n"
        "    FROM ins\n"
        ")\nORDER BY symbol"
    )


EXECUTORS.update({
    "institutional_closed_positions": institutional_closed_positions,
    "smart_money_score": smart_money_score,
    "insider_confidence_score": insider_confidence_score,
})


def render(metric_id: str) -> str:
    return EXECUTORS[metric_id]()


if __name__ == "__main__":
    mid = sys.argv[1] if len(sys.argv) > 1 else "roe"
    print(f"# executor-backed metrics: {', '.join(EXECUTORS)}\n")
    print(render(mid))
