"""Materialize the metric registry into the ClickHouse `metric_values` serving
store — the step that turns the engine from "generates SQL" into "serves data".

Pipeline (all server-side INSERT ... SELECT, no data leaves ClickHouse):
  1. Build base relation VIEWs from the loaded silver tables:
       facts_wide      PIT-resolved pivot of financials_std (argMax by filed),
                       one row per (symbol, period_end, period_type) with fact cols
       financials_q/a  facts_wide filtered to quarterly / annual (executors read these)
       prices          eod_bars, for the price-derived executors
  2. For each metric in dependency order, run its producer's SQL and insert the
     result as long rows (symbol, metric, dt, period_type, value):
       auto     -> compile_sql.inline over facts_wide
       executor -> executors.EXECUTORS[id]() over financials_q/a
       price    -> price_executors.PRICE_EXECUTORS[id]() over prices
  3. Percentile scores (read metric_values) -> metric_values.
  4. scores_wide view over those -> average scores (compounder).

Tier-2 valuation metrics ASOF-join eod_bars to a `fundamentals_snapshot`
(latest-filed fundamentals per price date); both they and the price-analytics
metrics materialize once eod_bars is populated by an equity price feed.
"""
from __future__ import annotations

import contextlib
import os
import re
import sys
import time

_ENGINE = os.path.join(os.path.dirname(__file__), "..", "..", "metrics", "engine")
sys.path.insert(0, _ENGINE)

import compile_sql as C  # noqa: E402
import registry as R  # noqa: E402
import scores as SC  # noqa: E402
from executors import (  # noqa: E402
    _EBIT,
    _NCI_EV,
    EXECUTORS,
    FCF,
    MIN_LISTED_SHARES,
    UP_C_SQL,
    WHOLE_EQUITY,
    WHOLE_NET_INCOME,
)
from plan import classify  # noqa: E402
from price_executors import PRICE_EXECUTORS  # noqa: E402

from src import share_classes  # noqa: E402
from src.limits import MAX_EPS  # noqa: E402
from src.transform import security_lines  # noqa: E402


def _in_clause(symbols) -> str:
    """`symbol IN (...)` filter, or '' for all. Symbols come from our own DB,
    as a list or as a query that returns them (`_ipo_balance_sql`)."""
    if not symbols:
        return ""
    if isinstance(symbols, str):
        return f" WHERE symbol IN ({symbols})"
    return " WHERE symbol IN (" + ", ".join(f"'{s}'" for s in symbols) + ")"


def _and_in(symbols) -> str:
    """The same filter as a further condition: ` AND symbol IN (...)`, or ''."""
    return _in_clause(symbols).replace(" WHERE ", " AND ", 1)


#: How old a long-term debt figure may be and still stand in for a period
#: that did not report one: two quarters, or one year for annual rows.
CARRY_DEBT_DAYS = {"quarterly": 200, "annual": 400}

#: A bank's long-term debt components (normalize._DEBT_COMPONENTS, not
#: imported: the loader does not load the transform layer). Never a carry source.
DEBT_COMPONENT_TAGS = ("FederalHomeLoanBankAdvancesLongTerm", "JuniorSubordinatedNotes", "SubordinatedDebt")


def _carried_debt_sql(symbols=None, period_type: str | None = None) -> str:
    """Long-term debt for periods that reported current debt but no long-term
    line, rolled forward from the most recent earlier (or same-day) figure.

    Some filers tag long-term debt only in the 10-K. Baxter's 10-Qs carry
    short-term borrowings of 0 and no long-term line at all, so its $9.5B of
    debt read as none for every quarter: debt / equity 0, net debt negative.
    A balance-sheet figure is an instant, so the year-end one, adjusted for
    what happened since, describes the company a quarter later far better
    than nothing does.

    The figure is ROLLED forward, not copied: long-term debt issued since the
    source date is added and long-term debt repaid is subtracted, both from
    the quarters' own cash-flow statements (`debt_issued`, `debt_repaid`).
    Tyler repaid its $600M of convertible notes in March 2026; copied, they
    would have stayed on its Q1 balance sheet. A roll-forward that comes to
    nothing or less is not carried at all.

    Deliberately narrow:
      - only the long-term side. Current maturities do get repaid and drop
        off a balance sheet; carrying them would invent debt.
      - only for a period whose filing reported a current-debt line: one that
        reported no debt lines at all stays unknown rather than inferred.
      - only from a figure at most CARRY_DEBT_DAYS old.
    Rows come out shaped like financials_std (symbol, period_end, period_type,
    field, value, filed, first_filed), stamped with the period's own filing
    dates so point-in-time reads see them exactly when the period appeared.
    """
    syms = _and_in(symbols).strip()
    ptype = f"AND period_type = '{period_type}'" if period_type else ""
    # Cumulative net long-term borrowing (issued - repaid) per company, by
    # quarter: the change between two dates is the difference of two reads.
    flow = (
        "SELECT symbol, period_end, sum(net) OVER (PARTITION BY symbol ORDER BY period_end "
        "ROWS UNBOUNDED PRECEDING) AS cum FROM (\n"
        "  SELECT symbol, period_end, sumIf(v, field = 'debt_issued') - "
        "sumIf(v, field = 'debt_repaid') AS net FROM (\n"
        "    SELECT symbol, period_end, field, argMax(value, filed) AS v FROM financials_std\n"
        f"    WHERE period_type = 'quarterly' AND field IN ('debt_issued', 'debt_repaid') {syms}\n"
        "    GROUP BY symbol, period_end, field)\n"
        "  GROUP BY symbol, period_end)"
    )
    return (
        "SELECT symbol, period_end, period_type, 'debt_noncurrent' AS field, value, "
        "filed, first_filed FROM (\n"
        "SELECT c.symbol AS symbol, c.period_end AS period_end, c.period_type AS period_type, "
        "c.filed AS filed, c.first_filed AS first_filed,\n"
        "       n.v + (fc.cum - fn.cum) AS value\n"
        "FROM (SELECT symbol, period_end, period_type, max(filed) AS filed, "
        "             min(first_filed) AS first_filed FROM financials_std\n"
        f"      WHERE field = 'debt_current' {syms} {ptype}\n"
        "      GROUP BY symbol, period_end, period_type) AS c\n"
        "LEFT ANTI JOIN (SELECT DISTINCT symbol, period_end, period_type FROM financials_std\n"
        f"      WHERE field = 'debt_noncurrent' {syms}) AS have\n"
        "  ON have.symbol = c.symbol AND have.period_end = c.period_end "
        "AND have.period_type = c.period_type\n"
        # Carried from a long-term TOTAL only, never from a bank's debt
        # component (`normalize._DEBT_COMPONENTS`): its subordinated notes are a
        # part of its long-term debt, and as the newest earlier figure they
        # would replace the year-end total the carry rolls forward.
        "ASOF JOIN (SELECT symbol, period_end, argMax(value, filed) AS v FROM financials_std\n"
        f"      WHERE field = 'debt_noncurrent' AND tag NOT IN {DEBT_COMPONENT_TAGS!r} {syms}\n"
        "      GROUP BY symbol, period_end) AS n\n"
        "  ON n.symbol = c.symbol AND c.period_end >= n.period_end\n"
        # Unmatched ASOF LEFT JOINs read 0: no flows reported, no adjustment.
        f"ASOF LEFT JOIN ({flow}) AS fc ON fc.symbol = c.symbol AND c.period_end >= fc.period_end\n"
        f"ASOF LEFT JOIN ({flow}) AS fn ON fn.symbol = c.symbol AND n.period_end >= fn.period_end\n"
        "WHERE dateDiff('day', n.period_end, c.period_end) <= "
        f"if(c.period_type = 'annual', {CARRY_DEBT_DAYS['annual']}, {CARRY_DEBT_DAYS['quarterly']})\n"
        ") WHERE value > 0"
    )


def _facts_wide_sql(reg: R.Registry, symbols=None) -> str:
    facts = list(reg.facts)
    # anyIfOrNull, NOT anyIf: with no matching row anyIf returns the type default
    # (0.0), which silently turns a MISSING fact into a ZERO fact — breaking
    # coalesce chains (`gross_profit ?? revenue - cost_of_revenue` picks the 0) and
    # reporting unknowns as real values. OrNull yields NULL so the metric is NULL.
    # An EPS no company earns (`limits.MAX_EPS`) is a mistagged share count.
    cols = ",\n".join(
        f"    anyIfOrNull(v, field = '{f}'"
        + (f" AND abs(v) <= {MAX_EPS}" if f in ("eps_diluted", "eps_basic") else "")
        + f") AS {f}" for f in facts)
    # EPS and the diluted count again, on today's share basis, for per-share
    # GROWTH: a split after the filing that supplied the figure is applied, as
    # /statements does. Alphabet's 2019 EPS was filed at $49.16, before its
    # 20-for-1, and its 3-year EPS CAGR read -50%. The as-filed columns stay
    # what valuation reads: they pair with the price as it traded.
    cols += (f",\n    anyIfOrNull(v / factor, field = 'eps_diluted' AND abs(v / factor) <= {MAX_EPS}) AS eps_diluted_on_basis"
             ",\n    anyIfOrNull(v * factor, field = 'shares_diluted') AS shares_diluted_on_basis"
             ",\n    anyIfOrNull(v * factor, field = 'shares_basic') AS shares_basic_on_basis")
    # A fiscal Q4's balance sheet is filed only in the 10-K, as annual rows at
    # the same period end, so the quarterly row carried income and no equity,
    # assets or debt until the next 10-Q repeated them: Costco's ROE read null
    # for its August 2026 quarter and its F-score fell from 7 to 4. Those
    # instants are offered to the quarterly row as a fallback, as the snapshot
    # does (`_annual_instants_sql`): a quarterly figure always wins, then the
    # annual one, then a carried debt line (an estimate). Flows never come
    # from here.
    balance = ", ".join(f"'{f}'" for f in facts if reg.facts[f].raw.get("statement") == "balance")
    # Relabelled outside the filter: a SELECT alias shadows the column in WHERE.
    annual_instants = (
        "SELECT symbol, period_end, 'quarterly' AS period_type, field, value, filed, 1 AS prio\n"
        "          FROM (SELECT symbol, period_end, field, value, filed FROM financials_std\n"
        f"            WHERE period_type = 'annual' AND field IN ({balance}){_and_in(symbols)}\n"
        "            AND (symbol, period_end) IN (SELECT symbol, period_end FROM financials_std\n"
        f"                 WHERE period_type = 'quarterly'{_and_in(symbols)}))"
    )
    return (
        "SELECT symbol, period_end, period_type,\n" + cols + "\n"
        "FROM (\n"
        "    SELECT g.symbol AS symbol, period_end, period_type, field, v,\n"
        # Only the fields that use it; the box runs near its memory ceiling.
        "        if(field NOT IN ('eps_diluted', 'shares_diluted', 'shares_basic')\n"
        "           OR empty(arrayFilter(x -> x.1 > last_filed, s.splits)), 1.0,\n"
        "           arrayProduct(arrayMap(x -> x.2, arrayFilter(x -> x.1 > last_filed, s.splits))))\n"
        "        AS factor\n"
        "    FROM (\n"
        "    SELECT symbol, period_end, period_type, field, argMax(value, (prio, filed)) AS v,\n"
        "        max(filed) AS last_filed\n"
        # Filed facts, a fiscal Q4's year-end instants, and long-term debt
        # carried into periods that left it out (see _carried_debt_sql).
        "    FROM (SELECT symbol, period_end, period_type, field, "
        f"{share_classes.own_value()} AS value, filed, 2 AS prio\n"
        f"          FROM financials_std{_in_clause(symbols)}\n"
        f"          UNION ALL {annual_instants}\n"
        "          UNION ALL SELECT symbol, period_end, period_type, field, value, filed, 0 AS prio\n"
        f"          FROM ({_carried_debt_sql(symbols)}))\n"
        "    GROUP BY symbol, period_end, period_type, field\n"
        "    ) AS g\n"
        "    LEFT JOIN (SELECT symbol, groupArray((dt, amount)) AS splits FROM corporate_actions FINAL\n"
        f"               WHERE kind = 'split' AND amount > 0{_and_in(symbols)} GROUP BY symbol) AS s\n"
        "        ON s.symbol = g.symbol\n"
        ")\n"
        "GROUP BY symbol, period_end, period_type\n"
        # Keep any period carrying real statement content.
        #
        # This used to require `revenue IS NOT NULL`, to drop phantom quarters
        # built from dei cover-page dates. Those are now removed at source in
        # `transform/normalize.py`, so the revenue test no longer defends
        # anything — it only excluded companies that HAVE no revenue line.
        #
        # A pre-revenue filer is not an empty one: Oklo reports a $48.5m
        # quarterly loss every quarter and had 21 of its 23 quarters discarded.
        # Platform-wide that was 131,846 periods across 7,440 symbols, and 2,162
        # symbols excluded outright — 27% of the universe getting no metrics
        # because they do not sell anything yet.
        #
        # The test is for an INCOME-STATEMENT signal, not statement content of
        # any kind. Accepting a balance sheet alone kept 300,447 periods against
        # 222,052 here — a 35% larger working set on a box whose ClickHouse
        # already runs at 82% of its ceiling, and it blew the memory budget:
        # 2,242 batch failures and 79 of 89 metrics materialised. Those extra
        # periods carry no income line, so they cannot feed the income-derived
        # metrics this relation exists for.
        "HAVING revenue IS NOT NULL OR net_income IS NOT NULL "
        "OR operating_income IS NOT NULL"
    )


#: How far back price-derived metrics are computed, in years.
#:
#: eod_bars holds full history (some symbols reach 1970) because charts want it
#: and 8.6M rows is cheap. Metrics are different: the registry emits one row per
#: metric per symbol per price date, so an unbounded window multiplies decades of
#: daily bars by ~109 metrics and produced 128M+ rows — enough to exhaust the
#: server mid-rebuild. A P/E from 1974 has no analytical use; ten years does.
METRIC_HISTORY_YEARS = int(os.environ.get("METRIC_HISTORY_YEARS", "10"))

#: Which price relation the price-dependent metrics read.
#:
#: `price_marks` (the default) is derived from 13F filings and is public domain,
#: so every metric computed from it may be resold. `eod_bars` holds vendor-scraped
#: prices that may not be redistributed — selecting it gives daily granularity and
#: the full price-analytics family, but everything computed from it is then
#: internal-use only, and `metric_values` carries no source column to say so.
#: Change it deliberately.
METRIC_PRICE_SOURCE = os.environ.get("METRIC_PRICE_SOURCE", "price_marks")

#: Sampling frequency for price-derived metrics: 'daily', 'weekly' or 'monthly'.
#:
#: Valuation ratios move slowly, so a daily grid is mostly redundant detail at
#: ~5x (weekly) or ~21x (monthly) the storage. The most recent bar always
#: survives sampling — whichever bucket it falls in, it is that bucket's last —
#: so the latest value stays exact.
METRIC_PRICE_FREQUENCY = os.environ.get("METRIC_PRICE_FREQUENCY", "weekly")

_FREQ_BUCKETS = {
    "daily": None,
    "weekly": "toMonday(dt)",
    "monthly": "toStartOfMonth(dt)",
}


#: Each symbol's newest close that may be resold daily: IEX's, as the market
#: snapshot settled it (transform/market_snapshot.py) — the latest session in
#: its window, withheld while a split-sized move waits for the filing that
#: settles the share count. Only a close newer than the symbol's last mark is
#: taken, so the marks keep the history and IEX moves the newest point: market
#: value and the multiples were otherwise as stale as the last quarter-end (ServiceNow's
#: market cap read $138.6bn a month after its 30 September mark, against $156bn
#: at the close). IEX's terms ask for credit wherever it is shown; see
#: `licensing.VALUATION_ATTRIBUTION`.
_LATEST_IEX_CLOSE_SQL = (
    "SELECT s.symbol AS symbol, s.price_date AS dt, s.price AS close, s.price AS adj_close, "
    "NULL AS high, NULL AS low, NULL AS volume "
    "FROM (SELECT symbol, assumeNotNull(price_date) AS price_date, assumeNotNull(price) AS price "
    "FROM market_snapshot FINAL "
    "WHERE as_of = (SELECT max(as_of) FROM market_snapshot) AND price_source = 'iex' "
    "AND split_factor = 1 AND price > 0 AND price_date IS NOT NULL{and_in}) AS s "
    "LEFT JOIN (SELECT symbol, max(dt) AS last_mark FROM price_marks{where} GROUP BY symbol) AS m "
    "ON m.symbol = s.symbol "
    "WHERE m.symbol = '' OR s.price_date > m.last_mark"
)


def _has_table(client, name: str) -> bool:
    rows = client.query(f"EXISTS TABLE {name}").result_rows
    return bool(rows) and str(rows[0][0]).strip() == "1"


def _prices_sql(symbols=None, years: int | None = None, frequency: str | None = None,
                source: str | None = None, latest_iex: bool = False) -> str:
    """The `prices` relation the price executors read, windowed and downsampled.

    `source` selects the relation: `price_marks` (13F-derived, quarterly, public
    domain) or `eod_bars` (vendor bars, daily, internal use). It is a parameter
    and not only an env read so a caller — a test, or an internal recompute —
    can pin it without reaching through the environment.
    """
    years = METRIC_HISTORY_YEARS if years is None else years
    source = source or METRIC_PRICE_SOURCE
    frequency = (frequency or METRIC_PRICE_FREQUENCY).lower()
    if frequency not in _FREQ_BUCKETS:
        raise ValueError(
            f"unknown METRIC_PRICE_FREQUENCY {frequency!r}; "
            f"expected one of {sorted(_FREQ_BUCKETS)}"
        )

    where = _in_clause(symbols)
    if years > 0:
        floor = f"dt >= subtractYears(today(), {years})"
        where = f"{where} AND {floor}" if where else f" WHERE {floor}"

    if source == "price_marks":
        # Marks are one closing price per fiscal quarter, derived from 13F
        # filings — the only US equity price data we may redistribute. They
        # carry no open/high/low/volume, so the price-analytics family (moving
        # averages, RSI, dollar volume) yields NULL and is dropped on insert,
        # which is the honest outcome: those metrics are not computable from a
        # quarterly mark. The valuation family needs only `close` and works.
        #
        # `adj_close` mirrors `close` because a mark is unadjusted by
        # construction — it is the price as traded on the day, which is what an
        # as-reported share count and EPS belong beside.
        cols = ("symbol, dt, close, close AS adj_close, "
                "NULL AS high, NULL AS low, NULL AS volume")
        marks = f"SELECT {cols} FROM price_marks{where}"
        if not latest_iex:
            return marks
        latest = _LATEST_IEX_CLOSE_SQL.format(and_in=_and_in(symbols), where=_in_clause(symbols))
        return f"{marks}\nUNION ALL\n{latest}"

    # FINAL: a re-ingest leaves a second copy of a bar until the table merges,
    # and every window would count that day twice (Marvell's six-month return
    # read -5.7% against +60.7%).
    cols = "symbol, dt, close, adj_close, high, low, volume"
    bucket = _FREQ_BUCKETS[frequency]
    if bucket is None:
        return f"SELECT {cols} FROM eod_bars FINAL{where}"
    # Keep only the last bar of each bucket, selected by membership rather than
    # by aggregation.
    #
    # The obvious formulation — SELECT argMax(dt, dt) AS dt ... GROUP BY bucket —
    # cannot be used, even wrapped in a subquery. Executors filter and ASOF-join
    # on `dt`, ClickHouse pushes those predicates down into the subquery, and
    # every one of them fails with "Aggregate function argMax(dt, dt) AS dt is
    # found in WHERE" (ILLEGAL_AGGREGATION). Selecting whole rows by an IN set
    # leaves `dt` an ordinary column, so pushdown is harmless.
    keys = (
        f"SELECT symbol, max(dt) FROM eod_bars FINAL{where} "
        f"GROUP BY symbol, {bucket}"
    )
    membership = f"(symbol, dt) IN ({keys})"
    outer_where = f"{where} AND {membership}" if where else f" WHERE {membership}"
    return f"SELECT {cols} FROM eod_bars FINAL{outer_where}"


#: Fact statements summed over a trailing year; every other fact (balance
#: sheet, cover page) is an instant, read at the quarter end.
_FLOW_STATEMENTS = ("income", "cashflow")


def _facts_ttm_sql(reg: R.Registry) -> str:
    """facts_wide's quarterly rows with every flow fact replaced by its trailing
    twelve months: four quarters that all report it, consecutive (the oldest at
    most ~three quarters back), else NULL. The rule `_quarterly_snapshot_sql`
    applies to the valuation inputs."""
    contiguous = "dateDiff('day', min(period_end) OVER w4, period_end) <= 300"
    cols = []
    for f in reg.facts:
        if reg.facts[f].raw.get("statement") in _FLOW_STATEMENTS:
            cols.append(f"    if(count({f}) OVER w4 = 4 AND {contiguous}, sum({f}) OVER w4, NULL) AS {f}")
        else:
            cols.append(f"    {f}")
    cols.append(f"    if(count(whole_net_income) OVER w4 = 4 AND {contiguous}, "
                "sum(whole_net_income) OVER w4, NULL) AS whole_net_income")
    cols.append("    whole_equity")
    return ("SELECT symbol, period_end, 'ttm' AS period_type,\n" + ",\n".join(cols) + "\n"
            "FROM financials_q\n"
            "WINDOW w4 AS (PARTITION BY symbol ORDER BY period_end ROWS BETWEEN 3 PRECEDING AND CURRENT ROW)")


def _is_ttm(reg: R.Registry, mid: str) -> bool:
    """The registry declares a trailing-twelve-month form of the metric."""
    m = reg.metrics[mid].raw
    return bool(m.get("ttm_default")) or "ttm" in (m.get("period_types") or [])


def build_views(client, reg: R.Registry, symbols=None) -> None:
    """Base relations, optionally scoped to a symbol batch (bounded-memory compute)."""
    wide = share_classes.with_covers(client, _facts_wide_sql(reg, symbols))
    # Named here, once: as a subquery in the view it was planned again by every
    # metric read from it.
    ups = ([r[0] for r in client.query(UP_C_SQL).result_rows]
           if _has_table(client, "class_shares") else [])
    ids = ", ".join(f"'{s}'" for s in sorted(ups) if symbols is None or s in set(symbols)) or "''"
    whole = (f"{WHOLE_NET_INCOME.replace(UP_C_SQL, ids)} AS whole_net_income, "
             f"{WHOLE_EQUITY.replace(UP_C_SQL, ids)} AS whole_equity")
    client.command(f"CREATE OR REPLACE VIEW facts_wide AS SELECT *, {whole} FROM (\n{wide}\n)")
    client.command("CREATE OR REPLACE VIEW financials_q AS "
                   "SELECT * FROM facts_wide WHERE period_type = 'quarterly'")
    client.command("CREATE OR REPLACE VIEW financials_a AS "
                   "SELECT * FROM facts_wide WHERE period_type = 'annual'")
    client.command(f"CREATE OR REPLACE VIEW facts_ttm AS {_facts_ttm_sql(reg)}")
    # Marks only: the IEX close is the valuation family's (`build_valuation_grid`).
    # Per-symbol price metrics (returns, moving averages) set against it would
    # mix a quarter-end mark with a daily close.
    client.command(f"CREATE OR REPLACE VIEW prices AS {_prices_sql(symbols)}")


# fundamentals_snapshot(symbol, filed, ...): one row per filed quarter, with the
# balance-sheet instants and trailing-twelve-month flows the Tier-2 valuation
# executors ASOF-join to each price date (filed <= dt = the look-ahead guard).
_SNAP_TTM = {
    "ttm_revenue": "revenue",
    # The EBITDA metric's rule (income_statement.yaml): operating income, else
    # pretax + interest for a filer with a cost of revenue, never for a lender.
    # Coherent files no operating line; its EBITDA filled in and its EV/EBITDA
    # stayed NULL from October 2024.
    "ttm_ebitda": ("coalesce(operating_income, if(isNotNull(cost_of_revenue), "
                   "pretax_income + coalesce(interest_expense, 0) - coalesce(nonoperating_income, 0), "
                   "NULL)) + depreciation_amortization"),
    # Operating income, else pretax + interest less non-operating income
    # (see executors._EBIT).
    "ttm_ebit": _EBIT,
    "ttm_fcf": FCF, "ttm_dividends": "dividends_paid",
}
_SNAP_Q_FIELDS = ["shares_diluted", "shares_basic", "debt_current", "debt_noncurrent", "debt_total", "cash_and_equivalents",
                  "short_term_investments",
                  "stockholders_equity", "total_assets", "total_liabilities",
                  "retained_earnings", "current_assets", "current_liabilities",
                  "eps_diluted", "revenue", "cost_of_revenue", "operating_income", "depreciation_amortization",
                  "pretax_income", "interest_expense", "nonoperating_income", "operating_cash_flow", "capex",
                  "capitalized_software",
                  "dividends_paid", "net_income", "redeemable_noncontrolling_interest",
                  "minority_interest"]


#: Balance-sheet instants. A fiscal Q4's are filed only in the 10-K, as annual
#: rows at the same period end: read from the quarterly series alone, 402
#: snapshots carried no cash, so net debt counted as zero and EV as market cap
#: (Aehr among them, $116M of cash unseen).
_SNAP_INSTANTS = ("debt_current", "debt_noncurrent", "debt_total", "cash_and_equivalents",
                  "short_term_investments", "redeemable_noncontrolling_interest", "minority_interest",
                  "stockholders_equity", "total_assets", "total_liabilities",
                  "retained_earnings", "current_assets", "current_liabilities")


def _annual_instants_sql(symbols=None) -> str:
    """Annual balance-sheet rows, offered to the quarterly snapshot as a
    fallback: a field takes them only where its quarterly row is absent.
    Flows never come from here, so no trailing sum changes."""
    fields = ", ".join(f"'{f}'" for f in _SNAP_INSTANTS)
    only = _and_in(symbols)
    return ("SELECT symbol, period_end, field, value, filed, first_filed, 1 AS fallback "
            f"FROM financials_std WHERE period_type = 'annual' AND field IN ({fields}){only} "
            "AND (symbol, period_end) IN "
            f"(SELECT symbol, period_end FROM financials_std WHERE period_type = 'quarterly'{only})")


#: The share count valuation divides by: diluted, unless the filing's own cover
#: page contradicts it by two orders of magnitude. Bitdeer tags its weighted
#: average in thousands — 234,319 diluted shares against 235,552,084 on the
#: cover of the same 20-F — which made its market cap $2.6M and its P/E 0.04.
#: A real diluted count is never a hundredth of the shares in issue, so there
#: the cover figure, also filed, is the one that can be true.
_SHARES = ("if(cover_shares > 0 AND (shares_diluted IS NULL OR shares_diluted <= 0 "
           "OR shares_diluted * 100 < cover_shares), cover_shares, shares_diluted)")
#: The weighted basic count, which the cover count is checked against
#: (executors._value_shares). Not the diluted one: in a profitable quarter a
#: convertible issuer's diluted count adds the if-converted shares, and Core
#: Scientific's Q3 2026 469.0M diluted against 327.7M basic and 322.2M on the
#: cover read as a cover listing one class of several. Under the same guard as
#: `_SHARES`: a count a hundredth of the cover's is in thousands.
_BASIC = ("if(shares_basic > 0 AND NOT (cover_shares > 0 AND shares_basic * 100 < cover_shares), "
          "shares_basic, NULL)")
#: Claims on the business outside stockholders' equity and outside debt that
#: enterprise value adds (executors._EV): redeemable noncontrolling interest,
#: in temporary equity. Applied Digital's $2.01bn of subsidiary preferred left
#: its EV at $8.48bn against ~$10.5bn. Equity NCI is not here, and an issuer
#: whose cover lists classes gets none (executors._EV): in an Up-C the units'
#: holders hold the paired Class B or C shares the cover count already prices
#: (Intuitive Machines, EVgo, ProKidney).
#: A filer with no stockholders' equity line is not here either: a currency
#: trust (CurrencyShares FXE, FXY) files its own redeemable shares so, and they
#: are its market value, not a claim beside it.
_NCI = ("if(stockholders_equity IS NOT NULL, "
        "coalesce(redeemable_noncontrolling_interest, 0), 0)")
#: When the share count was last filed. A split after it is not in the count;
#: a split before it is, even for a period that ended earlier, because a later
#: filing restates its comparatives onto the new basis. The valuation executors
#: undo the splits between the price date and this date (executors._K).
_SHARES_FILED_COL = ("    maxIfOrNull(last_filed, field IN ('shares_diluted', 'shares_outstanding')) "
                     "AS shares_filed")
#: A cover count below MIN_LISTED_SHARES is a placeholder (a new holding
#: company's 100 nominal shares), never the shares in issue.
_COVER_COL = ("    anyIfOrNull(v, field = 'shares_outstanding' "
              f"AND v >= {MIN_LISTED_SHARES}) AS cover_shares")


def _quarterly_snapshot_sql(symbols=None) -> str:
    """Snapshot rows from each filer's four-quarter window. `symbols` scopes
    every read to those filers: each row depends on its own symbol's facts
    alone (every window and group is by symbol), so a scoped snapshot holds
    exactly the universe's rows for them."""
    q_cols = ",\n".join(f"    anyIfOrNull(v, field = '{f}') AS {f}" for f in _SNAP_Q_FIELDS)
    # A trailing-twelve-month figure requires FOUR quarters. `ROWS BETWEEN 3
    # PRECEDING` does not enforce that — at the start of a company's history the
    # frame simply holds fewer rows — and `sum()` silently skips NULLs, so a
    # quarter missing the field counts as zero rather than as unknown. Between
    # them, one positive quarter could be published as a full year's EPS: 365 of
    # 2,097 symbols carried a positive P/E while their actual trailing net income
    # was negative, Core Scientific among them at 39x against a $2.58B loss.
    #
    # `count()` ignores NULLs too, so requiring it to equal 4 demands four
    # quarters that all actually reported the field.
    #
    # Four rows must also be four CONSECUTIVE quarters. The frame counts rows,
    # not time: where a fourth quarter was never filed, the four most recent rows
    # span fifteen months, and the sum quietly omits one quarter and includes
    # another from the year before. The oldest row may sit at most ~three
    # quarters back; anything wider is NULL rather than a plausible wrong total.
    contiguous = "dateDiff('day', min(period_end) OVER w4, period_end) <= 300"
    ttm = ",\n".join(
        f"    if(count({expr}) OVER w4 = 4 AND {contiguous}, sum({expr}) OVER w4, NULL) AS {name}"
        for name, expr in _SNAP_TTM.items()
    )
    # TTM EPS is trailing net income over the CURRENT diluted share count, not
    # the sum of four reported per-share figures. Those are not on one basis
    # across a split: ServiceNow's quarters read 0.37, 2.40, (none), 0.45 — the
    # 2.40 is struck on 209.5M pre-split shares between neighbours on ~1.04bn.
    # Net income and the share count are both absolute, so their ratio holds
    # through a split by construction.
    ttm += (
        ",\n    if(count(net_income) OVER w4 = 4 AND " + contiguous +
        f" AND {_SHARES} > 0, sum(net_income) OVER w4 / {_SHARES}, NULL) AS ttm_eps"
    )
    return (
        "SELECT symbol, filed, period_end,\n"
        f"    {_SHARES} AS shares_outstanding, {_BASIC} AS weighted_basic, shares_filed,\n"
        "    period_end AS count_end,\n"
                # Same rule as total_debt: one missing side must not erase the
        # figure. `debt_current + debt_noncurrent` is NULL if either is
        # absent, which silently dropped net_debt for thousands of
        # filers that report only long-term debt. Cash missing beside filed
        # debt counts as none: NULL here made EV fall back to the debt-free
        # rule, market cap less cash, and drop the debt altogether.
        "    (coalesce(greatest(coalesce(debt_current + debt_noncurrent, debt_current, debt_noncurrent), debt_total),\n"
        "              coalesce(debt_current + debt_noncurrent, debt_current, debt_noncurrent), debt_total)\n"
        "       - coalesce(cash_and_equivalents, 0) - coalesce(short_term_investments, 0)) AS net_debt,\n"
        # Beside net_debt for the market snapshot, which reads a company that
        # files no debt line as debt-free rather than as having no EV.
        "    cash_and_equivalents, short_term_investments,\n"
        "    stockholders_equity, total_assets, total_liabilities, retained_earnings,\n"
        "    (current_assets - current_liabilities) AS working_capital,\n"
        f"    {_NCI} AS nci_claims, minority_interest,\n"
        f"{ttm}\n"
        "FROM (\n"
        # Visible when every figure it shows was: a period that borrows its
        # balance sheet from the 10-K is not public before the 10-K, however
        # early its revenue came out in a flash.
        "    SELECT symbol, period_end, greatest(min(field_filed), "
        "coalesce(maxIfOrNull(field_filed, fell_back), toDate('1970-01-01'))) AS filed,\n"
        f"{q_cols},\n{_COVER_COL},\n{_SHARES_FILED_COL}\n"
        "    FROM (\n"
        # ORIGINAL filing date for visibility, LATEST value for content.
        #
        # These are different questions and were answered with the same
        # aggregate. `max(filed)` stamps a period with its most recent
        # restatement, which moves the period FORWARD in time and hides it from
        # the ASOF join at every date before that restatement. ServiceNow's Q1
        # 2026 was restated on 2026-07-23, so on 30 June the join could not see
        # it and fell back to the September 2025 period — pairing a post-split
        # price with a pre-split share count and reporting a $20.6bn market cap
        # for a $144.6bn company. That bad size band is why Salesforce was
        # excluded from its peer set, being a decade away by market value.
        #
        # `min(first_filed)` is when the period first became public, which is
        # what point-in-time visibility actually means. `first_filed` is set at
        # normalisation from every version companyfacts holds; `min(filed)`
        # only worked where older versions survived earlier loads. Values stay `argMax(value,
        # filed)` — the restated figures. A split restatement is in units of
        # its own filing date, not the price's: `shares_filed` records that
        # date and the valuation executors put the count back on the price's
        # basis (executors._K). Paired raw, NOW's pre-split quarters read 5x.
        # Quarterly rows win; an annual instant fills only a field the quarter lacks (`_annual_instants_sql`).
        # Cost: three aggregate states per field, and annual rows only for periods
        # that have a quarter (`_annual_instants_sql`); this scans all of financials_std.
        "        SELECT symbol, period_end, field,\n"
        "            argMax(value, (fallback = 0, filed)) AS v,\n"
        "            argMin(first_filed, (fallback, first_filed)) AS field_filed,\n"
        "            min(fallback) AS fell_back, max(filed) AS last_filed\n"
        f"        FROM (SELECT symbol, period_end, field, {share_classes.own_value()} AS value, "
        "filed, first_filed, 0 AS fallback\n"
        f"              FROM financials_std WHERE period_type = 'quarterly'{_and_in(symbols)}\n"
        "              UNION ALL SELECT symbol, period_end, field, value, filed, first_filed, 0 AS fallback\n"
        f"              FROM ({_carried_debt_sql(symbols, period_type='quarterly')})\n"
        f"              UNION ALL {_annual_instants_sql(symbols)})\n"
        "        GROUP BY symbol, period_end, field\n"
        "    )\n"
        "    GROUP BY symbol, period_end\n"
        # Same rule as facts_wide above — presence of a statement, not of sales.
        # `net_income` is deliberately absent from the test here: this query
        # selects only `_SNAP_Q_FIELDS`, and referencing a column it does not
        # project is an UNKNOWN_IDENTIFIER, not a silently ignored condition.
        "    HAVING revenue IS NOT NULL OR operating_income IS NOT NULL "
        "OR pretax_income IS NOT NULL\n"
        ")\n"
        "WINDOW w4 AS (PARTITION BY symbol ORDER BY period_end "
        "ROWS BETWEEN 3 PRECEDING AND CURRENT ROW)"
    )




def _released_count_ok(col: str) -> str:
    """A release's weighted count, under `_SHARES`'s units guard against the
    year's: a count a hundredth of it is in thousands."""
    return f"({col} > 0 AND NOT (a.shares_outstanding > 0 AND {col} * 100 < a.shares_outstanding))"


_DIL_OK, _BAS_OK = _released_count_ok("q.diluted"), _released_count_ok("q.basic")
#: What a 6-K release row takes from the release over the 20-F's year
#: (`_annual_snapshot_sql`): its trailing EPS on its own diluted count, and the
#: counts, wherever the release filed them. A release that files net income
#: but no count puts its trailing net income over the year's diluted count:
#: ASML's 6-Ks since Q2 2025 print their statements as images, and only the
#: summary table (sales, gross profit, net income, basic EPS) is text, so its
#: P/E read 47.6x on FY2025's EUR 9.6bn when the four quarters to September
#: 2026 earned EUR 13.5bn (about 33x).
_RELEASED_COUNTS = (
    f"    multiIf(q.released_ni IS NOT NULL AND {_DIL_OK}, q.released_ni / q.diluted,\n"
    "            q.released_ni IS NOT NULL AND a.shares_outstanding > 0,\n"
    "            q.released_ni / a.shares_outstanding, a.ttm_eps) AS ttm_eps,\n"
    f"    if({_DIL_OK}, q.diluted, a.shares_outstanding) AS shares_outstanding,\n"
    f"    if({_BAS_OK}, q.basic, a.weighted_basic) AS weighted_basic,\n"
    f"    if({_DIL_OK}, q.shares_filed, a.shares_filed) AS shares_filed,\n"
    f"    if({_DIL_OK} OR {_BAS_OK}, q.period_end, a.count_end) AS count_end")


def _annual_snapshot_sql(capable_sql: str, symbols=None) -> str:
    """Snapshot rows from ANNUAL periods, for filers that have no quarterly series.

    Foreign private issuers file a 20-F once a year and no 10-Q. With the
    snapshot built from quarters alone they had no row at all, so no P/E, P/S or
    EV multiple — Shell, Cameco, RELX and Kinross carried full statements and no
    valuation. An annual figure needs no summing: it IS a trailing twelve months,
    at its own period end. Nothing is derived; each TTM column is the filed year.

    Eligibility is "the quarterly path yields no TTM", not "files no quarters".
    Shell and Novartis publish some interim figures, but a 20-F carries no Q4,
    so their quarters never form four consecutive ones: by the narrower rule they
    were routed to the quarterly path and got no valuation from either. The two
    paths stay disjoint, so a quarterly filer's TTM is never replaced by a stale
    year. Visibility still keys on the ORIGINAL filing date.

    A filer whose quarters come from 6-K releases alone is here too, and its
    releases are newer than its year: Nebius's P/S read 74x on a $530M fiscal
    year when its trailing four quarters were $1.36B. So revenue is the latest
    released trailing year that ends no earlier than the 20-F's (as of the 20-F's
    date), and each later release is a row of its own from its date, on the
    20-F's balance sheet. Revenue, and where the releases filed them, the
    trailing net income and the latest quarter's weighted counts: Nebius's P/E
    read 424x on its FY2025 EPS (82.5M / 247.7M) after its 6-Ks had put the
    trailing year at 42.4M over 280.4M shares (~935x). `count_end` says which
    quarter the counts describe, so a cover older than them can give way
    (executors._cover_stands). The other figures stay the filed year's.
    """
    a = _annual_year_sql(capable_sql, symbols)
    q = _released_ttm_revenue_sql(symbols)
    # The release rows' years, for filers with no XBRL quarter at all: on the
    # annual path by construction, and cheap to name, where `capable_sql` runs
    # the whole quarterly window again (80s to 107s for the view).
    a_released = _annual_year_sql(_xbrl_quarters_sql(symbols), symbols)
    better = "q.ttm_revenue > 0 AND q.period_end >= a.period_end"
    return (
        f"SELECT a.* REPLACE (if({better}, q.ttm_revenue, a.ttm_revenue) AS ttm_revenue)\n"
        f"FROM ({a}) AS a ASOF LEFT JOIN ({q}) AS q ON a.symbol = q.symbol AND a.filed >= q.filed\n"
        "UNION ALL\n"
        "SELECT a.* REPLACE (q.filed AS filed, q.ttm_revenue AS ttm_revenue,\n"
        f"{_RELEASED_COUNTS})\n"
        f"FROM ({q}) AS q ASOF INNER JOIN ({a_released}) AS a ON q.symbol = a.symbol AND q.filed >= a.filed\n"
        "WHERE q.period_end > a.period_end AND q.filed > a.filed"
    )


def _xbrl_quarters_sql(symbols=None) -> str:
    """Filers with a quarter of revenue from a filing's own XBRL, not a 6-K release."""
    return ("SELECT DISTINCT symbol FROM financials_std WHERE period_type = 'quarterly' "
            f"AND field = 'revenue' AND NOT startsWith(tag, '6-K:'){_and_in(symbols)}")


def _released_ttm_revenue_sql(symbols=None) -> str:
    """(symbol, period_end, filed, ttm_revenue, released_ni, diluted, basic,
    shares_filed): trailing figures over four consecutive quarters, for filers
    with any quarter from a 6-K release, visible from the first filing of its
    latest quarter's revenue.

    Net income and the quarter's weighted counts ride along where the releases
    filed them (ingest/sixk_statements), each only if it was public by the
    row's date: Nebius's Q4 2025 net income is the year less three quarters,
    known from 20 May 2026, so its Q1 2026 release (13 May) has no trailing
    net income of its own. A missing one is NULL, never a partial sum."""
    contiguous = "dateDiff('day', min(period_end) OVER w4, period_end) <= 300"
    only = _and_in(symbols)

    def latest(field: str) -> str:
        return f"argMaxIfOrNull(value, filed, field = '{field}')"

    def first(field: str) -> str:
        return f"minIfOrNull(first_filed, field = '{field}')"
    return (
        "SELECT symbol, period_end, filed, ttm_revenue,\n"
        "    if(ni_n = 4 AND ni_seen <= filed, ttm_ni, NULL) AS released_ni,\n"
        "    if(dil_seen <= filed, dil, NULL) AS diluted,\n"
        "    if(bas_seen <= filed, bas, NULL) AS basic, shares_filed\n"
        "FROM (\n"
        "    SELECT symbol, period_end, max(qfiled) OVER w4 AS filed,\n"
        f"        if(count(rev) OVER w4 = 4 AND {contiguous}, sum(rev) OVER w4, NULL)"
        " AS ttm_revenue,\n"
        f"        if({contiguous}, count(ni) OVER w4, 0) AS ni_n, sum(ni) OVER w4 AS ttm_ni,\n"
        "        max(ni_filed) OVER w4 AS ni_seen,\n"
        "        dil, dil_filed AS dil_seen, bas, bas_filed AS bas_seen, shares_filed\n"
        "    FROM (SELECT symbol, period_end,\n"
        f"                 {latest('revenue')} AS rev, {first('revenue')} AS qfiled,\n"
        f"                 {latest('net_income')} AS ni, {first('net_income')} AS ni_filed,\n"
        f"                 {latest('shares_diluted')} AS dil,"
        f" {first('shares_diluted')} AS dil_filed,\n"
        f"                 {latest('shares_basic')} AS bas, {first('shares_basic')} AS bas_filed,\n"
        "                 maxIfOrNull(filed, field IN ('shares_diluted', 'shares_basic'))"
        " AS shares_filed\n"
        "          FROM financials_std WHERE period_type = 'quarterly'\n"
        "            AND field IN ('revenue', 'net_income', 'shares_diluted', 'shares_basic')"
        f"{only}\n"
        "            AND symbol IN (SELECT DISTINCT symbol FROM financials_std WHERE period_type = 'quarterly'\n"
        f"                           AND field = 'revenue' AND startsWith(tag, '6-K:'){only})\n"
        "          GROUP BY symbol, period_end HAVING rev IS NOT NULL)\n"
        "    WINDOW w4 AS (PARTITION BY symbol ORDER BY period_end ROWS BETWEEN 3 PRECEDING AND CURRENT ROW)\n"
        ") WHERE ttm_revenue IS NOT NULL"
    )


def _annual_year_sql(capable_sql: str, symbols=None) -> str:
    """One snapshot row per filed year (`_annual_snapshot_sql`)."""
    a_cols = ",\n".join(f"    anyIfOrNull(v, field = '{f}') AS {f}" for f in _SNAP_Q_FIELDS)
    ttm = ",\n".join(f"    ({expr}) AS {name}" for name, expr in _SNAP_TTM.items())
    ttm += f",\n    if({_SHARES} > 0, net_income / {_SHARES}, NULL) AS ttm_eps"
    return (
        "SELECT symbol, filed, period_end,\n"
        f"    {_SHARES} AS shares_outstanding, {_BASIC} AS weighted_basic, shares_filed,\n"
        "    period_end AS count_end,\n"
        "    (coalesce(greatest(coalesce(debt_current + debt_noncurrent, debt_current, debt_noncurrent), debt_total),\n"
        "              coalesce(debt_current + debt_noncurrent, debt_current, debt_noncurrent), debt_total)\n"
        "       - coalesce(cash_and_equivalents, 0) - coalesce(short_term_investments, 0)) AS net_debt,\n"
        # Beside net_debt for the market snapshot, which reads a company that
        # files no debt line as debt-free rather than as having no EV.
        "    cash_and_equivalents, short_term_investments,\n"
        "    stockholders_equity, total_assets, total_liabilities, retained_earnings,\n"
        "    (current_assets - current_liabilities) AS working_capital,\n"
        f"    {_NCI} AS nci_claims, minority_interest,\n"
        f"{ttm}\n"
        "FROM (\n"
        "    SELECT symbol, period_end, min(field_filed) AS filed,\n"
        f"{a_cols},\n{_COVER_COL},\n{_SHARES_FILED_COL}\n"
        "    FROM (\n"
        f"        SELECT symbol, period_end, field, argMax({share_classes.own_value()}, filed) AS v, "
        "min(first_filed) AS field_filed, max(filed) AS last_filed\n"
        f"        FROM financials_std WHERE period_type = 'annual'{_and_in(symbols)}\n"
        f"          AND symbol NOT IN ({capable_sql})\n"
        "        GROUP BY symbol, period_end, field\n"
        "    )\n"
        "    GROUP BY symbol, period_end\n"
        "    HAVING revenue IS NOT NULL OR operating_income IS NOT NULL "
        "OR pretax_income IS NOT NULL\n"
        ")"
    )


def _fundamentals_snapshot_sql(symbols=None) -> str:
    """The filed snapshot (`_filed_snapshot_sql`), and a new listing's balance
    after its offering (`_ipo_balance_sql`). `symbols` scopes both."""
    return f"{_filed_snapshot_sql(symbols)}\nUNION ALL\n{_ipo_balance_sql(symbols)}"


#: The as-adjusted lines of a prospectus (prospectus_financials) the listing's
#: snapshot row takes, as (prospectus field, snapshot column).
_IPO_BALANCE = (("cash_and_equivalents", "cash"), ("short_term_investments", "sti"),
                ("stockholders_equity", "equity"), ("total_assets", "assets"),
                ("total_liabilities", "liabilities"), ("debt_current", "debt_current"),
                ("debt_noncurrent", "debt_noncurrent"))


def _ipo_balance_sql(symbols=None) -> str:
    """A new listing's snapshot row at its IPO, on the balance as adjusted for
    the offering.

    Its prospectus statements stop at the quarter before the IPO, and the
    market value counts the shares it sold: Anthropic's 30 September balance
    holds neither the ~$113bn the offering raised nor the notes that
    converted, and the convertible preferred sits outside equity. Its EV read
    $1,398.7bn against $1,265.1bn and it had no P/B (equity -$149.9bn against
    $141.1bn after). The prospectus's as-adjusted balance is that balance.

    It is a snapshot row, not a financials_std one: as a period it would
    stand as the company's 30 September in every statement and period ratio,
    and dated at the IPO, a balance with no income is no period. The row is
    the latest filed snapshot row before the IPO with the as-adjusted cash,
    investments, equity, assets, liabilities and net debt, dated and filed at
    the IPO; its trailing figures, working capital (no current lines are
    stated as adjusted) and counts stay. The valuation join takes it from the
    IPO until a later filing's row.

    Only for listings whose prospectus is bridged (prospectus_financials
    .bridge_listings, the last FETCH_WINDOW_DAYS), so a backfilled past IPO's
    filed history is not revalued."""
    lines = ", ".join(f"anyIfOrNull(value, field = '{f}') AS {c}" for f, c in _IPO_BALANCE)
    adjusted = (
        f"SELECT symbol, period_end AS ipo_date, {lines} FROM prospectus_financials FINAL\n"
        "WHERE period_type = 'instant' AND period_end = ipo_date "
        "AND startsWith(source, '424B4 as adjusted')\n"
        "  AND symbol IN (SELECT symbol FROM financials_std WHERE startsWith(tag, 'prospectus:')"
        f"{_and_in(symbols)})\n"
        "GROUP BY symbol, period_end ORDER BY ipo_date DESC LIMIT 1 BY symbol"
    )
    gross_debt = ("coalesce(a.debt_current + a.debt_noncurrent, a.debt_current, a.debt_noncurrent, "
                  "s.net_debt + coalesce(s.cash_and_equivalents, 0) "
                  "+ coalesce(s.short_term_investments, 0))")
    cash = "coalesce(a.cash, s.cash_and_equivalents)"
    sti = "coalesce(a.sti, s.short_term_investments)"
    # Named once: the snapshot below reads only these listings, and written
    # out at each of its reads, the symbol list of a scoped run would push the
    # view past ClickHouse's 256 KiB max_query_size.
    return (
        f"SELECT * FROM (\nWITH ipo_listings AS ({adjusted})\n"
        "SELECT s.* REPLACE (a.ipo_date AS period_end, a.ipo_date AS filed,\n"
        f"    {cash} AS cash_and_equivalents, {sti} AS short_term_investments,\n"
        "    coalesce(a.equity, s.stockholders_equity) AS stockholders_equity,\n"
        # The as-adjusted equity stands alone: the partners' part is the old
        # balance's, and may be in the adjusted total already.
        "    if(a.equity IS NULL, s.minority_interest, NULL) AS minority_interest,\n"
        "    coalesce(a.assets, s.total_assets) AS total_assets,\n"
        "    coalesce(a.liabilities, s.total_liabilities) AS total_liabilities,\n"
        f"    {gross_debt} - coalesce({cash}, 0) - coalesce({sti}, 0) AS net_debt)\n"
        f"FROM ({_filed_snapshot_sql('SELECT symbol FROM ipo_listings')}) AS s\n"
        "INNER JOIN ipo_listings AS a ON s.symbol = a.symbol\n"
        # Filed by the IPO: a quarter its first 10-Q files later is its own row.
        "WHERE s.period_end < a.ipo_date AND s.filed <= a.ipo_date\n"
        "ORDER BY s.period_end DESC LIMIT 1 BY s.symbol)"
    )


def _filed_snapshot_sql(symbols=None) -> str:
    """Quarterly filers from their four-quarter window; everyone whose quarters
    never yield a TTM, from their filed years. Disjoint by construction.
    `symbols` scopes it to those filers (`_quarterly_snapshot_sql`)."""
    quarterly = _quarterly_snapshot_sql(symbols)
    # A filer whose quarters come only from 6-K releases (ingest/sixk_results)
    # has quarterly revenue but its balance sheet and share count only in the
    # 20-F: on the quarterly path its market value, P/E and net debt were all
    # NULL. Quarters count here only when some come from a filing's XBRL.
    capable = (f"SELECT DISTINCT symbol FROM ({quarterly}) "
               "WHERE (ttm_revenue IS NOT NULL OR ttm_eps IS NOT NULL) "
               f"AND symbol IN ({_xbrl_quarters_sql(symbols)})")
    has_annual = ("SELECT DISTINCT symbol FROM financials_std WHERE period_type = 'annual' "
                  "AND field IN ('revenue', 'operating_income', 'pretax_income')"
                  f"{_and_in(symbols)}")
    # A filer leaves the quarterly path ONLY if the annual path takes it — its
    # quarters yield no TTM and it has filed years to use instead. Everyone else
    # stays, TTM or not: a recent listing with two quarters still needs its
    # market cap and book multiple, which need no trailing figure. Keeping only
    # TTM-capable filers dropped 643 symbols, SpaceX among them.
    return (f"SELECT * FROM ({quarterly})\n"
            f"WHERE symbol IN ({capable}) OR symbol NOT IN ({has_annual})\n"
            f"UNION ALL\n{_annual_snapshot_sql(capable, symbols)}")


def _price_period_type() -> str:
    """The grid label for price-dependent metrics.

    Calling a mark 'daily' would misdescribe it: there is one per fiscal quarter,
    and a consumer asking for `period=daily` expects a daily series.
    """
    return "quarterly" if METRIC_PRICE_SOURCE == "price_marks" else "daily"


#: The most symbols a run builds the valuation views for (`build_valuation_grid`).
#: Each adds ~280 bytes to the snapshot view, over ~84 KB for the view itself
#: (the new listings' rows, `_ipo_balance_sql`, included); 200 keep it near
#: 140 KB, under ClickHouse's default 256 KiB max_query_size. A larger run reads the universe
#: views, as every run did before 9 November 2026.
SCOPED_GRID_MAX_SYMBOLS = 200


def build_valuation_grid(client, symbols=None) -> None:
    """Full-universe views for the metrics that run once over shared tables,
    or, given `symbols`, views of just those symbols.

    Both views, not just the snapshot. The batch loop above leaves `prices`
    scoped to whichever symbols it saw last, and the valuation family runs after
    it — so every Tier-2 metric was silently computed for the final batch alone.
    A full rebuild covering 8,600 symbols produced market_cap for 124 of them,
    and nothing said so, because a metric with no rows looks the same as a metric
    whose inputs are missing.

    Scoped, a run values only its symbols. Built over the universe and
    filtered afterwards, every valuation insert of a five-symbol refresh
    rebuilt the snapshot from all of financials_std: 45 s and up to 4.4 GiB
    each, eleven times a run, and the cause of the poller's memory failures
    on 9 November 2026. Every input is per-symbol, so the rows are the same.
    A caller that scopes the views puts the universe ones back
    (`audit.accuracy` reads `fundamentals_snapshot`).
    """
    client.command("CREATE OR REPLACE VIEW prices AS "
                   + _prices_sql(symbols, latest_iex=_has_table(client, "market_snapshot")))
    client.command("CREATE OR REPLACE VIEW fundamentals_snapshot AS "
                   + share_classes.with_covers(client, _fundamentals_snapshot_sql(symbols)))
    client.command("CREATE OR REPLACE VIEW cover_shares AS "
                   + share_classes.with_covers(client, _cover_shares_sql(symbols)))


#: Every cover-page share count, visible from the day it was first filed.
#:
#: The snapshot's count is the quarter's weighted diluted average, and only a
#: 10-Q adds a quarterly snapshot — so between a 10-K and the next 10-Q the
#: market value kept dividing by the Q3 average, and a weighted average trails
#: any issuance. Karyopharm went from 8.7 to 18.3 million shares; its market
#: cap read $48m against $102m on its own February cover.
def _cover_shares_sql(symbols=None) -> str:
    # `known`, not `filed`: aliasing to a column the other aggregate reads
    # makes ClickHouse see an aggregate inside an aggregate.
    return (f"SELECT symbol, min(first_filed) AS known, argMax({share_classes.own_value()}, filed) AS shares, "
            "max(filed) AS last_filed, period_end AS cover_end\n"
            f"FROM financials_std WHERE field = 'shares_outstanding' AND value >= {MIN_LISTED_SHARES}"
            f"{_and_in(symbols)}\nGROUP BY symbol, period_end")


_COVER_SHARES_SQL = _cover_shares_sql()


def _metric_select(mid: str, reg: R.Registry, producer: str, as_of: str,
                   *, non_common: bool | str = False) -> str | None:
    """The SELECT that yields one metric's rows in metric_values column order.

    Kept separate from the INSERT so many metrics can share a single insert: one
    INSERT per metric meant ~6,400 tiny inserts for a universe compute, and the
    resulting thousands of parts produced a merge too large to complete."""
    ins = _insert_metric(mid, reg, producer, as_of, non_common=non_common)
    if ins is None:
        return None
    body = ins.split("\n", 1)[1]                     # drop the INSERT INTO ... line
    return body.replace(_INSERT_SETTINGS, "")        # settings belong on the insert


def _combined_insert(selects: list[str], dest: str = "metric_values",
                     symbols: list[str] | None = None) -> str:
    """One INSERT feeding many metric SELECTs via UNION ALL — far fewer parts.

    `dest` exists so the daily price family can be written to `price_analytics`
    instead. That is a licensing boundary, not a convenience: `metric_values` is
    computed from public-domain 13F price marks and is redistributable, while
    anything derived from scraped daily bars is not, and the two must never
    share a table where nobody can tell them apart afterwards.

    `symbols` keeps only those symbols' rows. A scoped run's views already
    hold only them (`build_valuation_grid`); the filter is the guarantee.
    """
    only = ""
    if symbols is not None:
        only = " WHERE symbol IN (" + ", ".join(f"'{s}'" for s in symbols) + ")"
    return (f"INSERT INTO {dest} (symbol, metric, dt, period_type, value)\n"
            + "\nUNION ALL\n".join(f"SELECT * FROM (\n{s}\n){only}" for s in selects)
            + _INSERT_SETTINGS)


def _insert_metric(mid: str, reg: R.Registry, producer: str, as_of: str,
                   *, non_common: bool | str = False) -> str | None:
    """`non_common` leaves tickers that are not common stock out of valuation
    metrics: True for NON_COMMON_SQL, or the SQL naming them
    (`_non_common_sql`, which says what the database can name)."""
    if reg.metrics[mid].source_inputs():
        # ownership aggregations (13F/Form4/13D-G): PIT-bound to as_of. Institutional
        # metrics carry period_end (a series); insider/activist are as-of snapshots.
        if producer != "executor":
            return None
        sql = EXECUTORS[mid]().replace("{as_of}", f"toDate('{as_of}')")
        if "period_end" in sql:
            date, ptype = "period_end", "'quarterly'"
        else:
            date, ptype = f"toDate('{as_of}')", "'snapshot'"
    elif producer == "price":
        sql, date, ptype = PRICE_EXECUTORS[mid](), "dt", f"'{_price_period_type()}'"
    elif producer == "executor":
        sql = EXECUTORS[mid]()
        if "fundamentals_snapshot" in sql:  # Tier-2 valuation: the price grid
            date, ptype = "dt", f"'{_price_period_type()}'"
        else:
            date = "period_end"
            ptype = "'annual'" if "financials_a" in sql else "'quarterly'"
    elif producer == "auto":
        expr = f"round({C.inline(mid, reg)}, 4) AS {mid}"
        sql = f"SELECT symbol, period_end, period_type, {expr} FROM facts_wide AS f"
        declared = reg.metrics[mid].raw.get("period_types") or []
        if reg.metrics[mid].raw.get("strict_periods"):
            # Only the declared filed periods: a balance over a flow means
            # nothing on one quarter's flow (debt_to_ebitda).
            kinds = ", ".join(f"'{p}'" for p in declared if p in ("quarterly", "annual"))
            sql += f" WHERE f.period_type IN ({kinds})"
        if _is_ttm(reg, mid):
            # Declared TTM: each quarter end also carries the trailing year,
            # as its own `ttm` row. Evaluated each quarter alone, CRDO's free
            # cash flow read $82.9M, its latest quarter, against a filed
            # trailing year of $438.6M. A ratio is taken of the sums.
            sql += f"\nUNION ALL\nSELECT symbol, period_end, period_type, {expr} FROM facts_ttm AS f"
        date, ptype = "period_end", "period_type"
    else:
        return None
    sql = _on_whole_company(mid, sql)
    # A metric with a declared plausible range (Metric.valid_range) stores a
    # value outside it, or a non-finite one, as NaN: "not meaningful for this
    # period". Leaving the row out was not enough: every reader takes the
    # latest stored value, so McKesson, whose equity turned negative in 2021,
    # was served its 2021 ROE as current. Readers turn NaN into null.
    rng = reg.metrics[mid].valid_range
    if rng:
        value = f"if(isFinite({mid}) AND {mid} BETWEEN {rng[0]} AND {rng[1]}, {mid}, nan)"
        keep = f"{mid} IS NOT NULL"
    else:
        value, keep = mid, f"{mid} IS NOT NULL AND isFinite({mid})"
    # A warrant, right or unit is priced as itself but shares its issuer's
    # filings, so a valuation multiple pairs the warrant's price with the
    # company's per-share figures: GMBLZ's dividend yield read 2,403% and
    # AIIOW's FCF yield 11,436%. A preferred is the same: SLNHP's market cap
    # was Soluna's common share count at the preferred's price, 20x the
    # common's. Such a security has no P/E; it gets none.
    if non_common and reg.metrics[mid].category == "valuation":
        excluded = non_common if isinstance(non_common, str) else NON_COMMON_SQL
        keep += f" AND symbol NOT IN ({excluded})"
    return (
        "INSERT INTO metric_values (symbol, metric, dt, period_type, value)\n"
        f"SELECT symbol, '{mid}' AS metric, {date} AS dt, {ptype} AS period_type, "
        f"{value} AS value\nFROM (\n{sql}\n)\n"
        f"WHERE {keep}{_INSERT_SETTINGS}"
    )


#: Tickers that are not an issuer's common stock (`security_lines`): its
#: preferreds, notes and ETNs, and warrants, rights and units.
NON_COMMON_SQL = security_lines.NON_COMMON_SQL

#: What NON_COMMON_SQL reads beyond `company_profiles`.
_LINE_TABLES = ("class_shares", "snap_13f_holder_counts", "eod_bars")


def without_class_shares(sql: str) -> str:
    """`sql` for a database the cover parser has not yet built `class_shares`
    in (a fresh environment): enterprise value adds every redeemable NCI
    claim, as it did before the Up-C test (executors._NCI_EV) read that table
    unconditionally and every EV and EV multiple failed."""
    return sql.replace(_NCI_EV, "coalesce(f.nci_claims, 0)").replace(UP_C_SQL, "SELECT ''")


#: Ratios of the whole company's income: an Up-C's are read on
#: `whole_net_income` and `whole_equity` (build_views). Its revenue, assets and
#: market value are the whole company's and its net income Class A's part
#: alone: Quantinuum's trailing loss mixed whole-company quarters from before
#: its IPO with Class A's after it, $135M of about $904M.
_WHOLE_COMPANY = frozenset({"net_margin", "roe", "roa"})


def _on_whole_company(mid: str, sql: str) -> str:
    if mid not in _WHOLE_COMPANY:
        return sql
    sql = re.sub(r"\bnet_income\b", "whole_net_income", sql)
    return re.sub(r"\bstockholders_equity\b", "whole_equity", sql)


def _non_common_sql(client) -> str | None:
    """The non-common tickers this database can name: every one, or before
    the cover and 13F snapshots exist, only warrants, rights and units."""
    if not _has_table(client, "company_profiles"):
        return None
    if all(_has_table(client, t) for t in _LINE_TABLES):
        return NON_COMMON_SQL
    return security_lines.DERIVATIVE_LINES_SQL


#: Memory bounds for every compute INSERT ... SELECT: past them a query
#: spills to disk instead of failing. Sized for a ~5 GiB ClickHouse budget
#: (deploy/clickhouse: 6 GiB server, 4 GiB a query, on an 11.7 GiB Docker VM),
#: where on 9 November 2026 these inserts failed 831 times with
#: MEMORY_LIMIT_EXCEEDED, building a hash table of the whole snapshot
#: ("FillingRightJoinSide ... 770 MiB").
#:
#: join_algorithm: the first that can run each join. grace_hash for INNER,
#:   LEFT and ANTI joins: one in-memory bucket of the right side at a time,
#:   doubling the buckets past max_bytes_in_join. full_sorting_merge for ASOF
#:   joins (grace_hash cannot), which sorts both sides and so spills past the
#:   sort threshold. hash last, for any join neither runs; none here does.
#: max_bytes_in_join 256 MiB: a valuation insert holds four joins at once.
#: external group-by / sort at 1 GiB: with the joins, ~3 GiB at worst, under
#:   the 4 GiB query cap and leaving the API room inside the server's 6 GiB.
#: max_threads 4 of 10 cores: each thread aggregates into its own state, so
#:   threads cost memory, and the API shares the CPU.
#: Window functions cannot spill; they are partitioned by symbol, and what
#: bounds them is a scoped run's symbols (`build_valuation_grid`).
_MEMORY_SETTINGS = ("join_algorithm = 'grace_hash,full_sorting_merge,hash', "
                    "max_bytes_in_join = 268435456, "
                    "max_bytes_before_external_group_by = 1073741824, "
                    "max_bytes_before_external_sort = 1073741824, "
                    "max_threads = 4")

# a metric's history spans >100 monthly partitions of metric_values in one block
_INSERT_SETTINGS = f"\nSETTINGS max_partitions_per_insert_block = 100000, {_MEMORY_SETTINGS}"


def _insert_score(sid: str, reg: R.Registry, *, dest: str = "metric_values",
                  source: str = "metric_values", wide: str = "scores_wide") -> str:
    return (
        f"INSERT INTO {dest} (symbol, metric, dt, period_type, value)\n"
        f"SELECT symbol, '{sid}' AS metric, dt, 'quarterly' AS period_type, {sid} AS value\n"
        f"FROM (\n{SC.render_score(sid, reg, source=source, wide=wide)}\n)\n"
        f"WHERE {sid} IS NOT NULL AND isFinite({sid}){_INSERT_SETTINGS}"
    )


def _scores_wide_sql(pctile_scores: list[str], table: str = "metric_values") -> str:
    # OrNull so a company missing a sub-score doesn't get a phantom 0 averaged in
    cols = ",\n".join(f"    anyIfOrNull(value, metric = '{s}') AS {s}" for s in pctile_scores)
    ids = ", ".join(f"'{s}'" for s in pctile_scores)
    return (f"SELECT symbol, dt,\n{cols}\nFROM {table} "
            f"WHERE metric IN ({ids})\nGROUP BY symbol, dt")


def _distinct_symbols(client) -> list[str]:
    try:
        rows = client.query(
            "SELECT DISTINCT symbol FROM financials_std WHERE symbol != ''").result_rows
        return sorted(r[0] for r in rows)
    except Exception:  # noqa: BLE001
        return []


def _priced_symbols(client) -> list[str]:
    """Every symbol with a bar in the last month: the price family needs
    prices, not statements.

    It used to take the statement universe, so no ETF or fund was ever
    computed — SGOV, SMH, VT and the rest had no moving averages, volatility
    or 52-week range, though their bars were all there.
    """
    try:
        rows = client.query(
            "SELECT DISTINCT symbol FROM eod_bars WHERE dt >= today() - 30 AND symbol != ''").result_rows
        return sorted(r[0] for r in rows)
    except Exception:  # noqa: BLE001
        return []


def _chunks(seq: list, n: int):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def ownership_metric_ids(reg: R.Registry | None = None, datasets=None) -> list[str]:
    """Metrics derived from the ownership gold tables (13F / Form 4 / 13D-G),
    or, given `datasets`, those that read any of them: a Form 4 moves the
    insider family (`insider_transactions`) and nothing else."""
    reg = reg or R.load()
    wanted = set(datasets) if datasets is not None else None
    return sorted(m for m, meta in reg.metrics.items() if meta.source_inputs()
                  and (wanted is None or wanted & set(meta.source_inputs())))



#: Where a staged run builds the table it swaps in.
BUILD_TABLE = "metric_values__build"
#: A refresh of at least this many symbols is staged; fewer are refreshed in
#: place. The earnings poller refreshes a handful every few minutes, and
#: copying ten million rows for each would cost more than the seconds those
#: symbols are briefly absent.
STAGE_MIN_SYMBOLS = 100
#: A build covering fewer symbols than this share of the live table's is not
#: swapped in: a run that failed most of its metrics must not replace a good
#: table with a thin one.
STAGE_MIN_COVERAGE = 0.9


def _symbol_count(client, table: str) -> int:
    rows = client.query(f"SELECT uniqExact(symbol) FROM {table}").result_rows
    return int(rows[0][0]) if rows and rows[0] and str(rows[0][0]).isdigit() else 0


def _swap_in(client, build: str) -> None:
    """Replace metric_values with the finished build, atomically, and drop the
    table it replaced. Refuses a build much thinner than what it replaces."""
    new, old = _symbol_count(client, build), _symbol_count(client, "metric_values")
    if old and new < old * STAGE_MIN_COVERAGE:
        raise RuntimeError(f"metrics build covers {new:,} symbols against {old:,} served; "
                           f"not swapped in ({build} kept for inspection)")
    client.command(f"EXCHANGE TABLES metric_values AND {build}")
    client.command(f"DROP TABLE {build}")


#: How many symbol batches may be inserted before the destination is merged.
#:
#: Each batch writes one part per metric group, so a full universe run at
#: batch_size=400 leaves thousands of parts behind — 5,294 on the run that
#: prompted this. Percentile scores then read the whole of `metric_values`, and
#: every unmerged part is another stream the aggregator holds open, so the run
#: fails from the middle onward while looking like a batch-size problem. It is
#: not: shrinking batches makes it WORSE, because more batches mean more parts
#: (batch 80 produced 4,038 failures against 363 at batch 400).
_MERGE_EVERY_N_BATCHES = 6


def _merge_destination(client, table: str = "metric_values") -> None:
    """Collapse accumulated parts. Best-effort: a failed merge is not fatal."""
    try:
        client.command(f"OPTIMIZE TABLE {table} FINAL")
    except Exception as exc:  # noqa: BLE001 - the run can continue unmerged
        print(f"[compute] merge of {table} skipped: {str(exc).splitlines()[0][:100]}",
              flush=True)


def _release_memory(client) -> None:
    """Drop the server's caches so the next phase starts with headroom.

    The full-universe metrics need a few hundred MB each and get it easily on an
    idle server — market_cap builds its 22k rows in 2.2 seconds. What defeats
    them is running after the per-symbol phase, by which point resident memory
    has climbed near `max_server_memory_usage` and there is nothing left to
    allocate. They then fail as "Memory limit (total) exceeded", which sounds
    like the query is too big and is really the server being too full.

    Caches are pure derived state, so dropping them costs a little re-reading and
    nothing else.
    """
    for stmt in ("SYSTEM DROP MARK CACHE", "SYSTEM DROP UNCOMPRESSED CACHE"):
        try:
            client.command(stmt)
        except Exception:  # noqa: BLE001 - advisory only
            pass


#: One materialisation at a time, across every process that runs one.
_LOCK_KEY = "findata:compute"
#: The lock is a lease: held for this long and renewed while the run lives.
#: A fixed four-hour lock outlived its holder: on 2 Oct a run in a scheduler
#: container that was then replaced held it for hours, and the real-time
#: poller, which takes it for a few symbols, waited behind a process that no
#: longer existed. A dead holder's lease now lapses within minutes.
_LOCK_TTL_S = 300
#: How often a live holder renews its lease.
_LOCK_RENEW_S = 60
#: How long a run waits for the lock before giving up: longer than any run.
_LOCK_WAIT_S = 4 * 3600


@contextlib.contextmanager
def _exclusive(what: str, wait_s: float | None = None):
    """Hold the cross-process compute lock for the length of a run.

    A run points `facts_wide`, `prices` and `financials_q` at the symbols of
    the batch it is on. Those are shared, global views, so two runs at once
    redefine them under each other: a batch computes from another run's
    companies, or finds a view mid-replacement. The scheduler runs its own jobs
    one at a time, but a manual `compute-metrics` beside it was not serialised
    with anything — on 2026-09-25 the five-minute real-time job re-pointed the
    views in the middle of a full rebuild and `revenue_stability` failed for
    the whole universe. Redis is shared by the scheduler container and host
    runs; without it (tests, a bare checkout) there is nothing to serialise
    against and the lock is skipped.
    """
    lock = None
    url = os.environ.get("REDIS_URL")
    if url:
        try:
            import redis

            client = redis.from_url(url, socket_timeout=10, socket_connect_timeout=2)
            client.ping()
            # Not thread-local: the lease is renewed from a second thread, which
            # must see the token the run's thread acquired it with.
            lock = client.lock(_LOCK_KEY, timeout=_LOCK_TTL_S, blocking_timeout=_LOCK_WAIT_S if wait_s is None else wait_s,
                               thread_local=False)
        except Exception:  # noqa: BLE001 - no Redis: nothing shared to guard
            lock = None
    if lock is None:
        yield
        return
    t0 = time.monotonic()
    if not lock.acquire(blocking=False):
        print(f"[compute] {what}: waiting for another run to finish", flush=True)
        if not lock.acquire():
            raise RuntimeError(f"{what}: compute lock still held after {_LOCK_WAIT_S}s")
        print(f"[compute] {what}: lock acquired after {time.monotonic() - t0:.0f}s", flush=True)
    import threading

    done = threading.Event()

    def renew() -> None:
        while not done.wait(_LOCK_RENEW_S):
            try:
                lock.reacquire()  # back to a full lease
            except Exception:  # noqa: BLE001 - lost lease: the run finishes, unguarded
                return

    threading.Thread(target=renew, name="compute-lock-lease", daemon=True).start()
    try:
        yield
    finally:
        done.set()
        try:
            lock.release()
        except Exception:  # noqa: BLE001 - expired locks release themselves
            pass


def merge_facts(client) -> None:
    """Merge financials_std, so each fact has one version when it is read.

    The metrics pivot reads the table without FINAL (the box runs near its
    memory ceiling), so a fact re-normalized under its old key had two
    versions until a merge, and the pivot took either: after the 5 November
    2026 rebuild 12.5M keys were doubled, and Lumentum's DSO read 19.8 days
    off a superseded $100M of receivables against 45.5 off the $625.7M filed.
    The table is ~250 MB; merging it is cheap, and a merged one is skipped.
    """
    try:
        client.command("OPTIMIZE TABLE financials_std FINAL "
                       "SETTINGS optimize_skip_merged_partitions = 1")
    except Exception as exc:  # noqa: BLE001 - the metrics still run
        print(f"[compute] merge of financials_std skipped: {str(exc)[:160]}", flush=True)


def materialize(client, reg: R.Registry | None = None, as_of: str | None = None,
                *, symbols=None, metrics=None, batch_size: int = 400,
                metrics_per_insert: int = 25, produced: set | None = None,
                wait_s: float | None = None) -> int:
    """(Re)compute metrics + scores into metric_values. See `_materialize`.
    `produced`, when given, receives the ids that were written; `wait_s` is how
    long to wait for another run to end (someone is waiting for this one)."""
    with _exclusive("metrics", wait_s):
        return _materialize(client, reg, as_of, symbols=symbols, metrics=metrics,
                            batch_size=batch_size, metrics_per_insert=metrics_per_insert,
                            produced_out=produced)


def _materialize(client, reg: R.Registry | None = None, as_of: str | None = None,
                 *, symbols=None, metrics=None, batch_size: int = 400,
                 metrics_per_insert: int = 25, produced_out: set | None = None) -> int:
    """(Re)compute metrics + scores into metric_values.

    Scope, narrowest first:
      metrics=[...]  refresh only those metric ids (their rows are deleted and
                     rebuilt) — used by the real-time poller for ownership, so a
                     5-minute job never touches the rest of the table.
      symbols=[...]  refresh only those symbols.
      neither        FULL rebuild: TRUNCATE + everything.

    NOTE the full path truncates, so the serving table is briefly empty while it
    rebuilds — only run it as a deliberate batch job, never on a frequent trigger.
    Per-symbol metrics run in symbol batches so memory stays bounded. Returns the
    count of distinct metrics/scores materialized."""
    from datetime import UTC, datetime

    reg = reg or R.load()
    as_of = as_of or datetime.now(UTC).date().isoformat()
    plan = classify(reg)
    order = R.topo_order(reg)
    score_ids = set(SC.score_ids(reg))
    pctile = [s for s in score_ids if reg.metrics[s].raw.get("kind") != "avg"]
    avg = [s for s in score_ids if reg.metrics[s].raw.get("kind") == "avg"]

    # The daily price family needs daily bars; over quarterly marks its windows
    # count quarters (Marvell's 30-day volatility read 237%, its RSI 100). It is
    # built from eod_bars into price_analytics instead.
    daily = set(daily_price_metrics(reg)) if METRIC_PRICE_SOURCE == "price_marks" else set()
    order = [m for m in order if m not in daily]

    metric_filter = set(metrics) if metrics else None
    if metric_filter:
        order = [m for m in order if m in metric_filter]
        pctile = [s for s in pctile if s in metric_filter]
        avg = [s for s in avg if s in metric_filter]

    # Before a full rebuild only: the pollers' scoped runs come every few minutes.
    if symbols is None and metric_filter is None:
        merge_facts(client)
    targets = sorted(symbols) if symbols is not None else _distinct_symbols(client)
    # A full rebuild, or a refresh of many symbols, is computed into a build
    # table and swapped in when it is complete. Done in place it truncated
    # the served table, or deleted every symbol it would refresh, and filled
    # it back metric by metric: on 13 October 2026 a catch-up refresh of the
    # whole universe left market_cap on 14 symbols for over ten minutes, and
    # peers, screens and fair values read the gap (Fluence had two peers).
    # The untouched symbols are copied in first, so scores still rank the
    # whole universe. A failed run leaves the served table as it was.
    staged = metric_filter is None and (symbols is None or len(targets) >= STAGE_MIN_SYMBOLS)
    refreshed_since = None  # a metric-scoped run's start, read below
    dest = BUILD_TABLE if staged else "metric_values"

    def _to_dest(sql: str) -> str:
        return sql.replace("INSERT INTO metric_values ", f"INSERT INTO {dest} ", 1)

    if staged:
        client.command(f"DROP TABLE IF EXISTS {BUILD_TABLE}")
        client.command(f"CREATE TABLE {BUILD_TABLE} AS metric_values")
        if symbols is not None:
            ids = ", ".join(f"'{s}'" for s in targets)
            client.command(f"INSERT INTO {BUILD_TABLE} SELECT * FROM metric_values "
                           f"WHERE symbol NOT IN ({ids}){_INSERT_SETTINGS}")
    elif metric_filter:
        # Refreshed in place, newest first: the new rows supersede the old on
        # the table's (metric, symbol, dt) key, and only once they are in are
        # the older versions deleted (below). Deleting first left the 16
        # ownership metrics absent for the run's ~25 s, every five minutes the
        # real-time poller runs it, and a page read then cached the gap: on
        # 14 October 2026 Fluence's Institutions card said "No settled 13F
        # quarter on file". Rows a metric no longer produces still go.
        rows = client.query("SELECT toString(now())").result_rows
        refreshed_since = rows[0][0] if rows else None
        if refreshed_since is None:  # no clock to compare against: as before
            ids = ", ".join(f"'{m}'" for m in sorted(metric_filter))
            client.command(f"ALTER TABLE metric_values DELETE WHERE metric IN ({ids}) "
                           "SETTINGS mutations_sync = 1")
    elif targets:
        ids = ", ".join(f"'{s}'" for s in targets)
        client.command(f"ALTER TABLE metric_values DELETE WHERE symbol IN ({ids}) "
                       "SETTINGS mutations_sync = 1")

    # And the rows of it written before then go: a metric-scoped refresh never
    # touches them, and a symbol-scoped build copies them forward. Checked
    # first, so the five-minute ownership refresh does not mutate for nothing.
    if daily:
        ids = ", ".join(f"'{m}'" for m in sorted(daily))
        if client.query(f"SELECT 1 FROM {dest} WHERE metric IN ({ids}) LIMIT 1").result_rows:
            client.command(f"ALTER TABLE {dest} DELETE WHERE metric IN ({ids}) "
                           "SETTINGS mutations_sync = 1")

    produced: set[str] = set()
    failures: list[tuple[str, str]] = []
    # Profiles are loaded by their own job; before the first run there are none.
    non_common = _non_common_sql(client) or False
    cover_classes = _has_table(client, "class_shares")

    def _run(mid: str, sql: str) -> None:
        try:
            client.command(sql)
            produced.add(mid)
        except Exception as exc:  # noqa: BLE001 - isolate one metric's failure
            failures.append((mid, str(exc).splitlines()[0][:120]))

    def _run_group(mids: list[str], only: list[str] | None = None) -> None:
        """Insert a group of metrics in ONE statement (just `only`'s rows, when
        given). On failure, retry them individually so a single bad metric
        doesn't cost the whole group."""
        pairs = [(m, _metric_select(m, reg, plan[m]["producer"], as_of, non_common=non_common))
                 for m in mids]
        pairs = [(m, s if cover_classes else without_class_shares(s))
                 for m, s in pairs if s is not None]
        if not pairs:
            return
        try:
            client.command(_combined_insert([s for _, s in pairs], dest, only))
            produced.update(m for m, _ in pairs)
        except Exception:  # noqa: BLE001 - fall back to per-metric isolation
            for m, s in pairs:
                _run(m, _combined_insert([s], dest, only))

    # Metrics that read a shared table directly (not the symbol-scoped views) run
    # once, over the whole universe: ownership gold tables, and Tier-2 valuation
    # (eod_bars ASOF fundamentals_snapshot). Everything else is batched by symbol.
    def _runs_once(mid: str) -> bool:
        m = reg.metrics[mid]
        return bool(m.source_inputs()) or m.raw.get("category") == "valuation"

    batched = [m for m in order if m not in score_ids and not _runs_once(m)]
    once = [m for m in order if m not in score_ids and _runs_once(m)]

    # per-symbol metrics, one symbol batch at a time (bounded memory), and within a
    # batch grouped into few large inserts (bounded PART COUNT — thousands of tiny
    # inserts created merges too big to complete).
    # A run scoped to the valuation or ownership family has no per-symbol
    # metric: re-pointing the views batch by batch would compute nothing.
    for i, batch in enumerate(_chunks(targets if batched else [], batch_size), start=1):
        build_views(client, reg, symbols=batch)
        for group in _chunks(batched, metrics_per_insert):
            _run_group(group)
        # Merge as we go, so part count stays bounded across the whole run
        # rather than peaking at the end where the scores read the full table.
        if i % _MERGE_EVERY_N_BATCHES == 0:
            _merge_destination(client, dest)

    # Settle before the full-universe phase: merge what the per-symbol batches
    # wrote, then drop caches. See `_release_memory` — these metrics are small
    # but they run at the point in the job where memory is tightest. Only a
    # staged run is that big: merging the whole served table and emptying the
    # server's caches for the five-minute ownership refresh, or a handful of
    # symbols, cost far more than the run itself.
    if staged:
        _merge_destination(client, dest)
        _release_memory(client)

    # once-metrics read shared tables directly -> full-universe views, run once
    #
    # Run them ONE PER INSERT, unlike the batched family above. Combining exists
    # to bound part count, and that reasoning does not reach here: the batched
    # metrics produce ~6,400 tiny inserts across every symbol batch, while these
    # produce one insert each for eleven metrics. Combining saves eleven parts
    # and costs eleven simultaneous passes over `fundamentals_snapshot`, whose
    # TTM columns are window functions recomputed per branch of the UNION ALL.
    #
    # That is what exhausted the 3 GiB per-query limit, and it failed as
    # "Memory limit (total) exceeded" — which reads like too much data and is
    # not. Every one of the eleven runs on its own in under two seconds; the
    # relations behind them hold 41k and 213k rows. Neither raising the limit
    # nor shrinking --batch-size would have helped, the latter because the
    # valuation family is explicitly excluded from symbol batching above.
    #
    # A symbol-scoped run values only its symbols, from views scoped to them
    # (`build_valuation_grid`); the filter on the insert stays as a guard. Not
    # the ownership family: its insider and activist windows move with the
    # day, and nothing else refreshes the symbols the day's filings did not
    # touch. It reads its own tables, not these views.
    #
    # Over SCOPED_GRID_MAX_SYMBOLS the views stay the universe's and the insert
    # alone is filtered: the scope is inlined into every financials_std read, and
    # the night's 2,860 re-normalised symbols made a 1.2 MB snapshot view that
    # ClickHouse refused at its 256 KiB max_query_size (10 November 2026).
    scoped_grid = symbols is not None and len(targets) <= SCOPED_GRID_MAX_SYMBOLS
    build_valuation_grid(client, targets if scoped_grid else None)
    ownership = set(ownership_metric_ids(reg))
    try:
        for group in _chunks(once, 1):
            scoped = symbols is not None and not (set(group) & ownership)
            if scoped and not targets:
                continue  # an empty scope: unscoped views would value everyone
            _run_group(group, targets if scoped else None)
    finally:
        if scoped_grid:
            build_valuation_grid(client)

    # Scores scan the entire table, so merge before they start: this is the
    # point where fragmentation actually bites. In place, a metric-scoped run
    # holds its metrics' old rows beside the new until the delete below, and a
    # score must not rank both; a symbol-scoped one deleted its symbols first.
    if staged or (metric_filter and (pctile or avg)):
        _merge_destination(client, dest)

    # cross-sectional scores over the full metric_values
    for sid in pctile:
        _run(sid, _insert_score(sid, reg, dest=dest, source=dest))
    # The view names every percentile score, so it is defined by the registry and
    # not by which metrics this run happened to touch. Rebuilding it from a
    # `metrics=`-scoped run would narrow it to that subset — and scoping to
    # metrics with no scores at all (the ownership refresh the real-time poller
    # does) leaves the list empty, which is both invalid SQL, `IN ()`, and an
    # attempt to replace a working view with an empty one.
    if metric_filter is None and not staged:
        client.command(
            f"CREATE OR REPLACE VIEW scores_wide AS {_scores_wide_sql(pctile)}")
    # A staged run's average scores read its own percentile scores, not the
    # served table's.
    wide = f"(\n{_scores_wide_sql(pctile, dest)}\n)" if staged else "scores_wide"
    for sid in avg:
        _run(sid, _insert_score(sid, reg, dest=dest, wide=wide))

    # Only what was rewritten: a metric whose insert failed superseded nothing,
    # and deleting its rows left no market cap anywhere until the next rebuild.
    superseded = sorted(metric_filter & produced) if metric_filter else []
    if superseded and not staged and refreshed_since is not None:
        ids = ", ".join(f"'{m}'" for m in superseded)
        client.command(f"ALTER TABLE metric_values DELETE WHERE metric IN ({ids}) "
                       f"AND ingested_at < toDateTime('{refreshed_since}') "
                       "SETTINGS mutations_sync = 1")

    if staged:
        _merge_destination(client, dest)
        _swap_in(client, dest)
        client.command(
            f"CREATE OR REPLACE VIEW scores_wide AS {_scores_wide_sql(pctile)}")

    if failures:
        print(f"[compute] {len(failures)} metric(s) failed: "
              + "; ".join(f"{m}: {e}" for m, e in failures))
    if produced_out is not None:
        produced_out.update(produced)
    return len(produced)


def valuation_metrics(reg: R.Registry | None = None) -> list[str]:
    """The valuation family: what moves when only the price does, refreshed in
    place after each day's market snapshot (`runtime._compute_market_snapshot`)."""
    reg = reg or R.load()
    return sorted(mid for mid, m in reg.metrics.items()
                  if (m.raw or {}).get("category") == "valuation")


#: The daily price family: metrics that need a dense price series and so cannot
#: be computed from the 24 quarterly marks in `price_marks`.
def daily_price_metrics(reg: R.Registry | None = None) -> list[str]:
    """Price-dependent metrics that are NOT valuation multiples.

    Valuation ratios (P/E, EV/EBITDA, market cap) work fine on quarterly marks
    and stay in `metric_values`, where they remain redistributable. RSI, realised
    volatility, moving averages and 52-week ranges need daily bars, so they go to
    `price_analytics` and inherit that source's licence.
    """
    reg = reg or R.load()
    return sorted(
        mid for mid, m in reg.metrics.items()
        if (m.raw or {}).get("needs_price") and (m.raw or {}).get("category") != "valuation"
    )


#: How much daily history the price family keeps.
#:
#: Shorter than METRIC_HISTORY_YEARS (10) on purpose. This is a DAILY grid across
#: 21 metrics, so every extra year costs ~11M rows: ten years came to 81M rows and
#: 550MB, which alone would have doubled the serving layer's footprint — and it
#: grows with symbol coverage, so the same window over all 7,035 symbols would be
#: ~1.6GB. Three years covers what the panel asks of it (yesterday, last week,
#: last month, last year, and a yearly high/low with a year of margin) and caps
#: the growth.
PRICE_ANALYTICS_YEARS = int(os.environ.get("PRICE_ANALYTICS_YEARS", "3"))


def materialize_price_analytics(client, reg: R.Registry | None = None,
                                symbols=None, batch_size: int = 120,
                                metrics_per_insert: int = 3,
                                years: int | None = None) -> dict:
    """The daily price family into `price_analytics`. See `_materialize_price_analytics`."""
    with _exclusive("price-analytics"):
        return _materialize_price_analytics(client, reg, symbols=symbols, batch_size=batch_size,
                                            metrics_per_insert=metrics_per_insert, years=years)


def _materialize_price_analytics(client, reg: R.Registry | None = None,
                                 symbols=None, batch_size: int = 120,
                                 metrics_per_insert: int = 3,
                                 years: int | None = None) -> dict:
    """Compute the daily price family from `eod_bars` into `price_analytics`.

    Deliberately separate from `materialize`: it pins the price source to
    `eod_bars` and daily frequency regardless of `METRIC_PRICE_SOURCE`, and
    writes to a table registered non-redistributable. Nothing here touches
    `metric_values`.

    Batches are small on purpose. Each one aggregates three years of DAILY bars
    across every symbol in it, so memory scales with batch x history x metrics
    rather than with row count: 400 symbols was fine at 2,458-symbol coverage and
    blew ClickHouse's 4.5GB limit once the healed history took it past 7,000.
    A failed batch also costs the whole run here, since the delete has already
    happened — so this errs well under the ceiling.

    Returns {"produced": [...], "failed": [(metric, error)]} rather than a count,
    because a partially-built family is normal — a symbol with three months of
    history has an RSI but no 52-week range — and the caller should be able to
    say which.
    """
    reg = reg or R.load()
    metrics = daily_price_metrics(reg)
    targets = sorted(symbols) if symbols is not None else _priced_symbols(client)
    if not metrics or not targets:
        return {"produced": [], "failed": []}

    ids = ", ".join(f"'{m}'" for m in metrics)
    client.command(
        f"ALTER TABLE price_analytics DELETE WHERE metric IN ({ids}) "
        "SETTINGS mutations_sync = 1"
    )

    from datetime import UTC, datetime

    plan_map = classify(reg)
    as_of = datetime.now(UTC).date().isoformat()
    produced: list[str] = []
    failed: list[tuple[str, str]] = []

    for batch in _chunks(targets, batch_size):
        # Daily bars, pinned: this family is meaningless on quarterly marks.
        client.command(
            "CREATE OR REPLACE VIEW prices AS "
            + _prices_sql(batch, years=years or PRICE_ANALYTICS_YEARS,
                          frequency="daily", source="eod_bars")
        )
        client.command("CREATE OR REPLACE VIEW facts_wide AS "
                       + share_classes.with_covers(client, _facts_wide_sql(reg, batch)))
        for group in _chunks(metrics, metrics_per_insert):
            pairs = [(m, _metric_select(m, reg, plan_map[m]["producer"], as_of)) for m in group]
            pairs = [(m, sel) for m, sel in pairs if sel is not None]
            if not pairs:
                continue
            try:
                client.command(_combined_insert([sel for _, sel in pairs], dest="price_analytics"))
                produced.extend(m for m, _ in pairs)
            except Exception as exc:  # noqa: BLE001 - isolate one group's failure
                failed.append((", ".join(m for m, _ in pairs), str(exc).splitlines()[0][:120]))

    return {"produced": sorted(set(produced)), "failed": failed}
