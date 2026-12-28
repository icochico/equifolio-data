"""Normalize EDGAR `companyfacts` JSON into standardized `financials_std` rows.

This is the heart of the fundamentals product: raw us-gaap facts -> a stable set
of standardized fields, using the generated gaap_map (tag fallbacks + component
sums + sign). Point-in-time: each raw datum carries its `filed` date; we keep the
latest-filed value per (field, period_end, period_type) so restatements supersede.

Pure Python (no polars) so it unit-tests against a fixture; the scraper wraps it.

CLI:  python -m src.transform.normalize 0000320193   # live AAPL sample
"""
from __future__ import annotations

import json
import math
import os
import sys
from collections import defaultdict
from datetime import date, timedelta

import yaml

from src.transform.fx import is_hyperinflationary

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
GAAP_MAP = os.path.join(ROOT, "src", "transform", "gaap_map.yaml")

# standardized unit -> companyfacts `units` key
_UNIT_KEY = {"currency": "USD", "per_share": "USD/shares", "shares": "shares"}


def load_map(path: str = GAAP_MAP) -> list[dict]:
    return yaml.safe_load(open(path))


def _period_type(fp: str | None, p: dict | None = None) -> str | None:
    """Quarterly or annual, decided by the fact's own DURATION where it has one.

    `fp` alone gets the fourth quarter wrong, and gets it wrong for almost every
    filer. A 10-K does report Q4 — 14,329 such periods sit in companyfacts, plus
    364 more filed on 8-Ks — but they are stamped `fp=FY` because they appear in
    the annual filing. Reading `fp` first called them annual, and the duration
    check then dropped them for being three months long. Real filed data went in
    the bin, and every trailing-twelve sum built from what survived skipped a
    quarter and reached back into the prior year to make up the count.

    The duration is the honest discriminator: three months is a quarter whatever
    form carried it, twelve months is a year. `fp` still decides for instants
    (balance-sheet facts have no duration to measure).
    """
    if p is not None and p.get("start") and p.get("end"):
        try:
            days = (date.fromisoformat(p["end"]) - date.fromisoformat(p["start"])).days
        except (ValueError, TypeError):
            days = None
        if days is not None:
            if days <= 120:
                return "quarterly"
            if 300 <= days <= 400:
                return "annual"
            return None            # 6- and 9-month year-to-date frames
    if fp == "FY":
        return "annual"
    if fp in {"Q1", "Q2", "Q3", "Q4"}:
        return "quarterly"
    return None  # ignore cumulative/other frames


def _is_proxy(p: dict) -> bool:
    """A point from a proxy or information statement (DEF 14A, DEFA14A,
    PRE 14A, DEF 14C ...), not from the financial statements.

    Since 2022 a proxy carries XBRL for its pay-versus-performance table, which
    restates net income — rounded. Filed after the 10-K, it was the latest
    figure and replaced the audited one: Doximity's fiscal 2026 net income read
    $196.1M from its July proxy against $196,051K in its 10-K, and the derived
    fourth quarter moved with it. A proxy reports nothing the statements do not.
    """
    form = (p.get("form") or "").upper()
    return form.endswith("14A") or form.endswith("14C")


def _points(source: dict, tag: str, unit_key: str) -> list[dict]:
    return [p for p in source.get(tag, {}).get("units", {}).get(unit_key, []) if not _is_proxy(p)]


def _currency_of(unit: str, unit_key: str) -> str | None:
    """The reporting currency of a companyfacts unit key, or None if not money.

    companyfacts names money units by ISO code ("USD", "CAD") and per-share
    amounts as "CAD/shares". Share counts are not money and must never be
    translated — a Canadian filer's shares outstanding is a count, not an amount.
    """
    if unit_key == "shares":
        return None
    if unit_key.endswith("/shares"):
        head, _, tail = unit.partition("/")
        return head if tail == "shares" and len(head) == 3 and head.isalpha() else None
    return unit if len(unit) == 3 and unit.isalpha() else None


def _points_any_currency(source: dict, tag: str, unit_key: str, fx) -> list[tuple[dict, str]]:
    """Points for `tag`, preferring USD and otherwise the filer's own currency.

    Returns (point, currency) so the caller can translate. Without an `fx` table
    only USD is returned, which is the old behaviour: skipping a foreign filer
    reports nothing, while recording its figures unconverted would report them as
    dollars.
    """
    units = {u: [p for p in pts if not _is_proxy(p)]
             for u, pts in source.get(tag, {}).get("units", {}).items()}
    usd = [(p, "USD") for p in units.get(unit_key, [])]
    if fx is None:
        return usd
    # The filer's own currency fills every period and filing the USD points do
    # not. Taking USD whenever any existed dropped the rest: Lexin's 20-Fs
    # carry a USD convenience translation of one year, so every later filing's
    # RMB revenue was lost and its 2023 total ($1.84B) gave way to a narrower
    # tag ($1.18B).
    covered = {(p.get("start"), p.get("end"), p.get("filed")) for p, _ in usd}
    known = fx.currencies()
    for unit, pts in units.items():
        ccy = _currency_of(unit, unit_key)
        if ccy and ccy != "USD" and ccy in known:
            usd += [(p, ccy) for p in pts
                    if (p.get("start"), p.get("end"), p.get("filed")) not in covered]
            break
    return usd


def _by_currency(points: list[tuple[dict, str]]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for p, ccy in points:
        out.setdefault(ccy, []).append(p)
    return out


def _subtracts(ccy: str, p: dict) -> bool:
    """Whether one year-to-date figure in `ccy` can be taken from the next.
    Not under IAS 29: each is restated to the money of its own date, so the
    difference is a quarter plus the inflation on the months before it."""
    try:
        return not is_hyperinflationary(ccy, date.fromisoformat(p["end"]))
    except ValueError:
        return False


#: Per-share figures and the weighted counts behind them.
_PER_SHARE_FIELDS = frozenset({"eps_basic", "eps_diluted", "shares_basic", "shares_diluted",
                               "shares_convertible"})


def _report_ends(facts: dict) -> tuple[dict[str, str], set[tuple[str, str, str]]]:
    """Each filing's (accession's) latest period end, the period it reports,
    and the (accession, tag, end) of every three-month figure in it.
    Durations only, and none ending after the filing: a cover date or a
    maturity schedule is not the period reported."""
    ends: dict[str, str] = {}
    quarters: set[tuple[str, str, str]] = set()
    for name, ns in facts.items():
        if name == "dei":
            continue
        for tag, d in ns.items():
            for pts in d.get("units", {}).values():
                for p in pts:
                    a, e = p.get("accn"), p.get("end", "")
                    if not a or not p.get("start") or _after_filing(p):
                        continue
                    if e > ends.get(a, ""):
                        ends[a] = e
                    if 80 <= _days_between(p["start"], e) <= 100:
                        quarters.add((a, tag, e))
    return ends, quarters


def _an_earlier_quarter(p: dict, tag: str, report: tuple) -> bool:
    """A 10-Q's three-month figure for neither its own quarter nor the one a
    year before, where the 10-Q files none for its own quarter under that tag:
    the quarter's own figure under a mis-dated context. CleanSpark's June 2026
    10-Q dated its quarter's EPS share counts (268.4M) January-March and filed
    none for April-June, and as the newer filing they replaced the 267.8M
    that quarter's own 10-Q filed. A 10-Q that also files its own quarter is
    restating the earlier one, and stands. A mis-dated figure gives way to
    any other filing's for that period, and stands only where it is alone."""
    if not str(p.get("form", "")).startswith("10-Q") or not p.get("start"):
        return False
    ends, quarters = report
    a = p.get("accn") or ""
    rep = ends.get(a)
    if not rep or (a, tag, rep) in quarters:
        return False
    span = _days_between(p["start"], p["end"])
    gap = _days_between(p["end"], rep)
    return 80 <= span <= 100 and 60 <= gap <= 300


def _after_filing(p: dict) -> bool:
    """The point's period ends after the filing that reports it was filed."""
    filed = p.get("filed") or ""
    return bool(filed) and p.get("end", "") > filed


def _duration_ok(p: dict, period_type: str) -> bool:
    """Keep only the right-length duration for flow facts: ~1 quarter for
    quarterly, ~1 year for annual. companyfacts reports a 3-month AND a
    year-to-date value for the same fp/end (e.g. Q2 has an Apr-Jun figure and a
    Jan-Jun figure) — without this they collide and the cumulative one can win.
    Instant facts (balance sheet: no `start`) have no duration to check."""
    start = p.get("start")
    if not start:
        return True
    try:
        days = (date.fromisoformat(p["end"]) - date.fromisoformat(start)).days
    except (ValueError, KeyError):
        return True
    if period_type == "quarterly":
        # A single quarter: drops 6/9-month YTD above, and sub-quarter figures
        # below. Realty Income files a January-only buyback total; accepted as
        # a "quarter" it became a period of its own on 2026-01-31, between two
        # real quarters, and broke every trailing-twelve-month sum that needs
        # four consecutive ones. 60 days still admits 52/53-week quarters.
        return 60 <= days <= 120
    return 300 <= days <= 400       # a full year (drops partial-year)


#: How far a quarter may differ between the figures first filed and the latest,
#: and still be a correction rather than a recast onto another basis.
_CORRECTION = 0.10


def _by_version(points: list[dict]) -> dict[str, dict[str, list[dict]]]:
    """start -> end -> every version of that cumulative figure, oldest first."""
    out: dict[str, dict[str, list[dict]]] = {}
    for p in sorted(points, key=lambda p: p.get("filed") or ""):
        if p.get("start") and p.get("end"):
            out.setdefault(p["start"], {}).setdefault(p["end"], []).append(p)
    return out


def _as_filed(prev: list[dict], cur: list[dict]) -> tuple[float, float]:
    """Two successive cumulative figures as they stood when the second was
    first filed, from their versions, oldest first."""
    then = cur[0].get("filed") or ""
    before = next((p for p in reversed(prev) if (p.get("filed") or "") <= then), prev[0])
    return before["val"], cur[0]["val"]


def _recast_one_sided(revenue: list[dict]) -> set[tuple[str, str]]:
    """The (start, end) of the cumulative revenue whose latest version is not on
    the basis of the latest version of the figure before it.

    A company that sells a business recasts what it reports again, and only
    that. IFF's Q3 2026 10-Q took the nine months of 2025 from $8,301M to
    $5,838M while the year stood at the 10-K's $10,890M: the latest of each made
    a $5,052M fourth quarter out of a $2,589M one. The other way round,
    Occidental's 2025 10-K recast the year 2024 and nothing recast its nine
    months.

    The filing order cannot say it: Bank of America's 2025 10-K was already on
    the accounting its nine months moved to a year later. The pace can: the
    quarter is on the basis of the months before it, as first filed or latest,
    whichever it is more like. A difference of a tenth or less is a correction,
    and where both figures were recast they go together.

    Read from revenue alone, whose pace is steady, for the whole income
    statement: the sale of a business recasts every line of it, down to
    operating income. Elsewhere the latest versions stand, whose quarters add
    up to the latest year.
    """
    def off_pace(pair: tuple[float, float], ratio: float) -> float:
        so_far, through = pair
        return abs(math.log((through - so_far) * ratio / so_far)) if 0 < so_far < through else math.inf

    out: set[tuple[str, str]] = set()
    for start, series in _by_version(revenue).items():
        ends = sorted(series)
        for prev_end, end in zip(ends, ends[1:], strict=False):
            gap = _days_between(prev_end, end)
            if not 45 <= gap <= 120:
                continue
            prev, cur = series[prev_end], series[end]
            filed, latest = _as_filed(prev, cur), (prev[-1]["val"], cur[-1]["val"])
            if cur[-1]["val"] != filed[1] and prev[-1]["val"] != filed[0]:
                continue
            if abs((latest[1] - latest[0]) - (filed[1] - filed[0])) <= _CORRECTION * abs(filed[1] - filed[0]):
                continue
            ratio = _days_between(start, prev_end) / gap
            if off_pace(filed, ratio) < off_pace(latest, ratio):
                out.add((start, end))
    return out


def _ytd_to_quarters(points: list[dict], as_filed: set[tuple[str, str]] = frozenset()) -> list[dict]:
    """Discrete quarters differenced out of a cumulative year-to-date series.

    A 10-Q's cash flow statement is cumulative: Q2 reports six months from the
    fiscal year start, Q3 nine. Only Q1's cumulative figure is also a single
    quarter, so `_duration_ok` — which correctly drops the 6- and 9-month rows
    so they cannot be mistaken for quarters — leaves most filers with one
    quarterly cash-flow point per year. 6,716 of 6,971 symbols had fewer than
    four quarterly operating-cash-flow points since 2024, which is to say that
    a filed trailing-twelve-month cash flow could almost never be formed.

    The quarters are recoverable because the cumulative series contains them:
    Q2 = H1 - Q1, Q3 = 9M - H1, and Q4 = FY - 9M, which is also the only way a
    fourth quarter is ever obtained since a 10-K never reports one separately.

    Two guards keep this honest:

    * Consecutive ends must be about a quarter apart. A filer who reports only
      H1 and FY offers no Q2 and no Q3, and differencing them would present six
      months of cash flow as three.
    * A series is identified by its shared `start`. Points from different
      fiscal years have different starts and are never differenced against each
      other, which would otherwise subtract last year's cumulative total from
      this year's.

    The results are returned as derived points, so the existing rule applies:
    they fill gaps and never replace a figure the filer reported. Where a filer
    does tag discrete quarters, its own numbers win.

    `as_filed` names the cumulative figures to difference as first filed rather
    than in their latest versions (`_recast_one_sided`).
    """
    by_start: dict[str, dict[str, dict]] = {}
    #: When each cumulative figure was first filed, whichever version wins.
    earliest: dict[tuple[str, str], str] = {}
    for p in points:
        start, end = p.get("start"), p.get("end")
        if not start or not end:
            continue
        # Latest filed wins per end date: a restated cumulative figure
        # supersedes the original, exactly as the PIT dedupe does elsewhere.
        prior = by_start.setdefault(start, {}).get(end)
        if prior is None or (p.get("filed") or "") >= (prior.get("filed") or ""):
            by_start[start][end] = p
        f = p.get("filed") or ""
        if f and (not earliest.get((start, end)) or f < earliest[(start, end)]):
            earliest[(start, end)] = f

    versions = _by_version(points) if as_filed else {}
    out: list[dict] = []
    for series in by_start.values():
        ends = sorted(series)
        for i, (prev_end, end) in enumerate(zip(ends, ends[1:])):
            try:
                gap = (date.fromisoformat(end) - date.fromisoformat(prev_end)).days
            except ValueError:
                continue
            if not 45 <= gap <= 120:
                continue
            prev, cur = series[prev_end], series[end]
            start = cur["start"]
            before, through = prev["val"], cur["val"]
            if (start, end) in as_filed:
                before, through = _as_filed(versions[start][prev_end], versions[start][end])
            out.append({
                **cur,
                # Known once both figures were: the 10-K that first filed the
                # year, not the latest one repeating it as a comparative.
                # Stamped with the winner's date, Viavi's FY2024 fourth
                # quarter became known in August 2026, and 72% of fourth
                # quarters read as unknown for a year after they were public.
                "known": max(earliest.get((start, prev_end), prev.get("filed") or ""),
                             earliest.get((start, end), cur.get("filed") or "")),
                # The derived point spans the gap, which is what makes
                # `_period_type` and `_duration_ok` read it as a quarter.
                "start": prev_end,
                "val": through - before,
                # The cumulative figure it came out of: its sign is the
                # filer's sign convention for the line (see standardize_company).
                "cum": through,
                "of_year": 340 <= _days_between(start, end) <= 380,
                # Position in the year, not the label on the filing that
                # carried it: the fourth quarter comes out of a row stamped
                # `fp=FY`, and calling it FY would collide with the annual
                # figure it was just differenced from.
                "fp": f"Q{min(i + 2, 4)}",
            })
    return out


def _spans(points: list[dict]) -> dict[tuple, float]:
    """(start, end) -> value, the latest filed winning."""
    out: dict[tuple, tuple[str, float]] = {}
    for p in points:
        k = (p.get("start"), p.get("end"))
        if k[0] and k[1] and (k not in out or (p.get("filed") or "") >= out[k][0]):
            out[k] = (p.get("filed") or "", p["val"])
    return {k: v for k, (_, v) in out.items()}


def _continuing_twins(a: str, b: str) -> bool:
    """A tag and its "...ContinuingOperations" form: one line, the second
    without discontinued operations."""
    return a + "ContinuingOperations" == b or b + "ContinuingOperations" == a


def _predecessors_across_a_tag_switch(points: list[dict],
                                      others: list[list[dict]],
                                      twins: frozenset[int] = frozenset()) -> list[dict]:
    """Points another tag of the field lends this one's cumulative series: the
    year-to-date figure just before one of its own, which it lacks.

    A filer that retags a line mid-year leaves each tag a broken series:
    Alphabet's 2026 first-quarter dividends are only under PaymentsOfDividends,
    its half year only under PaymentsOfOrdinaryDividends, so no tag held the
    second quarter. Lent only by a tag that gives the same figure for every
    span both report, and at least one: the same line, not a sibling (all
    dividends against common only). Marked `lent`; a quarter that ends on a
    lent point is that tag's own to derive.

    A tag and its continuing-operations twin (`twins`, indexes into `others`)
    need no shared span: Keel files its financing cash flow as continuing
    operations in its first-quarter 10-Qs and its 10-K and as the plain total
    in the others, never both in one filing, so no tag held its second or
    fourth quarter. Any span both do report must still agree.
    """
    mine = _spans(points)
    out: list[dict] = []
    for i, other in enumerate(others):
        theirs = _spans(other)
        shared = mine.keys() & theirs.keys()
        if not (shared or i in twins) or not all(_same_figure(mine[k], theirs[k]) for k in shared):
            continue
        for p in other:
            start, end = p.get("start"), p.get("end")
            if not start or not end or (start, end) in mine:
                continue
            try:
                e = date.fromisoformat(end)
                follows = any(s == start and 45 <= (date.fromisoformat(n) - e).days <= 120
                              for s, n in mine)
            except ValueError:
                continue
            if follows:
                out.append({**p, "lent": True})
                mine[(start, end)] = p["val"]
    return out


def _one_sign(points: list[dict]) -> list[dict]:
    """A payment's points with one sign wherever the filer has used both.

    The same span filed as 466 one year and -466 the next is the filer's
    convention changing, not the payment: Fresenius's nine months of 2018
    (732) less a half year re-filed as -466 made a quarter of 1,198. Settled
    for every figure counted from the same date, as those are taken from one
    another: Southwest filed its year both ways and the nine months only as
    a negative."""
    seen: dict[tuple, set[float]] = {}
    for p in points:
        seen.setdefault((p.get("start"), p.get("end")), set()).add(p["val"])
    both = {start for (start, _end), vals in seen.items() if any(v and -v in vals for v in vals)}
    return [{**p, "val": abs(p["val"])} if p.get("start") in both else p for p in points]


def _first_quarter_from_half(points: list[dict]) -> list[dict]:
    """The first quarter, as the half-year less the second quarter.

    A company whose first 10-Q is for its second quarter — SpaceX listed in
    June 2026 — reports the discrete quarter and the six months to date, and
    never files a first quarter. Q1 = H1 - Q2 recovers it (SpaceX: $12.51bn -
    $7.81bn = $4.69bn revenue), and with it half a year's growth rate where
    one quarter's was all there was. Derived, so it only fills a gap.
    """
    out: list[dict] = []
    halves = [p for p in points if p.get("start") and p.get("end")]
    for h in halves:
        try:
            hs, he = date.fromisoformat(h["start"]), date.fromisoformat(h["end"])
        except ValueError:
            continue
        if not 150 <= (he - hs).days <= 200:
            continue
        for q in halves:
            if q["end"] != h["end"] or q is h:
                continue
            try:
                qs = date.fromisoformat(q["start"])
            except ValueError:
                continue
            if not 80 <= (qs - hs).days <= 100:
                continue
            out.append({**h, "start": h["start"],
                        "end": (qs - timedelta(days=1)).isoformat(),
                        "val": h["val"] - q["val"], "cum": h["val"], "fp": "Q1"})
            break
    return out


def _span_key(p: dict) -> tuple:
    """(end, length in months) — how component figures are matched.

    Not (start, end, fp): a quarter differenced out of year-to-date figures
    starts on the prior period's END (2025-09-27) where the filed quarter
    starts the day after (2025-09-28), and its fp is positional. The length
    still separates a quarter from the year-to-date figure on the same end.
    """
    start, end = p.get("start"), p.get("end")
    if not start or not end:
        return (end, None, p.get("fp"))
    try:
        months = round((date.fromisoformat(end) - date.fromisoformat(start)).days / 30.44)
    except ValueError:
        return (end, None, p.get("fp"))
    return (end, months)


def _component_sum(source: dict, comps: list[str], unit_key: str,
                   mode: str = "all", subsumed: dict[str, str] | None = None,
                   successors: dict[str, list[str]] | None = None) -> list[dict]:
    """Sum component tags aligned on (start, end, fp).

    `mode="all"` requires every component in a period (D&A is depreciation AND
    amortisation). `mode="any"` sums whichever are present: capital spending is
    split across optional lines — HIVE files machinery plus other PP&E,
    CleanSpark mining assets plus other productive assets — and requiring all of
    them left both with no capex at all.

    Alignment includes `start`, and the result carries it, for one reason:
    companyfacts reports a three-month AND a year-to-date value against the same
    `end` and `fp`. Keying on (end, fp) alone let a nine-month cost pair with a
    nine-month operating income and emerge labelled as a quarter — CleanSpark's
    Q3 FY2026 came back as $455.6M, the nine-month figure, instead of $138.0M.
    Carrying `start` is also what lets `_duration_ok` drop the YTD rows
    downstream; without it every derived flow silently bypassed that guard.

    `subsumed` maps a component to the one that already contains it where both
    are filed for a period (`components_subsumed` in facts.yaml). Each result
    carries its `parts`, the values summed.

    `successors` maps a component to tags a filer may move it to
    (`components_successors`). One fills the component's periods only where
    the filer proves the move: the two tags give the same figure for a span
    both report. Coherent moved its intangibles amortization ($69.4M a
    quarter) to OtherAmortizationOfDeferredCharges in its September 2026
    10-Q, restating the year-ago quarter under it at the same $69,446K, and
    its D&A read as depreciation alone: $77.7M for $147.1M.
    """
    subsumed = subsumed or {}
    successors = successors or {}
    containers: dict[str, dict[tuple, float]] = {}
    for tag, outer in subsumed.items():
        outer_pts = _points(source, outer, unit_key)
        spans = {_span_key(p): p["val"] for p in outer_pts}
        for d in _ytd_to_quarters(outer_pts):  # a year-to-date line holds quarters too
            spans.setdefault(_span_key(d), d["val"])
        containers[tag] = spans
    per_key: dict[tuple, dict] = {}
    for i, tag in enumerate(comps):
        pts = _points(source, tag, unit_key)
        for nxt in successors.get(tag, ()):
            later = _points(source, nxt, unit_key)
            own = {_span_key(p): p["val"] for p in pts}
            shared = [k for k in own if k in {_span_key(q) for q in later}]
            theirs = {_span_key(q): q["val"] for q in later}
            if shared and all(_same_figure(own[k], theirs[k]) for k in shared):
                pts = pts + [q for q in later if _span_key(q) not in own]
        if tag in containers:
            # Only a line at least as large can hold this one.
            held = containers[tag]
            pts = [p for p in pts if not (_span_key(p) in held and held[_span_key(p)] >= p["val"])]
        latest: dict[tuple, dict] = {}
        for p in pts:
            k = _span_key(p)
            if k not in latest or p.get("filed", "") > latest[k].get("filed", ""):
                latest[k] = p
        # A component tagged only year-to-date still has quarters inside it.
        # Viavi's depreciation is cumulative while its amortization is per
        # quarter; summed on discrete points, its Q2 and Q3 D&A was
        # amortization alone and the remainder landed in Q4. A filed quarter
        # still beats a differenced one.
        for d in _ytd_to_quarters(pts):
            latest.setdefault(_span_key(d), d)
        for k, p in latest.items():
            if i == 0 or (k not in per_key and mode == "any"):
                # A line this period lacks is a line it did not have ('any').
                per_key[k] = {"start": p.get("start"), "end": p.get("end"), "fp": p.get("fp"),
                              "fy": p.get("fy"), "filed": p.get("filed", ""),
                              "val": p["val"], "parts": [p["val"]],
                              **({"was_year": True} if p.get("was_year") else {})}
            elif k in per_key:  # require the key in every component (intersection)
                per_key[k]["val"] += p["val"]
                per_key[k]["parts"].append(p["val"])
                per_key[k]["filed"] = max(per_key[k]["filed"], p.get("filed", ""))
                if p.get("was_year"):
                    per_key[k]["was_year"] = True
        if i > 0 and mode != "any":  # drop keys missing from this component
            per_key = {k: v for k, v in per_key.items() if k in latest}
    return list(per_key.values())


_IFRS_ST = "ShorttermBorrowings"
_IFRS_CPLT = "CurrentPortionOfLongtermBorrowings"
_IFRS_CURRENT = {"CurrentBorrowingsAndCurrentPortionOfNoncurrentBorrowings", _IFRS_ST, _IFRS_CPLT}
_IFRS_NONCURRENT = {"NoncurrentPortionOfNoncurrentBorrowings", "LongtermBorrowings"}

#: Banks' term borrowings, mapped to debt_noncurrent: each is one PART of a
#: bank's long-term debt (metrics/registry/facts.yaml).
_DEBT_COMPONENTS = frozenset({"SubordinatedDebt", "JuniorSubordinatedNotes",
                              "FederalHomeLoanBankAdvancesLongTerm"})
#: The bank debt tags mapped in October 2026. Filed at 0 or below they are not
#: reported: Great Southern's FHLB advances of 0 would read as a complete,
#: debt-free sheet, and Potomac Bancshares filed -$1.22M.
_BANK_DEBT_TAGS = _DEBT_COMPONENTS | {"LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities"}

_BANK_LTD_TOTAL = "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities"


def _bank_total_only_fills_in(best: dict[tuple, dict], raw: list[dict]) -> None:
    """The total with current maturities is debt_total only where the filer
    files no other total for the period.

    JPMorgan and U.S. Bancorp file nothing else, which is why it is mapped.
    Ball files its footnote's carrying amount ($7,052M) in the 10-K and this
    total ($6,993M) again in a later filing, and the later filing won: eleven
    filers' total debt fell by up to 2%.
    """
    for key in [k for k in best if k[0] == "debt_total"]:
        if best[key]["tag"] != _BANK_LTD_TOTAL:
            continue
        # Any filing's figure for the date: an instant is one figure whichever
        # report (10-K or a later 10-Q's comparative) carries it.
        others = [r for r in raw if r["field"] == "debt_total" and r["period_end"] == key[1]
                  and r["tag"] != _BANK_LTD_TOTAL]
        if others:
            best[key] = {**max(others, key=lambda r: (r["filed"], r["value"])), "period_type": key[2]}


#: Named instruments: a balance sheet can list one of these beside a line of
#: other long-term debt, where a total (LongTermDebtNoncurrent) already holds it.
_DEBT_INSTRUMENTS = frozenset({
    "ConvertibleDebtNoncurrent", "ConvertibleNotesPayable", "ConvertibleDebt", "SeniorNotes",
    "SecuredDebt", "ConvertibleLongTermNotesPayable", "UnsecuredLongTermDebt",
    "SeniorLongTermNotes", "SecuredLongTermDebt"})
_OTHER_DEBT = "OtherLongTermDebtNoncurrent"


def _other_debt_beside_an_instrument(best: dict[tuple, dict], raw: list[dict]) -> None:
    """A named instrument and a line of other long-term debt filed together are
    two lines, and long-term debt is both.

    TransMedics' balance sheet lists convertible senior notes ($454.3M) and its
    term loan as "long-term debt, net" ($39.7M, OtherLongTermDebtNoncurrent),
    with no total; by value the notes alone were its long-term debt. Only from
    one filing, and never onto a total or onto the other line itself.
    """
    for key in [k for k in best if k[0] == "debt_noncurrent"]:
        cur = best[key]
        if cur["tag"] not in _DEBT_INSTRUMENTS:
            continue
        other = [r for r in raw if r["field"] == "debt_noncurrent" and r["tag"] == _OTHER_DEBT
                 and r["period_end"] == key[1] and r["filed"] == cur["filed"] and r["value"] > 0]
        if other:
            best[key] = {**cur, "value": cur["value"] + other[0]["value"],
                         "tag": f"{cur['tag']}+{_OTHER_DEBT}"}


#: A balance-sheet line of long-term debt, and the instrument line a filer may
#: list beside it (`_instruments_beside_long_term_debt`).
_BESIDE = {"debt_noncurrent": ("LongTermDebtNoncurrent", "ConvertibleDebtNoncurrent"),
           "debt_current": ("LongTermDebtCurrent", "ConvertibleDebtCurrent")}


def _instruments_beside_long_term_debt(best: dict[tuple, dict], raw: list[dict]) -> None:
    """Convertibles on their own lines beside long-term debt are added to it,
    where the filer's own per-kind statement shows the lines are separate.

    TeraWulf's 10-K and March 2026 10-Q tag the senior notes as LongTermDebt*
    ($43.6M + $3,060.2M) and the convertibles on lines of their own ($490.4M +
    $1,597.3M); LongTermDebt is the notes alone. Most filers that tag both put
    the convertibles inside LongTermDebtNoncurrent, and companyfacts cannot
    tell the two apart. TeraWulf's September 10-Q restates December per kind
    of debt (`by_type`, filing_xbrl.debt_by_type): $4,635.0M, exactly the
    10-K's $3,052.2M + $1,582.8M. With that proof (any date, either line):
    - each period's long-term line takes the same filing's convertible line;
    - a LongTermDebt total that is that filing's long-term lines alone, below
      the completed lines, is no total and is dropped.
    """
    def same(a: float, b: float) -> bool:
        return abs(a - b) <= 0.001 * max(abs(a), abs(b))

    by = defaultdict(list)                       # (field, end, filed) -> rows
    for r in raw:
        if r["field"] in _BESIDE or r["field"] == "debt_total":
            by[(r["field"], r["period_end"], r["filed"])].append(r)

    def tagged(field: str, end: str, filed: str, tag: str) -> dict | None:
        return next((r for r in by.get((field, end, filed), ())
                     if r["tag"] == tag and not r.get("by_type")), None)

    proven = False
    for r in raw:
        if not (r.get("by_type") and r["field"] in _BESIDE):
            continue
        line_tag, inst_tag = _BESIDE[r["field"]]
        for (f, end, filed), _rows in list(by.items()):
            if f != r["field"] or end != r["period_end"]:
                continue
            line, inst = tagged(f, end, filed, line_tag), tagged(f, end, filed, inst_tag)
            if (line and inst and inst["value"] > 0
                    and same(line["value"] + inst["value"], r["value"])):
                proven = True
    if not proven:
        return

    for key in [k for k in best if k[0] in _BESIDE]:
        cur = best[key]
        line_tag, inst_tag = _BESIDE[key[0]]
        if cur["tag"] != line_tag or cur.get("by_type"):
            continue
        inst = tagged(key[0], key[1], cur["filed"], inst_tag)
        if inst and inst["value"] > 0:
            best[key] = {**cur, "value": cur["value"] + inst["value"],
                         "tag": f"{line_tag}+{inst_tag}"}

    for key in [k for k in best if k[0] == "debt_total"]:
        total = best[key]
        if total["tag"] != "LongTermDebt":
            continue
        parts = [tagged(f, key[1], total["filed"], _BESIDE[f][0])
                 for f in ("debt_current", "debt_noncurrent")]
        own = sum(p["value"] for p in parts if p)
        lines = sum(best[(f,) + key[1:]]["value"] for f in _BESIDE if (f,) + key[1:] in best)
        if parts[1] and same(own, total["value"]) and lines > total["value"] * 1.001:
            del best[key]


_CASH_TOTAL = "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"
#: The filer's restricted cash, as one figure or as its current and non-current parts.
_RESTRICTED_CASH = (("RestrictedCash",), ("RestrictedCashAndCashEquivalents",),
                    ("RestrictedCashCurrent", "RestrictedCashNoncurrent"),
                    ("RestrictedCashAndCashEquivalentsCurrent", "RestrictedCashAndCashEquivalentsNoncurrent"),
                    ("RestrictedCashNoncurrent",), ("RestrictedCashCurrent",))


def _cash_net_of_restricted(best: dict[tuple, dict], usgaap: dict) -> None:
    """Cash is the balance-sheet `Cash` line where the total standing in for it
    is that line plus the filer's own restricted cash.

    TransMedics files `Cash` ($472.7M) and the cash-flow statement's total with
    restricted cash ($491.1M), and no cash-and-equivalents line; the total
    ranked first and served as cash. Its restricted cash, $18.4M, is the whole
    difference. Where restricted cash does not explain the gap, `Cash` may be
    only part of the line (cash beside money-market funds) and the total stays.
    """
    def at(tag: str) -> dict[str, float]:
        out: dict[str, tuple[str, float]] = {}
        for p in _points(usgaap, tag, "USD"):
            if "start" not in p and (p["end"] not in out or p.get("filed", "") >= out[p["end"]][0]):
                out[p["end"]] = (p.get("filed", ""), p["val"])
        return {e: v for e, (_, v) in out.items()}

    keys = [k for k in best if k[0] == "cash_and_equivalents" and best[k]["tag"] == _CASH_TOTAL]
    if not keys:
        return
    cash = at("Cash")
    restricted = [[at(t) for t in group] for group in _RESTRICTED_CASH]
    for key in keys:
        end, total = key[1], best[key]["value"]
        if end not in cash or cash[end] >= total:
            continue
        for parts in restricted:
            if all(end in p for p in parts) and _same_figure(
                    cash[end] + sum(p[end] for p in parts), total):
                best[key] = {**best[key], "value": cash[end], "tag": "Cash"}
                break


#: The taxonomy's name for earnings before interest and taxes.
_EBIT_NAMED = ("IncomeLossFromContinuingOperationsBeforeInterestExpenseInterestIncome"
               "IncomeTaxesExtraordinaryItemsNoncontrollingInterestsNet")
_PERIOD_MONTHS = {"quarterly": 3, "annual": 12}


def _pretax_under_an_ebit_name(best: dict[tuple, dict], raw: list[dict], usgaap: dict) -> None:
    """Pretax income filed under the EBIT name is pretax only where it is.

    RIOT and HIVE tag their income-before-taxes line with it, and no quarter of
    either had pretax income: HIVE's -$78.534M less $0.167M of tax is its
    -$78.701M net loss; RIOT files no total tax line in its 10-Qs, but its
    operating income ($1.224M) and other income ($2.883M) add up to the $4.107M.
    A line that really is before interest proves neither and is dropped, before
    it can refuse the net income + tax identity a filer's other periods use;
    and a pretax tag for the period, from any filing, is kept over it.
    """
    def filed_lines(r: dict, months: int) -> float | None:
        total = 0.0
        for tag in ("OperatingIncomeLoss", "NonoperatingIncomeExpense"):
            p = next((p for p in _points(usgaap, tag, "USD")
                      if p.get("end") == r["period_end"] and p.get("filed") == r["filed"]
                      and _span_key(p)[1] == months), None)
            if p is None:
                return None
            total += p["val"]
        return total

    for key in [k for k in best if k[0] == "pretax_income" and best[k]["tag"] == _EBIT_NAMED]:
        r = best[key]
        named = [x for x in raw if x["field"] == "pretax_income" and x["tag"] != _EBIT_NAMED
                 and (x["field"], x["period_end"], x["period_type"]) == key
                 and not _net_income_as_pretax(best, key, x)]
        if named:
            best[key] = max(named, key=lambda x: (x["filed"], -x["tag_rank"]))
            continue
        net, tax = (best.get((f,) + key[1:]) for f in ("net_income", "income_tax_expense"))
        if net and tax and _same_figure(net["value"] + tax["value"], r["value"]):
            continue
        lines = filed_lines(r, _PERIOD_MONTHS[key[2]])
        if lines is not None and _same_figure(lines, r["value"]):
            continue
        del best[key]


def _net_income_as_pretax(best: dict[tuple, dict], key: tuple, r: dict) -> bool:
    """`r`, a pretax figure, is the period's net income to the dollar, and
    the period has income tax."""
    net, tax = (best.get((f,) + key[1:]) for f in ("net_income", "income_tax_expense"))
    return bool(net and tax and tax["value"] and net["value"] == r["value"])


def _pretax_that_is_net_income(best: dict[tuple, dict], usgaap: dict) -> None:
    """A pretax figure equal to net income to the dollar, with income tax in
    the period, is net income under the pretax tag where the filing's
    EBIT-named figure is net income and the tax apart: that is pretax.

    CleanSpark tags its net loss ($378.711M) as pretax and its pretax loss
    ($410.126M) with the EBIT name, every quarter: pretax read as net income,
    and its tax rate as nothing.
    """
    for key in [k for k in best if k[0] == "pretax_income" and best[k]["tag"] != _EBIT_NAMED]:
        r = best[key]
        if not _net_income_as_pretax(best, key, r):
            continue
        net, tax = (best[(f,) + key[1:]] for f in ("net_income", "income_tax_expense"))
        months = _PERIOD_MONTHS[key[2]]
        ebit = next((p for p in _points(usgaap, _EBIT_NAMED, "USD")
                     if p.get("end") == key[1] and p.get("filed") == r["filed"]
                     and _span_key(p)[1] == months), None)
        # Only on that proof: equal pretax and net income could as well be
        # pretax under the net income tag.
        if ebit and _to_the_tax(abs(ebit["val"] - net["value"]), abs(tax["value"]), tax["value"]):
            best[key] = {**r, "value": float(ebit["val"]), "tag": _EBIT_NAMED}


def _to_the_tax(a: float, b: float, tax: float) -> bool:
    """`a` and `b` agree within 1% of the tax: pretax's own rounding would
    let a small tax pass with either sign."""
    return abs(a - b) <= 0.01 * abs(tax)


def _tax_signed_by_its_statement(best: dict[tuple, dict]) -> None:
    """Income tax is pretax less net income: a tax its own statement shows
    with the other sign takes that sign.

    CleanSpark's December 2025 quarter: pretax loss $410.126M, net loss
    $378.711M, a $31.415M benefit tagged as $31.415M of expense.
    """
    for key in [k for k in best if k[0] == "income_tax_expense"]:
        tax = best[key]
        pre, net = (best.get((f,) + key[1:]) for f in ("pretax_income", "net_income"))
        if not (pre and net and tax["value"]):
            continue
        if (_to_the_tax(pre["value"] + tax["value"], net["value"], tax["value"])
                and not _to_the_tax(pre["value"] - tax["value"], net["value"], tax["value"])):
            best[key] = {**tax, "value": -tax["value"]}


#: A total of a kind of debt, current and non-current, beside its current
#: part and the non-current lines a filer may give for the rest.
_TOTAL_AND_PARTS = {
    "ConvertibleNotesPayable": ("ConvertibleNotesPayableCurrent",
                                ("ConvertibleLongTermNotesPayable", "ConvertibleDebtNoncurrent")),
    "ConvertibleDebt": ("ConvertibleDebtCurrent",
                        ("ConvertibleDebtNoncurrent", "ConvertibleLongTermNotesPayable")),
}


def _total_less_its_current_part(best: dict[tuple, dict], raw: list[dict]) -> None:
    """Long-term debt that is a total of current and non-current, where the
    same filing proves it, is the non-current part.

    SharonAI's June 2026 10-Q tags its convertibles as the total ($1,006.535M),
    the current part ($0.020M) and the long-term part ($1,006.515M), and gives
    December's total ($129.0M) beside a current part of $129.0M. Read as
    long-term debt, the total counted the current notes twice. Most filers that
    use the total tag mean the long-term line, so only that proof moves it.
    """
    def line(tag: str, end: str, filed: str) -> dict | None:
        return next((r for r in raw if r["tag"] == tag and r["period_end"] == end
                     and r["filed"] == filed), None)

    for key in [k for k in best if k[0] == "debt_noncurrent" and best[k]["tag"] in _TOTAL_AND_PARTS]:
        total = best[key]
        cur_tag, rest = _TOTAL_AND_PARTS[total["tag"]]
        cur = line(cur_tag, key[1], total["filed"])
        if not cur or cur["field"] != "debt_current":
            continue
        if _same_figure(cur["value"], total["value"]):
            del best[key]
            continue
        part = next((x for t in rest if (x := line(t, key[1], total["filed"]))
                     and _same_figure(cur["value"] + x["value"], total["value"])), None)
        if part:
            best[key] = {**part, "period_type": key[2]}


_CONTRACT_ASSETS = "ContractWithCustomerAssetNet"
_AR_CHANGE = "IncreaseDecreaseInAccountsReceivable"


def _receivables_from_contract_assets(best: dict[tuple, dict], usgaap: dict) -> None:
    """Receivables a filer tags as contract assets, where its cash flow proves it.

    Lumentum tags its trade receivables ContractWithCustomerAssetNet ($625.7M
    at September 2026) and had no receivables line, so its DSO and cash
    conversion cycle were served from 2018. Contract assets are usually
    another line; here each quarter's change in it is the cash flow's change
    in receivables ($3.8M, $28.4M, -$5.7M, $56.9M...). Taken only where that
    holds in at least three quarters and three in four checked, and then for
    every balance date the line has, over the mapped tags.
    """
    filed: dict[str, str] = {}
    level: dict[str, float] = {}
    for p in _points(usgaap, _CONTRACT_ASSETS, "USD"):
        if "start" not in p and p.get("filed", "") >= filed.get(p["end"], ""):
            filed[p["end"]], level[p["end"]] = p.get("filed", ""), p["val"]
    if len(level) < 4:
        return
    flows = _points(usgaap, _AR_CHANGE, "USD")
    change = _spans(flows)
    for d in _ytd_to_quarters(flows):
        change.setdefault((d["start"], d["end"]), d["val"])
    ends = sorted(level)
    checks = matches = 0
    for prev, end in zip(ends, ends[1:]):
        c = next((v for (a, b), v in change.items() if b == end and 45 <= _days_between(a, b) <= 120
                  and abs(_days_between(prev, a)) <= 3), None)
        if c is None:
            continue
        checks += 1
        if abs((level[end] - level[prev]) - c) <= max(0.005 * abs(level[end]), 0.02 * abs(c)):
            matches += 1
    if matches < 3 or matches < 0.75 * checks:
        return
    for (field, end, pt), row in list(best.items()):
        if field != "total_assets" or end not in level:
            continue
        best[("receivables", end, pt)] = {
            **row, "field": "receivables", "value": level[end], "tag": _CONTRACT_ASSETS}


def _days_between(a: str, b: str) -> int:
    try:
        return (date.fromisoformat(b) - date.fromisoformat(a)).days
    except ValueError:
        return 10_000


#: How close face less discount must come to the balance-sheet lines for the
#: footnote to read as face value.
_FACE_VALUE_TOLERANCE = 0.05
#: The same for the issuance-cost tags (debt_discount's last two).
_ISSUANCE_COST_TOLERANCE = 0.005
#: debt_discount's discount-only tags, which `_FACE_VALUE_TOLERANCE` applies to.
_DISCOUNT_ONLY = frozenset({"DebtInstrumentUnamortizedDiscountPremiumNet",
                            "DebtInstrumentUnamortizedDiscount"})


def _face_value_footnote_gives_way(best: dict[tuple, dict], raw: list[dict]) -> None:
    """Drop a DebtInstrumentCarryingAmount total that is face value.

    The tag means the carrying amount, but some filers put the principal
    there: Nebius's $4,836.8M sits beside a $650.4M unamortized discount and
    $4,127.7M of balance-sheet debt. Total debt takes the larger of the lines
    and the total (the CoreWeave rule), so face value put $0.7B too much in
    its net debt and EV. Where face less the period's discount is within
    `_FACE_VALUE_TOLERANCE` of the lines, the lines are the debt. The
    discount (`debt_discount`) is read only for this; a footnote with no
    discount filed, or one the discount does not explain, stands. Another
    total from the same filing that is the lines' own figure (CoreWeave's
    LongTermDebt, $24,859M beside $25,149M of principal) takes its place;
    with none, there is no total.

    The discount with issuance costs, or deferred financing costs (CoreWeave
    $290M, IREN $144M), must reconcile within `_ISSUANCE_COST_TOLERANCE`: a
    deferred-cost balance can be a revolver's asset rather than the gap
    between principal and carrying amount, and only an exact fit says it is.
    """
    for key in [k for k in best if k[0] == "debt_total"]:
        total = best[key]
        if total["tag"] != "DebtInstrumentCarryingAmount":
            continue
        lines = [best[(f,) + key[1:]]["value"] for f in ("debt_current", "debt_noncurrent")
                 if (f,) + key[1:] in best]
        if not lines or sum(lines) <= 0:
            continue
        # Any filing's discount for the date, each tag at its own tolerance: a
        # later filing's issuance-cost figure must not hide the discount an
        # earlier one reconciled with.
        discs = [r for r in raw if r["field"] == "debt_discount" and r["period_end"] == key[1]
                 and r["value"] > 0]
        if any(abs(total["value"] - d["value"] - sum(lines))
               <= (_FACE_VALUE_TOLERANCE if d["tag"] in _DISCOUNT_ONLY else _ISSUANCE_COST_TOLERANCE)
               * sum(lines) for d in discs):
            same = [r for r in raw if r["field"] == "debt_total" and r["period_end"] == key[1]
                    and r["filed"] == total["filed"] and r["tag"] != total["tag"]
                    and _same_figure(r["value"], sum(lines))]
            if same:
                best[key] = {**same[0], "period_type": key[2]}
            else:
                del best[key]


#: How far back the engine carries a long-term total into a period that
#: reported current debt and no long-term line (compute.CARRY_DEBT_DAYS).
_CARRY_DEBT_DAYS = {"quarterly": 200, "annual": 400}


def _components_yield_to_carried_debt(best: dict[tuple, dict], raw: list[dict]) -> None:
    """Keep a bank's debt components from standing in for its long-term debt.

    The components (`_DEBT_COMPONENTS`) are parts of long-term debt, mapped for
    the banks that file nothing else. Where the filer does file its total,
    the total is the period's long-term debt:

    - Same date, any filing. Unity Bancorp's 2024 10-K files LongTermDebt of
      $230.8M; its 2025 10-K repeats only $10.3M of subordinated debt for that
      date, and as the later filing it won (every year 2018-2024). First
      Bancorp's June 2026 10-Q files both at $200M and the tie went to the
      component. A non-component figure for the date (latest filed, then
      largest) replaces the component.
    - Earlier date. A regional bank's 10-K tags its long-term debt ($500M) and
      its 10-Qs only the subordinated notes inside it ($100M). Kept, the notes
      stop the engine carrying the year-end figure into the quarter
      (`compute._carried_debt_sql` carries only into periods with no
      long-term line), and $500M reads as $100M. Where the engine would carry
      (the period has a current-debt line, and the newest earlier total is
      within its window, which never counts a component as a total) the
      component gives way, so the period reads exactly as before banks'
      components were mapped. Elsewhere it stays: dropped where nothing is
      carried, the period had no debt at all (First Guaranty, $14.2M to none).
    - A component filed as exactly the period's current debt is that borrowing
      tagged twice (Hanover Bancorp: $59.81M as short-term borrowings and as
      long-term FHLB advances) and gives way, in any period type.
    """
    from datetime import date

    totals: dict[str, list[dict]] = {}
    for r in raw:
        if r["field"] == "debt_noncurrent" and r["tag"] not in _DEBT_COMPONENTS:
            totals.setdefault(r["period_end"], []).append(r)
    for key in [k for k in best if k[0] == "debt_noncurrent"]:
        if best[key]["tag"] in _DEBT_COMPONENTS and key[1] in totals:
            best[key] = {**max(totals[key[1]], key=lambda r: (r["filed"], r["value"])),
                         "period_type": key[2]}

    for key in [k for k in best if k[0] == "debt_noncurrent"]:
        cur = best.get(("debt_current", key[1], key[2]))
        if best[key]["tag"] in _DEBT_COMPONENTS and cur and cur["value"] == best[key]["value"]:
            del best[key]

    totals_by_date = sorted({k[1] for k, r in best.items()
                             if k[0] == "debt_noncurrent" and r["tag"] not in _DEBT_COMPONENTS})
    for key in [k for k in best if k[0] == "debt_noncurrent"]:
        if best[key]["tag"] not in _DEBT_COMPONENTS or ("debt_current", key[1], key[2]) not in best:
            continue
        # The engine's own rule: the newest earlier total, if recent enough.
        earlier = [e for e in totals_by_date if e <= key[1]]
        if earlier and ((date.fromisoformat(key[1]) - date.fromisoformat(earlier[-1])).days
                        <= _CARRY_DEBT_DAYS[key[2]]):
            del best[key]


def _same_figure(a: float, b: float) -> bool:
    return abs(a - b) <= 0.005 * max(abs(a), abs(b))


def _reconcile_ifrs_debt(best: dict[tuple, dict], raw: list[dict]) -> None:
    """Make IFRS current + non-current debt add up to what the filer owes.

    IFRS filers tag borrowings less uniformly than US filers, and two shapes
    would otherwise miscount:

    - Current debt split in two. Without the combined balance-sheet line, a
      filer reports short-term borrowings and the current portion of long-term
      debt separately (Eni: 4.93B + 3.43B; Telus: 0.92B + 3.10B), and the tag
      ranking would keep only one. They are added, from the same filing,
      unless they are the same figure filed twice (Novo Nordisk: 12.02B under
      both, which is its whole current debt).
    - One total filed as both current and non-current. Cenovus tags 11.03B as
      current borrowings AND as long-term borrowings, reports zero short-term
      debt and zero current portion, and states 11.0B of total borrowings;
      summing doubled its debt. Where the two lines carry the same figure, the
      current one is dropped.

    US-GAAP rows are never touched: only rows whose winning tag is an IFRS
    borrowings concept.
    """
    split: dict[tuple, dict] = {}
    for r in raw:
        if r["field"] == "debt_current" and r["tag"] in (_IFRS_ST, _IFRS_CPLT):
            split[(r["period_end"], r["period_type"], r["filed"], r["tag"])] = r
    for key in [k for k in best if k[0] == "debt_current"]:
        _, end, ptype = key
        cur = best[key]
        if cur["tag"] in (_IFRS_ST, _IFRS_CPLT):
            st = split.get((end, ptype, cur["filed"], _IFRS_ST))
            cp = split.get((end, ptype, cur["filed"], _IFRS_CPLT))
            if st and cp and not _same_figure(st["value"], cp["value"]):
                best[key] = cur = {**cur, "value": st["value"] + cp["value"],
                                   "tag": f"{_IFRS_ST}+{_IFRS_CPLT}"}
        nc = best.get(("debt_noncurrent", end, ptype))
        if (nc and cur["value"] and cur["tag"].split("+")[0] in _IFRS_CURRENT
                and nc["tag"] in _IFRS_NONCURRENT and _same_figure(cur["value"], nc["value"])):
            del best[key]


#: The debt note's interest figure, which a same-filing net figure may raise.
_DEBT_NOTE_INTEREST = "InterestExpenseDebt"
#: How far above the debt note's figure the net one may be and still be read
#: as interest. CoreWeave's runs to 1.26x; beyond 1.5x the net line carries
#: something else (a zero or mis-scaled note figure, other financing items):
#: unbounded, the rule moved 70 filers, up to 31,000x; bounded, 51 (219 periods), within 1.5x.
_NET_INTEREST_MAX_RATIO = 1.5


def _net_interest_over_the_debt_note(best: dict[tuple, dict], net_rows: list[dict]) -> None:
    """The income statement's net interest expense replaces a smaller figure
    from the debt note.

    CoreWeave's income statement carries "Interest expense, net"
    (InterestIncomeExpenseNonoperatingNet, $640M in June 2026) and no gross
    line; the only gross tag it files is the debt note's InterestExpenseDebt
    ($558M), which leaves out finance-lease and financing-obligation interest.
    Net of interest income, the net figure is a floor under the true expense:
    where, as an expense, it exceeds the debt note's figure from the same
    filing (by up to `_NET_INTEREST_MAX_RATIO`), the note's figure is short by
    at least that much. Never where the
    filer's interest line is gross (InterestExpense, InterestExpenseNonoperating
    rank first and stand), never on its own, never as net interest income.
    """
    net = {(r["period_end"], r["period_type"], r["filed"]): r for r in net_rows
           if r["field"] == "interest_expense"}
    for key in [k for k in best if k[0] == "interest_expense"]:
        cur = best[key]
        if not cur["tag"].startswith(_DEBT_NOTE_INTEREST):
            continue
        n = net.get((key[1], key[2], cur["filed"]))
        if (n is not None and cur["value"] > 0
                and cur["value"] < -n["value"] <= _NET_INTEREST_MAX_RATIO * cur["value"]):
            best[key] = {**n, "value": -n["value"], "period_type": key[2]}


#: A filing is judged on at least this many money facts it shares with other
#: filings (comparatives, mostly).
_FILING_SCALE_MIN_SHARED = 4
#: ... and is mis-scaled when its median ratio to the other filings is within
#: this of a power of a thousand, and so are at least `_FILING_SCALE_SHARE` of
#: its shared facts within `_FILING_SCALE_SPREAD`.
_FILING_SCALE_MEDIAN_TOLERANCE = 0.10
_FILING_SCALE_SPREAD = 0.25
_FILING_SCALE_SHARE = 0.6


def _money_unit(unit: str) -> bool:
    return "/" not in unit and unit not in ("shares", "pure")


def _misscaled_filings(facts: dict) -> dict[str, float]:
    """Filings whose money facts sit a power of a thousand from the same facts
    in the company's other filings, as {accession: scale}.

    SMID's Q2 2025 10-Q tags its statements without their "in thousands":
    81,176 of total assets between quarters of $74.7M and $85.4M, and every
    ratio on that quarter was off by as much. Its comparatives give it away: the December
    balance sheet the 10-K files at $74.7M it files at 74,700, and 92 of the
    128 facts it shares with other filings sit a thousand times below theirs.

    A filing that merely shares facts with a broken one looks broken from that
    side too, so each suspect is judged again without the other suspects.
    """
    by_key: dict[tuple, dict[str, float]] = defaultdict(dict)
    for ns_name, ns in facts.items():
        if ns_name == "dei":
            continue
        for tag, d in ns.items():
            for unit, pts in d.get("units", {}).items():
                if not _money_unit(unit):
                    continue
                for p in pts:
                    if p.get("val") and p.get("accn"):
                        key = (ns_name, tag, unit, p.get("start"), p.get("end"))
                        by_key[key][p["accn"]] = p["val"]

    def scale_of(accn: str, exclude: set[str]) -> float | None:
        ratios = []
        for vals in by_key.values():
            if accn not in vals:
                continue
            others = [v for a, v in vals.items() if a != accn and a not in exclude]
            if others:
                ratios.append(vals[accn] / sorted(others)[len(others) // 2])
        if len(ratios) < _FILING_SCALE_MIN_SHARED:
            return None
        ratios = [abs(r) for r in ratios if r]
        median = sorted(ratios)[len(ratios) // 2]
        for power in (-2, -1, 1, 2):
            scale = 1000.0 ** power
            if abs(median / scale - 1) <= _FILING_SCALE_MEDIAN_TOLERANCE:
                near = sum(1 for r in ratios if abs(r / scale - 1) <= _FILING_SCALE_SPREAD)
                return scale if near >= _FILING_SCALE_SHARE * len(ratios) else None
        return None

    accns = {a for vals in by_key.values() for a in vals}
    suspects = {a for a in accns if scale_of(a, set())}
    return {a: sc for a in sorted(suspects) if (sc := scale_of(a, suspects - {a}))}


def _rescale_filings(facts: dict, scales: dict[str, float]) -> dict:
    """`facts` with the money facts of each filing in `scales` divided by its
    scale, each marked with the correction (`rescale_note`)."""
    if not scales:
        return facts
    out: dict = {}
    for ns_name, ns in facts.items():
        if ns_name == "dei":
            out[ns_name] = ns
            continue
        out[ns_name] = {}
        for tag, d in ns.items():
            units = {}
            for unit, pts in d.get("units", {}).items():
                if _money_unit(unit):
                    pts = [{**p, "val": p["val"] / scales[p["accn"]],
                            "rescale_note": f"filing rescaled {_factor(1 / scales[p['accn']])}"}
                           if p.get("accn") in scales and p.get("val") is not None else p
                           for p in pts]
                units[unit] = pts
            out[ns_name][tag] = {**d, "units": units}
    return out


def _factor(scale: float) -> str:
    """x1000 for a value multiplied a thousand times, /1000 for one divided."""
    return f"x{scale:g}" if scale > 1 else f"/{1 / scale:g}"


#: Two filings' figures for one fact this close to a power of a thousand apart
#: are one figure at two scales.
_FACT_SCALE_TOLERANCE = 0.05


def _duration_days(p: dict) -> int | None:
    try:
        return (date.fromisoformat(p["end"]) - date.fromisoformat(p["start"])).days
    except (KeyError, TypeError, ValueError):
        return None


def _power_apart(a: float, b: float) -> int:
    """The power of a thousand `a` sits from `b`, within the fact tolerance;
    0 when none does (or they agree)."""
    if not a or not b or (a > 0) != (b > 0):
        return 0
    power = round(math.log10(a / b) / 3)
    if power and abs(a / b / 1000.0 ** power - 1) <= _FACT_SCALE_TOLERANCE:
        return power
    return 0


def _money_series(facts: dict):
    """Each money fact list as (namespace, tag, unit, points), dei aside."""
    for ns_name, ns in facts.items():
        if ns_name == "dei":
            continue
        for tag, d in ns.items():
            for unit, pts in d.get("units", {}).items():
                if _money_unit(unit):
                    yield ns_name, tag, unit, pts


def _with_points(facts: dict, replaced: dict[tuple, list[dict]]) -> dict:
    """`facts` with the point lists in `replaced` (keyed (ns, tag, unit))."""
    if not replaced:
        return facts
    out = {ns_name: dict(ns) for ns_name, ns in facts.items()}
    for (ns_name, tag, unit), pts in replaced.items():
        d = out[ns_name][tag]
        out[ns_name][tag] = {**d, "units": {**d["units"], unit: pts}}
    return out


def _facts_against_other_filings(facts: dict) -> dict:
    """One fact filed at two scales by two filings is put on the scale of the
    tag's other periods.

    Ultragenyx's Q1 2026 10-Q repeats Q1 2025 stock pay as 40,000 where the
    2025 10-Q filed $39.9M; the later filing wins a period, and the quarter
    read $40K between quarters of $40.1M and $39.0M. Which scale is right is
    whichever the tag's other periods of the same length keep: at least two of
    them, the right one within 10x of their median and the wrong one 100x
    from it.
    """
    replaced: dict[tuple, list[dict]] = {}
    for ns_name, tag, unit, pts in _money_series(facts):
        spans: dict[tuple, list[int]] = defaultdict(list)
        for i, p in enumerate(pts):
            if p.get("val"):
                spans[(p.get("start"), p.get("end"))].append(i)
        new = None
        for span, idx in spans.items():
            vals = {pts[i]["val"] for i in idx}
            if len(vals) < 2:
                continue
            hi, lo = max(vals, key=abs), min(vals, key=abs)
            power = _power_apart(hi, lo)
            if not power or any(not (_power_apart(v, lo) in (0, power)) for v in vals):
                continue
            days = _duration_days(pts[idx[0]])
            others = sorted(abs(p["val"]) for p in pts
                            if p.get("val") and (p.get("start"), p.get("end")) != span
                            and (days is None) == (_duration_days(p) is None)
                            and (days is None or abs(_duration_days(p) - days) <= 20))
            if len(others) < 2:
                continue
            ref = others[len(others) // 2]
            near_hi, near_lo = abs(math.log10(abs(hi) / ref)), abs(math.log10(abs(lo) / ref))
            right, wrong = (hi, lo) if near_hi < near_lo else (lo, hi)
            if min(near_hi, near_lo) > 1 or max(near_hi, near_lo) < 2:
                continue
            new = new or list(pts)
            for i in idx:
                if _power_apart(pts[i]["val"], right):
                    scale = 1000.0 ** -_power_apart(pts[i]["val"], right)
                    new[i] = {**pts[i], "val": pts[i]["val"] * scale,
                              "rescale_note": f"rescaled {_factor(scale)} to its other filings"}
        if new:
            replaced[(ns_name, tag, unit)] = new
    return _with_points(facts, replaced)


def _without_mistyped_starts(facts: dict) -> dict:
    """`facts` without the quarters a 10-Q dated from the wrong day, which made
    years of them.

    NMTC's February 2021 10-Q dates its December 2019 quarter from 10 January
    2019, not 1 October: the quarter's -$4.6M loss read as the year's, and the
    quarter differenced out of it as a $0.8M profit.

    The same figure for the quarter and for the year is no proof: a charge
    taken once is both. It is one where the company also filed something for
    another quarter of that year, and no 10-K files the year at that figure.
    With one line proven, the period's other lines that repeat their quarter go
    too, unless some line of it differs: then the period is real, and only the
    proven line goes. Dropped, not redated: the quarter is filed already.

    10-Qs only. A 10-K's year dated as its last quarter is left to
    `_year_or_part_tagged_as_the_fourth_quarter`, which works the quarter out;
    dropping the figure here let a lesser one in its place (TKO's 2023).
    """
    proven: set[tuple[str, str, str]] = set()
    real: set[tuple[str, str, str]] = set()
    repeats: list[tuple[tuple, tuple[str, str, str], int, bool]] = []
    for ns_name, ns in facts.items():
        if ns_name == "dei":
            continue
        for tag, d in ns.items():
            for unit, pts in d.get("units", {}).items():
                quarters: dict[str, set] = defaultdict(set)
                annual: set[tuple] = set()
                years = []
                for i, p in enumerate(pts):
                    days = _duration_days(p)
                    if days is None or _after_filing(p):
                        continue
                    if 80 <= days <= 100:
                        quarters[p["end"]].add(p["val"])
                    elif 300 <= days <= 400:
                        form = str(p.get("form", ""))
                        if form.startswith("10-K"):
                            annual.add((p["start"], p["end"], p["val"]))
                        elif form.startswith("10-Q"):
                            years.append((i, p))
                for i, p in years:
                    end, val = p["end"], p["val"]
                    if not val or end not in quarters:
                        continue
                    period = (p.get("accn") or "", p["start"], end)
                    if val not in quarters[end]:
                        real.add(period)
                        continue
                    if (p["start"], end, val) in annual:
                        continue
                    other = _money_unit(unit) and any(
                        60 <= _days_between(e, end) <= 300 and vals - {0}
                        for e, vals in quarters.items())
                    if other:
                        proven.add(period)
                    repeats.append(((ns_name, tag, unit), period, i, bool(other)))
    drop: dict[tuple, set[int]] = defaultdict(set)
    for key, period, i, other in repeats:
        if other or (period in proven and period not in real):
            drop[key].add(i)
    return _with_points(facts, {
        (ns, tag, unit): [p for i, p in enumerate(facts[ns][tag]["units"][unit]) if i not in idx]
        for (ns, tag, unit), idx in drop.items()})


def _years_dated_as_the_last_quarter(facts: dict) -> dict:
    """`facts` with a year a 10-K dated as its last quarter made that quarter.

    Kinder Morgan's 10-K files 2012's $1,427M of interest for the year and for
    October to December, beside nine months of $1,013M: the quarter is $414M.
    `_year_or_part_tagged_as_the_fourth_quarter` puts right a finished line
    with all three quarters before it; here, on the tag, a part of a sum is
    reached too (General Dynamics' amortization within its D&A).

    The nine months are the tag's own from the same start, or its three
    quarters, as known when the 10-K was filed: a later recast is on another
    basis than its year. Replaced, not dropped: without it a lesser tag's
    figure took the quarter (TKO's 2023). Marked `was_year`, so that the year
    and quarters served in the end settle it where they are all there. Money
    only, as `_ytd_to_quarters`.

    Left alone where the nine months are nothing (the year was all in its last
    quarter), and where the figure may be the quarter's own, dated as the year:
    not above the nine months with one 10-K to vouch for it, or no more than
    a quarter like the three before. And where the nine months are many times
    the year: the two are then of different companies (Symbotic's 2022).
    """
    replaced: dict[tuple, list[dict]] = {}
    for ns_name, ns in facts.items():
        if ns_name == "dei":
            continue
        for tag, d in ns.items():
            for unit, pts in d.get("units", {}).items():
                if not _money_unit(unit):
                    continue
                years: dict[tuple, str] = {}
                vouchers: dict[tuple, set] = defaultdict(set)
                suspects = []
                spans = [(p, _duration_days(p)) for p in pts]
                for p, days in spans:
                    if days and 340 <= days <= 380 and str(p.get("form", "")).startswith("10-K"):
                        years[(p["end"], p["val"])] = p["start"]
                        vouchers[(p["end"], p["val"])].add(p.get("accn"))
                if not years:
                    continue
                for i, (p, days) in enumerate(spans):
                    if (days and 75 <= days <= 125 and p["val"]
                            and str(p.get("form", "")).startswith("10-K")):
                        start = years.get((p["end"], p["val"]))
                        if start:
                            suspects.append((i, p, start))
                fixed = {}
                for i, p, start in suspects:
                    nine = _nine_months_before(spans, start, p["start"], p.get("filed") or "")
                    if not nine:
                        continue
                    year = p["val"]
                    above = year / nine >= 1
                    if not above and len(vouchers[(p["end"], year)]) < 2:
                        continue
                    if _IN_LINE[0] <= year * 3 / nine <= _IN_LINE[1] or abs(year) < 0.2 * abs(nine):
                        continue
                    fixed[i] = {**p, "val": year - nine, "was_year": year,
                                "rescale_note": "the year's figure less its nine months"}
                if fixed:
                    replaced[(ns_name, tag, unit)] = [fixed.get(i, p) for i, p in enumerate(pts)]
    return _with_points(facts, replaced)


def _nine_months_before(spans: list[tuple[dict, int | None]], start: str, end: str,
                        filed: str) -> float | None:
    """What a tag filed from `start` up to the last quarter's start at `end`,
    in one figure or three quarters, as last known at `filed`.

    The one figure may end up to a month after `end`: TKO dates 2023's loss
    from its merger on 12 September, and its nine months run to the 30th."""
    whole: dict | None = None
    quarters: dict[str, dict] = {}
    for p, days in spans:
        if not days or (p.get("filed") or "") > filed:
            continue
        if (240 <= days <= 300 and abs(_days_between(p["start"], start)) <= 7
                and -7 <= _days_between(end, p["end"]) <= 35):
            if whole is None or (p.get("filed") or "") >= (whole.get("filed") or ""):
                whole = p
        elif (75 <= days <= 125 and _days_between(start, p["start"]) >= -7
                and _days_between(p["end"], end) >= -7):
            prior = quarters.get(p["end"])
            if prior is None or (p.get("filed") or "") >= (prior.get("filed") or ""):
                quarters[p["end"]] = p
    if whole is not None:
        return whole["val"]
    if len(quarters) != 3:
        return None
    three = [quarters[e] for e in sorted(quarters)]
    if any(abs(_days_between(a["end"], b["start"])) > 7 for a, b in zip(three, three[1:], strict=False)):
        return None
    return sum(p["val"] for p in three)


def _note_rescales(rows: list[dict]) -> list[dict]:
    """Move each point's `rescale_note` into its row's tag, where every
    correction is recorded, once nothing reads the tag by name any more."""
    out = []
    for r in rows:
        note = r.get("rescale_note")
        if note:
            r = {k: v for k, v in r.items() if k != "rescale_note"}
            r["tag"] = f"{r.get('tag', '')} ({note})"
        out.append(r)
    return out


def standardize_company(cf: dict, gmap: list[dict] | None = None, fx=None) -> list[dict]:
    gmap = gmap or load_map()
    cik = cf.get("cik", 0)
    facts = cf.get("facts", {})
    facts = _rescale_filings(facts, _misscaled_filings(facts))
    facts = _facts_against_other_filings(facts)
    facts = _without_mistyped_starts(facts)
    facts = _years_dated_as_the_last_quarter(facts)
    usgaap, dei = facts.get("us-gaap", {}), facts.get("dei", {})
    ifrs = facts.get("ifrs-full", {})

    raw: list[dict] = []
    derived_rows: list[dict] = []
    report_ends = _report_ends(facts)
    #: The spans a sale recast on one side only, for the whole income statement.
    sales = next((f for f in gmap if f["field"] == "revenue"), {})
    recast: set[tuple[str, str]] = set()
    for src, tags in ((usgaap, sales.get("tags", [])), (ifrs, sales.get("ifrs_tags") or [])):
        for tag in tags:
            for pts in _by_currency(_points_any_currency(src, tag, "USD", fx)).values():
                recast |= _recast_one_sided(pts)
    #: Fields whose `components` are an accounting identity rather than a
    #: decomposition, and so must be checked against the filer's own reported
    #: values before being trusted. Declared in the registry, not inferred.
    verify_fields = {f["field"] for f in gmap if f.get("components_verify")}
    for field in gmap:
        source = dei if field.get("taxonomy") == "dei" else usgaap
        unit_key = _UNIT_KEY.get(field.get("unit", "currency"), "USD")

        # Union data points across ALL fallback tags (a filer may switch tags
        # mid-history, leaving the old tag with stale data). The PIT dedupe below
        # then picks the best value per period across tags.
        collected: list[tuple[str, int, dict, str]] = []
        for rank, tag in enumerate(field["tags"]):
            collected += [(tag, rank, p, ccy)
                          for p, ccy in _points_any_currency(source, tag, unit_key, fx)]

        # A field's `fallback_tags` fill only periods its own tags leave empty
        # (debt_issued's generic tag; see facts.yaml). A balance is covered by
        # any date of its own tags within the same period: a later 10-Q's
        # comparative carries another fp, and read by (end, fp) an unqualified
        # $1.0M receivable replaced a $55.3M current one; Rockwell Medical
        # dates its year-end 01-01 under the fallback tag and 12-31 under its
        # own, which moved the whole balance sheet onto the new date.
        if field.get("fallback_tags"):
            balance = field.get("statement") == "balance"
            covered = {_span_key(p) for _t, _r, p, _c in collected}
            own_ends = {p.get("end", "") for _t, _r, p, _c in collected}

            def _empty(p: dict, balance=balance, covered=covered, own_ends=own_ends) -> bool:
                if not balance:
                    return _span_key(p) not in covered
                return all(abs(_days_between(e, p.get("end", ""))) > _SAME_PERIOD_DAYS
                           for e in own_ends)
            for offset, tag in enumerate(field["fallback_tags"]):
                collected += [(tag, len(field["tags"]) + offset, p, ccy)
                              for p, ccy in _points_any_currency(source, tag, unit_key, fx)
                              if _empty(p)]

        # Foreign private issuers file under `ifrs-full`, not `us-gaap`, and
        # reading only the latter left 423 companies with no financials at all —
        # Novartis, GSK, RELX, America Movil, Kinross, and Cameco, whose watchlist
        # page showed no revenue in any period rather than an error.
        #
        # IFRS tags rank after the US ones so a dual filer's us-gaap figures still
        # lead; where the field selects by value the two simply compete.
        for offset, tag in enumerate(field.get("ifrs_tags") or []):
            collected += [(tag, len(field["tags"]) + offset, p, ccy)
                          for p, ccy in _points_any_currency(ifrs, tag, unit_key, fx)]

        # A period that ends after the filing that reports it is a schedule,
        # not a result: CleanSpark tagged its future amortization of
        # intangibles as AmortizationOfIntangibleAssets for fiscal 2026-2028,
        # and a -$1.8M "quarter" ending September 2026 put its trailing D&A at
        # $331M against the $442M its four filed quarters sum to. The cover
        # count (dei) is exempt: some filers date it a few days ahead.
        if field.get("taxonomy") != "dei":
            collected = [c for c in collected if not _after_filing(c[2])]

        # Components fill GAPS, not just total absence.
        #
        # This used to run only when no tag matched at all, which missed the
        # case that actually bites: a filer that reports a field in its 10-K but
        # uses a custom extension tag in its 10-Qs. SEC companyfacts omits
        # custom tags entirely, so CleanSpark had annual revenue and ten
        # quarters of nothing — and every margin, multiple and valuation built
        # on revenue was silently wrong for two years.
        #
        # Derived points are marked and applied only where the filer reported
        # nothing, never in place of a real tag. A reported number is the
        # company's own statement; an identity is our inference, and inference
        # must not overwrite testimony even when it arrives in a later filing.
        derived: list[dict] = []
        if field.get("components"):
            derived = _component_sum(source, field["components"], unit_key,
                                     field.get("components_mode", "all"),
                                     field.get("components_subsumed"),
                                     field.get("components_successors"))

        if not collected and not derived:
            continue

        # Discrete quarters differenced out of each tag's cumulative series.
        # Only for flow statements: a balance-sheet fact is an instant with no
        # duration to difference, and an income-statement figure is already
        # reported per quarter by most filers.
        #
        # Each currency's series on its own, in that currency; the quarter is
        # translated below at its own rate, like one the filer tagged. Only
        # USD series used to be read, so a filer of 10-Qs in its home currency
        # (Enbridge, CAD) had its first quarter and its year and no trailing
        # cash flow.
        ytd: list[tuple[str, int, dict, str]] = []
        absolute = field.get("sign") == "abs"
        # Income statements too: a 10-Q's income statement carries the
        # year-to-date column beside the quarter, and a 10-K only the year, so
        # the fourth quarter exists nowhere but as FY - 9M. Without it 69% of
        # recent fiscal years had no Q4 (4,319 companies), and every quarterly
        # chart had a hole every fourth bar. Money only, as below.
        if field.get("statement") in ("income", "cashflow") and field.get("unit") == "currency":
            per_tag: dict[tuple[str, int, str], list[dict]] = {}
            for tag, rank, pt_, ccy in collected:
                per_tag.setdefault((tag, rank, ccy), []).append(pt_)
            if absolute:
                per_tag = {k: _one_sign(pts) for k, pts in per_tag.items()}
            for (tag, rank, ccy), pts in per_tag.items():
                other_keys = [k for k in per_tag if k != (tag, rank, ccy) and k[2] == ccy]
                lent = _predecessors_across_a_tag_switch(
                    pts, [per_tag[k] for k in other_keys],
                    frozenset(i for i, k in enumerate(other_keys) if _continuing_twins(tag, k[0])))
                as_filed = recast if field.get("statement") == "income" else frozenset()
                ytd += [(tag, rank, d, ccy) for d in _ytd_to_quarters(pts + lent, as_filed)
                        if not d.get("lent") and _subtracts(ccy, d)]
        # Money only: a per-share figure or a weighted share count does not
        # add across quarters, and H1 - Q2 of either is not a first quarter
        # (SpaceX's came out at -985 million shares).
        if field.get("statement") in ("income", "cashflow") and field.get("unit") == "currency":
            per_tag_h: dict[tuple[str, int, str], list[dict]] = {}
            for tag, rank, pt_, ccy in collected:
                per_tag_h.setdefault((tag, rank, ccy), []).append(pt_)
            for (tag, rank, ccy), pts in per_tag_h.items():
                ytd += [(tag, rank, d, ccy)
                        for d in _first_quarter_from_half(_one_sign(pts) if absolute else pts)
                        if _subtracts(ccy, d)]
            # The filer's own dollars stand over its home currency for a
            # quarter too, as in `_points_any_currency`: a company that moves
            # to USD files its earlier periods again.
            in_usd = {(tag, d["end"]) for tag, _r, d, ccy in ytd if ccy == "USD"}
            in_usd |= {(tag, p.get("end")) for tag, _r, p, ccy in collected
                       if ccy == "USD" and p.get("start") and _duration_ok(p, "quarterly")}
            ytd = [y for y in ytd if y[3] == "USD" or (y[0], y[2]["end"]) not in in_usd]

        label = "+".join(field.get("components") or [])
        # Only where the field's own points carry durations: then an instant
        # is a note's figure, not the filer's way of tagging the flow.
        flow_money = (field.get("statement") in ("income", "cashflow")
                      and field.get("unit", "currency") == "currency"
                      and any(c[2].get("start") for c in collected))
        for tag, rank, p, ccy, is_derived in (
            [(t, r, pt_, c, False) for t, r, pt_, c in collected]
            + [(label, len(field["tags"]), d, "USD", True) for d in derived]
            + [(t, r, d, c, "ytd") for t, r, d, c in ytd]
        ):
            pt = _period_type(p.get("fp"), p)
            if pt is None or "end" not in p:
                continue
            if field.get("taxonomy") != "dei" and _after_filing(p):
                continue
            misdated = (field["field"] in _PER_SHARE_FIELDS
                        and _an_earlier_quarter(p, tag, report_ends))
            # A flow has a start. IREN's fiscal 2025 10-K tagged two purchase
            # amounts in its notes as instants (capex of $411.4M "at" 2 January
            # 2025), which became years of their own.
            if is_derived is False and flow_money and not p.get("start"):
                continue
            if not _duration_ok(p, pt):  # drop YTD/partial durations for flows
                continue
            if absolute and is_derived == "ytd":
                # Differenced as filed, then read in the filer's own sign, the
                # sign of the cumulative figure it came out of. Positive is a
                # quarter; negative is a series that does not difference (a
                # half-year below its first quarter), which the guard for
                # fields that cannot be negative drops. Making it positive
                # passed a bogus quarter; making the cumulative figures positive
                # first broke a real negative quarter (Hasbro's Q1 2024 stock
                # compensation, -$5.0M, made its Q2 $9.8M instead of $19.8M).
                val = p["val"] if p.get("cum", p["val"]) >= 0 else -p["val"]
            else:
                val = abs(p["val"]) if absolute else p["val"]
            # Translate before anything downstream sees it, so `value` is USD
            # everywhere and no consumer has to know a currency column exists.
            # A flow carries `start` and takes the period average; an instant
            # takes the closing rate. See transform/fx.py.
            if ccy != "USD":
                conv = fx.to_usd(val, ccy, p["end"], p.get("start")) if fx else None
                if conv is None:
                    continue          # uncoverable: absent beats wrong-currency
                val = conv[0]
            (derived_rows if is_derived else raw).append({
                "cik": cik,
                "field": field["field"],
                "statement": field.get("statement", "income"),
                "period_end": p["end"],
                "period_type": pt,
                "fy": p.get("fy"),
                "fp": p.get("fp"),
                "filed": p.get("filed", ""),
                **({"known": p["known"]} if p.get("known") else {}),
                "value": float(val),
                "tag": tag,
                # Position in the field's fallback list. Carried through so the
                # dedupe can prefer the tag the map ranks first.
                "tag_rank": rank,
                **({"misdated": report_ends[0][p["accn"]]} if misdated else {}),
                # Differenced from the filer's own cumulative figures: arithmetic
                # on reported numbers, not an accounting identity to verify.
                **({"arithmetic": True} if is_derived == "ytd" else {}),
                **({"of_year": True} if p.get("of_year") else {}),
                # Summed from the filing's per-kind debt lines (filing_xbrl.debt_by_type).
                **({"by_type": True} if p.get("by_type") else {}),
                **({"parts": p["parts"]} if is_derived is True and p.get("parts") else {}),
                **({"was_year": abs(p["was_year"]) if absolute else p["was_year"]}
                   if p.get("was_year") and is_derived is False and ccy == "USD" else
                   {"was_year": True} if p.get("was_year") and is_derived != "ytd" else {}),
                **({"rescale_note": p["rescale_note"]} if p.get("rescale_note") else {}),
            })

    # A mis-dated figure (`_an_earlier_quarter`) never replaces one another
    # filing gives that period; alone, it is all there is.
    filed_elsewhere = {(r["field"], r["period_end"], r["period_type"])
                       for r in raw if not r.get("misdated")}
    # Where its own period is filed elsewhere, it is the quarter its filing
    # reports, if that quarter has no figure of its own: CleanSpark's June 2026
    # 10-Q dated April-June's 268.4M shares and -$0.89 a share January-March,
    # where March's own 10-Q filed 267.8M, and June had no share count.
    # Only onto a quarter the filer reports: a filing's latest period can be a
    # subsequent event's (a 2026-10-21 span in a June 10-Q).
    quarters = {r["period_end"] for r in raw if r["field"] in ("net_income", "revenue")
                and r["period_type"] == "quarterly" and not r.get("misdated")}
    for r in raw:
        if (r.get("misdated") and r["misdated"] in quarters
                and (r["field"], r["period_end"], r["period_type"]) in filed_elsewhere
                and (r["field"], r["misdated"], r["period_type"]) not in filed_elsewhere):
            r["period_end"] = r["misdated"]
    raw = [r for r in raw if not (
        r.get("misdated") and r["period_end"] != r["misdated"]
        and (r["field"], r["period_end"], r["period_type"]) in filed_elsewhere)]
    raw = _from_balance_sheets(raw)
    raw = _onto_the_split_basis(raw, cf, gmap)
    raw = [r for r in raw if not (r["tag"] in _BANK_DEBT_TAGS and r["value"] <= 0)]

    # PIT dedupe: keep the latest-filed value per (field, period_end, period_type),
    # and among facts from the SAME filing prefer the tag the map ranks first.
    #
    # Sorting on `filed` alone left the winner to sort stability, which meant the
    # LAST tag in the fallback list won — the exact inverse of the priority the
    # map declares. NVE Corporation files both `Revenues` (11,034,057) and
    # `RevenueFromContractWithCustomerIncludingAssessedTax` (299,322, one revenue
    # stream) in the same 10-Q; the fallback won, and a 19%-margin business was
    # served at a 2996% gross margin.
    #
    # `-tag_rank` puts the highest-priority tag LAST within a filing, so the
    # assignment below leaves it in place. Later filings still supersede earlier
    # ones, which is what makes this point-in-time.
    # A field may instead declare `select: max`, which ranks by VALUE within a
    # filing rather than by tag position. Revenue is the case it exists for.
    #
    # Every tag in revenue's fallback list means the same thing — total revenue —
    # and the failure mode in both directions is a filer putting ONE stream under
    # one of them. MARA reports `Revenues` of $907.1M for 2025 alongside
    # `RevenueFromContractWithCustomerExcludingAssessedTax` of $58.7M, because
    # bitcoin block rewards are not contracts with customers under ASC 606; rank
    # order took the $58.7M and served a $907M miner as a $59M one. The same
    # shape hits REITs, utilities and insurers, whose revenue is largely rents,
    # regulated tariffs and premiums: Rexford Industrial reported $589K against a
    # real $1.0B, LifeStance $1.4M against $667M. 410 filers were affected.
    #
    # Reordering the list would only move the damage: 128 filers have the ASC 606
    # tag LARGER because it is `Revenues` that holds their partial figure
    # (Peoples Bancorp: $61.4M against $197K). Taking the larger is right in both
    # directions, and strictly improves on rank order — where rank already picks
    # the bigger value nothing changes at all.
    #
    # It is not a licence to take the biggest number on the page: the candidates
    # are fixed by the registry, and all of them are total-revenue concepts.
    # A field's `net_floor` tag stays out of the ranking: it only ever raises a
    # footnote figure (`_net_interest_over_the_debt_note`).
    floors = {(f["field"], f["net_floor"]) for f in gmap if f.get("net_floor")}
    net_rows = [r for r in raw + derived_rows if (r["field"], r["tag"]) in floors]
    if net_rows:
        raw = [r for r in raw if (r["field"], r["tag"]) not in floors]
        derived_rows = [r for r in derived_rows if (r["field"], r["tag"]) not in floors]
    max_select = {f["field"] for f in gmap if f.get("select") == "max"}
    # A field's `prefer` tags beat every other tag in the same filing, whatever
    # `select` says: they name the exact concept, where the value rule is there
    # to choose among approximations of it.
    preferred = {(f["field"], t) for f in gmap for t in f.get("prefer") or []}

    # A `near_max` tag within its margin of a filing's largest candidate wins
    # that filing's period (see revenue in metrics/registry/facts.yaml).
    leads = _near_max_leads(raw, {f["field"]: f["near_max"] for f in gmap
                                  if f.get("near_max") and f["field"] in max_select}, derived_rows)

    def _rank(r: dict) -> tuple:
        within = r["value"] if r["field"] in max_select else -r["tag_rank"]
        # On an equal value a bank debt component ranks behind any other tag:
        # First Bancorp's $200M of LongTermDebt is its debt, the $200M of FHLB
        # advances one part of it.
        return ((r["field"], r["tag"]) in preferred, id(r) in leads, within,
                r["tag"] not in _DEBT_COMPONENTS)

    best: dict[tuple, dict] = {}
    for r in sorted(raw, key=lambda x: (x["filed"], _rank(x))):
        best[(r["field"], r["period_end"], r["period_type"])] = r
    _reconcile_ifrs_debt(best, raw)

    _prefer_primary_tag_quarters(best, raw, derived_rows, max_select)
    _prefer_primary_concept(best, raw, {f["field"]: set(f["primary_concept"])
                                        for f in gmap if f.get("primary_concept")})

    # Derived values go in last and only where nothing was reported, so a real
    # tag always wins regardless of which was filed later — and only for fields
    # where this filer's own filings prove the identity holds.
    # A quarter differenced from a real tag fills first: it is the filer's own
    # figure, where a component sum is a reconstruction. Once components could
    # reach every quarter, filing order alone let Sonic Foundry's $14K of
    # amortization replace its $271K of tagged D&A.
    #
    # Among differenced quarters for one period, the tag the fiscal year itself
    # is served from comes first, then the map's priority. Filing order alone
    # took whichever tag was filed first: GM's fourth quarter of 2022 came from
    # the ASC 606 tag ($39.8B) while its year and three quarters were total
    # `Revenues` ($156.7B), so Q4 read 7.6% low and the quarters did not add up
    # to the year — 340 companies' revenue and 709 companies' net income
    # (`ProfitLoss`, with minority interests, beside a parent-only year).
    _lines_over_a_mistagged_total(best, [d for d in derived_rows if d["field"] not in verify_fields])
    _pretax_under_an_ebit_name(best, raw, usgaap)
    _pretax_that_is_net_income(best, usgaap)
    _tax_signed_by_its_statement(best)
    _zero_revenue_beside_its_cost(best)

    year_tag = {(f, pe): r["tag"] for (f, pe, pt), r in best.items() if pt == "annual"}
    validated = _validated_derived(best, derived_rows, verify_fields)
    for r in sorted(validated,
                    key=lambda x: (not x.get("arithmetic"),
                                   year_tag.get((x["field"], x["period_end"])) != x["tag"],
                                   # Out of the full year before any shorter
                                   # span: Rise Gold's 10-Q dated a comparative
                                   # quarter from February, and less the one
                                   # before it a loss of 144K read +284K.
                                   not x.get("of_year"),
                                   # As among reported figures (`_rank`): the
                                   # largest is total revenue. Not for the other
                                   # `select: max` fields: for debt issued and
                                   # repaid it was wrong too often (1 in 4).
                                   -x["value"] if x["field"] == "revenue" and x.get("arithmetic") else 0,
                                   x.get("tag_rank", 0), x["filed"])):
        if not _possible(r):
            continue
        best.setdefault((r["field"], r["period_end"], r["period_type"]), r)
    # Again for the quarters differenced from it.
    _pretax_under_an_ebit_name(best, raw, usgaap)
    _year_its_quarters_add_to(best, raw)
    _year_or_part_tagged_as_the_fourth_quarter(best)
    # After the quarters are differenced, so every quarter has its income.
    _income_to_common_on_scale(best)
    _eps_against_its_own_income(best, raw, cf=cf)
    _equity_statement_sbc_last(best, raw, validated)

    balance = {f["field"] for f in gmap if f.get("statement") == "balance"}
    _align_instants(best, balance,
                    {(r["period_end"], r["filed"]) for r in raw if r["field"] == "total_assets"})
    _bank_total_only_fills_in(best, raw)
    _components_yield_to_carried_debt(best, raw)
    _face_value_footnote_gives_way(best, raw)
    _other_debt_beside_an_instrument(best, raw)
    _instruments_beside_long_term_debt(best, raw)
    _total_less_its_current_part(best, raw)
    _cash_net_of_restricted(best, usgaap)
    _receivables_from_contract_assets(best, usgaap)

    # When each period's figure first became public. Every 10-Q and 10-K
    # repeats earlier periods as comparatives, so the winner above carries the
    # LAST filing date — a median 404 days after the period ended. The earliest
    # filing of any version is when the number was first known, which is what
    # a point-in-time read needs; the value stays the restated one.
    first: dict[tuple, str] = {}
    for r in raw + derived_rows:
        key = (r["field"], r["period_end"], r["period_type"])
        known = r.get("known") or r["filed"]
        if known and (key not in first or known < first[key]):
            first[key] = known
    # The fourth quarter where the year-to-date route found none: the year
    # less its three reported quarters (see `_fourth_quarters_from_quarters`).
    flows = {f["field"] for f in gmap
             if f.get("statement") in ("income", "cashflow") and f.get("unit") == "currency"}
    for key, r, fy_key in _fourth_quarters_from_quarters(best, flows):
        best[key] = r
        first[key] = first.get(fy_key) or r["filed"]
    # After the fourth quarters: one built from the year less its quarters
    # must not mix the net figure with the debt note's.
    _net_interest_over_the_debt_note(best, net_rows)
    for key, r, src_key in _other_income_beside_operating_interest(best):
        best[key] = r
        first[key] = first.get(src_key) or r["filed"]
    _drop_the_year_s_eps_from_its_last_quarter(best)
    for key, r, fy_key in _fourth_quarter_eps(best):
        best[key] = r
        first[key] = first.get(fy_key) or r["filed"]
    _parent_equity_from_total(best)
    for key, r, src_key in _liabilities_from_balance(best, raw):
        best[key] = r
        first[key] = first.get(src_key) or r["filed"]
    _gross_profit_of_a_single_step_statement(best, raw, usgaap)
    for key, r, src_keys in _cost_from_gross_profit(best):
        best[key] = r
        first[key] = max((first.get(k) or r["filed"]) for k in src_keys)
    _debt_within_liabilities(best)
    # A period's fiscal label is its own report's. companyfacts stamps each
    # value with the fy/fp of the filing it came from, so a comparative wore
    # the next year's label: Marvell's Q1 fiscal 2026 read fiscal 2027 Q1, its
    # fiscal year-end balance "Q2".
    label: dict[str, tuple] = {}
    for r in sorted(raw, key=lambda x: x["filed"]):
        if r.get("fy") is not None and r.get("fp"):
            label.setdefault(r["period_end"], (r["fy"], r["fp"]))
    for key, r in best.items():
        fy_fp = label.get(r["period_end"])
        if fy_fp:
            fy, fp = fy_fp
            if r["period_type"] == "quarterly" and (fp == "FY" or r.get("fp") == "Q4"):
                fp = "Q4"
            elif r["period_type"] == "annual":
                fp = "FY"
            r = {**r, "fy": fy, "fp": fp}
        best[key] = {**{k: v for k, v in r.items() if k not in ("known", "parts", "misdated", "of_year")},
                     "first_filed": first.get(key) or r["filed"]}

    dei_fields = {f["field"] for f in gmap if f.get("taxonomy") == "dei"}
    rows = _align_basic_scale(_rescale_share_counts(_rescale_cover_counts(list(best.values()))))
    # The EPS of a period whose count was just corrected, judged again against it.
    # Only where a count was brought to its neighbours against the period's
    # own EPS: an ordinary rescale agrees with the EPS by construction.
    moved = {(f, r["period_end"], r["period_type"]) for r in rows
             if r["field"] == "shares_diluted" and "to its neighbours)" in (r.get("tag") or "")
             for f in ("shares_diluted", "shares_basic")}
    if moved:
        final = {(r["field"], r["period_end"], r["period_type"]): r for r in rows}
        _eps_against_its_own_income(final, raw, rescaled=moved, cf=cf)
        rows = list(final.values())
    rows = _drop_cover_page_periods(rows, dei_fields)
    rows = _one_date_per_period(rows, dei_fields, _duration_ends(facts))
    rows = _options_tagged_as_convertible(rows, usgaap)
    rows = _continuing_eps_beside_discontinued(rows, usgaap)
    return sorted(_note_rescales(rows), key=lambda r: (r["field"], r["period_end"]))


#: The total EPS's fallback tags: per share of continuing operations only.
_CONTINUING_EPS_TAGS = ("IncomeLossFromContinuingOperationsPerBasicShare",
                        "IncomeLossFromContinuingOperationsPerDilutedShare")
_DISCONTINUED_TAGS = ("IncomeLossFromDiscontinuedOperationsNetOfTax",
                      "IncomeLossFromDiscontinuedOperationsNetOfTaxAttributableToReportingEntity",
                      "DiscontinuedOperationIncomeLossFromDiscontinuedOperationNetOfTax",
                      "IncomeLossFromDiscontinuedOperationsNetOfTaxPerBasicShare",
                      "IncomeLossFromDiscontinuedOperationsNetOfTaxPerDilutedShare")


def _continuing_eps_beside_discontinued(rows: list[dict], usgaap: dict) -> list[dict]:
    """Drop an EPS read from a continuing-operations tag where the period has
    discontinued operations: there it is not the company's EPS.

    54 filers tag EPS only per share of continuing operations (CleanSpark,
    Monster); without the fallback their EPS stopped when they last used the
    total tag (CleanSpark: March 2022). It equals the total EPS only when
    nothing was discontinued in the period.
    """
    discontinued = {(p.get("start"), p["end"]) for t in _DISCONTINUED_TAGS
                    for unit in (usgaap.get(t) or {}).get("units", {}).values()
                    for p in unit if p.get("val")}
    if not discontinued:
        return rows
    ends = {e for _, e in discontinued}
    return [r for r in rows
            if not (r["field"] in ("eps_basic", "eps_diluted")
                    and any(t in (r.get("tag") or "") for t in _CONTINUING_EPS_TAGS)
                    and r["period_end"] in ends)]


#: Periods whose "convertible" shares must be the whole dilution before a filer
#: with no convertible instrument is taken to tag its options there.
_WHOLE_DILUTION_PERIODS = 3


def _options_tagged_as_convertible(rows: list[dict], usgaap: dict) -> list[dict]:
    """Drop `shares_convertible` where it is the filer's options under the wrong tag.

    Monster files no convertible instrument, yet its
    IncrementalCommonSharesAttributableToConversionOfDebtSecurities equals its
    diluted less basic count in all 27 periods since 2020: the whole of its
    dilution, which is its options. The fair value takes these shares out of
    the diluted count as notes already in net debt, and so dropped Monster's
    dilution. Kept wherever any us-gaap tag names a convertible instrument
    (companyfacts carries no dimensions, so WEC Energy's notes show only in the
    count), or the count is ever less than the whole dilution.
    """
    if any("Convertible" in tag for tag in usgaap):
        return rows
    by: dict[tuple, dict[str, float]] = {}
    for r in rows:
        if r["field"] in ("shares_convertible", "shares_diluted", "shares_basic"):
            by.setdefault((r["period_end"], r["period_type"]), {})[r["field"]] = r["value"]
    whole = 0
    for v in by.values():
        c, d, b = v.get("shares_convertible"), v.get("shares_diluted"), v.get("shares_basic")
        if not c or c <= 0 or d is None or b is None:
            continue
        if abs(c - (d - b)) > 0.01 * max(d - b, 1.0):
            return rows
        whole += 1
    if whole < _WHOLE_DILUTION_PERIODS:
        return rows
    return [r for r in rows if r["field"] != "shares_convertible"]


#: Period ends closer than this are one period dated two ways.
_SAME_PERIOD_DAYS = 7


def _duration_ends(facts: dict) -> set[str]:
    """Every date a filer ends a reported duration on: the period ends it
    reports to. Not a cover date or a schedule dated after the filing."""
    ends: set[str] = set()
    for name, ns in facts.items():
        if name == "dei":
            continue
        for d in ns.values():
            for pts in d.get("units", {}).values():
                for p in pts:
                    if p.get("start") and not _after_filing(p):
                        ends.add(p.get("end", ""))
    return ends


def _one_date_per_period(rows: list[dict], dei_fields: set[str],
                         period_ends: set[str] | None = None) -> list[dict]:
    """One row for a period a field holds under two dates.

    Aehr's first quarter of fiscal 2024 ended 31 August 2023 in its 10-Q and
    30 August in the next year's comparative, once it moved to a 52/53-week
    calendar, and its revenue held both: two quarters of $20.6M a day apart,
    which every trailing-year window over them counted twice. Within one
    field and period type, ends under a week apart are one period: the
    latest filing's row stands, public from the earliest. Only within a
    field: across fields a 52/53-week filer's own dates and a calendar
    month-end are each the filer's, and moving them misaligns the rest.

    Where the earlier date is a period end the filer reports a duration to
    (`period_ends`) and the later one is not, the later is an opening
    balance or a subsequent event, no period at all: Thermo Fisher's
    retained earnings were 15,914M at 31 December 2017 and, after adopting
    ASC 606, 16,032M at 1 January 2018, and the later date won, so the year
    end lost its closing balance. The period end's row stands, and keeps its
    own first filing unless the other date held the same figure.
    """
    groups: dict[tuple, list[dict]] = defaultdict(list)
    others: list[dict] = []
    for r in rows:
        if r["field"] in dei_fields:
            others.append(r)
        else:
            groups[(r["field"], r["period_type"])].append(r)
    for rs in groups.values():
        rs.sort(key=lambda r: r["period_end"])
        kept: list[dict] = []
        for r in rs:
            prev = kept[-1] if kept else None
            if prev is None or _days_between(prev["period_end"], r["period_end"]) >= _SAME_PERIOD_DAYS:
                kept.append(r)
                continue
            ends = period_ends or set()
            if prev["period_end"] in ends and r["period_end"] not in ends:
                win = prev
                same = _same_figure(prev["value"], r["value"])
                first = min(prev["first_filed"], r["first_filed"]) if same else win["first_filed"]
            else:
                first = min(prev["first_filed"], r["first_filed"])
                win = r if r["filed"] >= prev["filed"] else prev
            kept[-1] = {**win, "first_filed": first}
        others.extend(kept)
    return others



#: Only the total: LongTermDebt counts there by value, which is where a
#: mis-scaled tag gets in. A line's own errors are older and judged elsewhere,
#: and here a broken liabilities total would cost real debt (Bluerock Homes'
#: $251M of notes beside $2.7M of "liabilities").
_DEBT_FIELDS = ("debt_total",)
#: A debt figure this many times the period's liabilities is a scale error.
_DEBT_OVER_LIABILITIES = 10


def _debt_within_liabilities(best: dict) -> None:
    """Drop a debt total ten times the period's total liabilities: a scale
    error in the filing. AXIM Biotechnologies tagged LongTermDebt at $4.0
    trillion beside $6M of liabilities, Contango Silver & Gold a thousand times
    its notes; taken by value (`select: max`), such a tag became the company's
    debt. Not merely above them: a utility's `Liabilities` can leave out the
    long-term debt it shows under capitalization (Tucson Electric's $2.5bn).
    """
    for key in [k for k in best if k[0] in _DEBT_FIELDS]:
        liab = best.get(("total_liabilities", key[1], key[2]))
        if liab and liab["value"] > 0 and best[key]["value"] > _DEBT_OVER_LIABILITIES * liab["value"]:
            del best[key]


def _lines_over_a_mistagged_total(best: dict, derived_rows: list[dict]) -> None:
    """Let the lines replace a total tag that holds only one of them.

    A component sum otherwise only fills gaps. But Marvell's FY2023 10-K tags
    its "other D&A" line, 304.9, as DepreciationAndAmortization as well, beside
    1,087.4 of intangibles amortization: the tag served D&A as 304.9 against
    1,392.3 on the statement. Where the tag's value IS one of two or more lines
    filed for the same period, and their sum is larger, it was not the total.
    """
    for d in derived_rows:
        parts = d.get("parts") or []
        key = (d["field"], d["period_end"], d["period_type"])
        cur = best.get(key)
        if (len(parts) < 2 or cur is None or cur.get("parts") is not None
                or cur.get("arithmetic") or cur["value"] <= 0):
            continue
        if (d["value"] > cur["value"] and not _same_figure(d["value"], cur["value"])
                and any(_same_figure(cur["value"], v) for v in parts)):
            best[key] = d


#: Fields that cannot be negative in any period: a derived fourth quarter below
#: zero means the year and its quarters do not describe the same periods.
_NON_NEGATIVE = frozenset({"revenue", "cost_of_revenue", "capex", "sbc", "dividends_paid",
                           "buybacks", "depreciation_amortization", "interest_expense",
                           # Stored as absolute values (`sign: abs`), so never negative.
                           "acquisitions", "capitalized_software", "debt_issued", "debt_repaid",
                           "preferred_dividends", "preferred_issued", "claims_incurred_net"})


#: Fields whose year is checked against its four quarters (see
#: `_year_its_quarters_add_to`).
_YEAR_FROM_QUARTERS = frozenset({"revenue"})


def _year_its_quarters_add_to(best: dict, raw: list[dict]) -> None:
    """Serve the year the same filing tags under another concept when that one,
    and not the first-ranked tag, is the sum of the year's four quarters.

    NetApp's FY2026 10-K tags its Hybrid Cloud segment's $6,237M as `Revenues`
    in the segment note, beside the statement's $6,925M under the ASC 606 tag.
    `Revenues` ranks first, so the segment was served as the year, $688M short
    of the four quarters. Only an alternative filed in the same report and
    agreeing with all four quarters replaces the year; four quarters that do
    not add to any tagged year leave it as it is."""
    for (fld, end_s, pt), cur in list(best.items()):
        if pt != "annual" or fld not in _YEAR_FROM_QUARTERS:
            continue
        try:
            end = date.fromisoformat(end_s)
        except ValueError:
            continue
        quarters = sorted(
            (date.fromisoformat(pe), r["value"]) for (f, pe, t), r in best.items()
            if f == fld and t == "quarterly" and _iso(pe)
            and -10 <= (end - date.fromisoformat(pe)).days <= 300)
        if len(quarters) != 4:
            continue
        gaps = [(b[0] - a[0]).days for a, b in zip(quarters, quarters[1:], strict=False)]
        if not all(60 <= g <= 120 for g in gaps):
            continue
        total = sum(v for _, v in quarters)
        if _same_figure(cur["value"], total):
            continue
        alt = [r for r in raw if r["field"] == fld and r["period_type"] == "annual"
               and r["period_end"] == end_s and r["filed"] == cur["filed"]
               and r["tag"] != cur["tag"] and _same_figure(r["value"], total)]
        if alt:
            best[(fld, end_s, pt)] = min(alt, key=lambda r: r.get("tag_rank", 0))


def _iso(s: str) -> bool:
    try:
        date.fromisoformat(s)
    except ValueError:
        return False
    return True


def _possible(row: dict) -> bool:
    """A negative quarter of a field that cannot be negative is a cumulative
    series that does not difference (Sentinel: -$143K of D&A) or a sum of parts
    on different bases (AppLovin's Q4 2023 revenue: -$488M), not a quarter."""
    return not (row["field"] in _NON_NEGATIVE and row["value"] < 0)


#: How far from the mean of a year's other three quarters a fourth quarter of
#: revenue may be and still pass for one of them.
_IN_LINE = (0.6, 1.6)


def _year_or_part_tagged_as_the_fourth_quarter(best: dict) -> None:
    """Replaces a tagged fourth quarter that the year contradicts with the year
    less its three quarters.

    A filer's own three-month fact beats a derived one, but some are dated
    wrong: Tractor Supply's 10-K puts the year's $1,096M of net income on the
    fourth quarter, L3Harris and NiSource the year's revenue. The year over
    again beside three quarters that are not nothing is no fourth quarter,
    whatever the field. And a revenue line far out of line with the other three,
    where the year less those is in line, is one part of the total: Teva's
    $1,500M under `Revenues` beside quarters of about $4,200M.
    """
    def in_line_with(value: float, three: list[float]) -> bool:
        return sum(three) > 0 and _IN_LINE[0] <= value * 3 / sum(three) <= _IN_LINE[1]

    # L3Harris's 10-K tags 2025's revenue with the fourth quarter's dates and
    # nothing with the year's: the figure is the year's, and is given to it.
    for (fld, end, pt), r in list(best.items()):
        if (fld == "revenue" and pt == "quarterly" and (fld, end, "annual") not in best
                and ("net_income", end, "annual") in best
                and (three := _three_quarters_before(best, fld, end))
                and in_line_with(r["value"] - sum(three), three) and not in_line_with(r["value"], three)):
            best[(fld, end, "annual")] = {**r, "period_type": "annual", "fp": "FY"}

    # Where the year's revenue is a quarter like the three before it, it is the
    # year that is mislabelled, and nothing of that date is a year.
    no_year = {end for (fld, end, pt), r in best.items()
               if fld == "revenue" and pt == "quarterly" and (y := best.get((fld, end, "annual")))
               and _same_figure(r["value"], y["value"])
               and (three := _three_quarters_before(best, fld, end)) and in_line_with(r["value"], three)}
    for (fld, end, pt), q4 in list(best.items()):
        year = best.get((fld, end, "annual"))
        # The year when it was filed (`_years_dated_as_the_last_quarter`): the
        # year and quarters now served, where all are there, fit it better.
        was_year = bool(q4.get("was_year"))
        if (pt != "quarterly" or year is None or (end in no_year and not was_year)
                or fld in _PER_SHARE_FIELDS or not year["value"]
                or q4.get("statement") not in ("income", "cashflow")):
            continue
        if fld != "revenue" and not was_year and not _same_figure(q4["value"], year["value"]):
            continue
        three = _three_quarters_before(best, fld, end)
        if three is None:
            continue
        # The year has not changed since, and the quarters served are not the
        # nine months it was filed with: TKO's first two are its predecessor's.
        if (was_year and q4["was_year"] is not True and _same_figure(q4["was_year"], year["value"])
                and abs(sum(three) - (q4["was_year"] - q4["value"])) > 0.25 * abs(year["value"])):
            continue
        rest = year["value"] - sum(three)
        is_the_year = was_year or (_same_figure(q4["value"], year["value"])
                                   and abs(sum(three)) > 0.05 * abs(year["value"]))
        in_line = fld == "revenue" and in_line_with(rest, three)
        is_a_part = in_line and not in_line_with(q4["value"], three)
        if not (is_the_year or is_a_part):
            continue
        fixed = {**q4, "value": float(rest), "tag": f"{year['tag']}-Q1..Q3", "arithmetic": True}
        if _possible(fixed) and (fld != "revenue" or in_line):
            best[(fld, end, pt)] = fixed
        elif not (was_year and fld == "revenue" and in_line_with(q4["value"], three)):
            del best[(fld, end, pt)]


def _drop_the_year_s_eps_from_its_last_quarter(best: dict) -> None:
    """A fourth quarter whose EPS is the year's, on another income, has none of
    its own, and `_fourth_quarter_eps` works it out.

    Borealis's 10-K gives -$1.25 for 2024 and for its last quarter, a quarter
    that lost $5.8M of the year's $25.3M. Kept where the quarter's income over
    its shares comes to that figure all the same, or the year less the other
    three quarters does (American Homes' 2017, after preferred dividends).
    """
    for (fld, end, pt) in [k for k in best if k[0] in _EPS_SHARES and k[2] == "quarterly"]:
        eps = best[(fld, end, pt)]["value"]
        year = best.get((fld, end, "annual"))
        ni, ni_year = (best.get(("net_income", end, t)) for t in ("quarterly", "annual"))
        if not eps or not year or year["value"] != eps or not ni or not ni_year:
            continue
        if _same_figure(ni["value"], ni_year["value"]) or abs(eps) < 0.05:
            continue
        three = _three_quarters_before(best, fld, end)
        if three and abs(sum(three)) <= 0.021:
            continue
        shares = (best.get((_EPS_SHARES[fld], end, "quarterly"))
                  or best.get((_EPS_SHARES[fld], end, "annual")))
        if not shares or shares["value"] <= 0:
            continue
        if abs(ni["value"] / shares["value"] - eps) > max(0.02, 0.1 * abs(eps)):
            del best[(fld, end, pt)]


def _three_quarters_before(best: dict, fld: str, end: str) -> list[float] | None:
    """The three quarters of the fiscal year ending `end` before its last, or
    None where they are not all there, about a quarter apart."""
    try:
        last = date.fromisoformat(end)
    except ValueError:
        return None
    inside = sorted((d, r["value"]) for (f, pe, pt), r in best.items()
                    if f == fld and pt == "quarterly"
                    and 45 <= (last - (d := date.fromisoformat(pe))).days <= 300)
    ends = [d for d, _ in inside] + [last]
    if len(inside) != 3 or not all(60 <= (b - a).days <= 120 for a, b in zip(ends, ends[1:], strict=False)):
        return None
    return [v for _, v in inside]


def _fourth_quarters_from_quarters(best: dict, flows: set[str]) -> list[tuple]:
    """The fourth quarter as the year less its three reported quarters.

    `_ytd_to_quarters` needs the nine-month year-to-date figure. A filer that
    tags only the three-month columns in its 10-Qs never offers one, and its
    Q4 is recoverable only as FY - (Q1 + Q2 + Q3). Used only where no quarter
    ends with the year — never over a reported or year-to-date-derived one —
    and only when exactly three quarters, each about a quarter apart, fall
    inside that fiscal year. A result that cannot be (negative revenue, or a
    revenue quarter far out of line with the other three) is left out: the
    year and those quarters then do not describe the same periods.

    Returns (key, row, key of the year it came from).
    """
    by_field: dict[str, list[dict]] = {}
    for (fld, _pe, _pt), r in best.items():
        if fld in flows:
            by_field.setdefault(fld, []).append(r)
    out: list[tuple] = []
    for fld, rows in by_field.items():
        quarters = sorted((date.fromisoformat(r["period_end"]), r) for r in rows
                          if r["period_type"] == "quarterly")
        q_ends = [d for d, _ in quarters]
        for y in (r for r in rows if r["period_type"] == "annual"):
            try:
                end = date.fromisoformat(y["period_end"])
            except ValueError:
                continue
            if any(abs((d - end).days) <= 10 for d in q_ends):
                continue            # the fourth quarter is already there
            inside = [(d, r) for d, r in quarters if 45 <= (end - d).days <= 300]
            if len(inside) != 3:
                continue
            gaps = [(b[0] - a[0]).days for a, b in zip(inside, inside[1:], strict=False)]
            gaps.append((end - inside[-1][0]).days)
            if not all(60 <= g <= 120 for g in gaps):
                continue
            parts = [r["value"] for _, r in inside]
            q4 = y["value"] - sum(parts)
            if fld in _NON_NEGATIVE and q4 < 0:
                continue
            if fld == "revenue":
                mean = sum(parts) / 3
                if mean <= 0 or not 0.2 <= q4 / mean <= 2.5:
                    continue
            key = (fld, y["period_end"], "quarterly")
            out.append((key, {**y, "period_type": "quarterly", "fp": "Q4", "value": float(q4),
                              "tag": f"{y['tag']}-Q1..Q3", "arithmetic": True},
                        (fld, y["period_end"], "annual")))
    return out


def _other_income_beside_operating_interest(best: dict) -> list[tuple]:
    """Non-operating income as the OtherOperatingIncomeExpenseNet of a period
    with no operating line, no non-operating income and its interest tagged
    InterestExpenseOperating.

    Coherent's statement has no operating subtotal: interest expense ($46.3M,
    September 2026) and "Other income, net" ($27.2M) sit with the costs, and
    the segment note puts both below segment profit. With the other income
    tagged as operating, its EBIT (pretax plus interest) kept it in. Elsewhere
    the tag is an operating line and stays one.

    Returns (key, row, key of the other-operating-income row it came from).
    """
    out: list[tuple] = []
    for (fld, pe, pt), r in best.items():
        if fld != "other_operating_income":
            continue
        if ("operating_income", pe, pt) in best or ("nonoperating_income", pe, pt) in best:
            continue
        interest = best.get(("interest_expense", pe, pt))
        if interest is None or not interest["tag"].startswith("InterestExpenseOperating"):
            continue
        out.append((("nonoperating_income", pe, pt), {**r, "field": "nonoperating_income"},
                    (fld, pe, pt)))
    return out


#: Per-share fields and the share count each is struck over.
_EPS_SHARES = {"eps_diluted": "shares_diluted", "eps_basic": "shares_basic"}


def _rounding_unit(values: list[float]) -> float:
    """The coarsest power of ten every value is a whole multiple of: 1e6 for
    NetApp's share counts, filed in round millions; 1e5 for Marvell's."""
    unit = 1.0
    while unit < 1e9 and all(v and abs(v / (unit * 10) - round(v / (unit * 10))) < 1e-9
                             for v in values):
        unit *= 10
    return unit


def _fourth_quarter_shares(best: dict, shares_fld: str, end: str,
                           quarter_ends: list[str]) -> tuple[float, float] | None:
    """The fourth quarter's weighted share count, and how far rounding can move it.

    A year's weighted average is the mean of its quarters', so the fourth is
    four times the year less the three filed. Refused where it lands more than
    a tenth from the third quarter's: the year and the quarters then do not
    describe the same share count (a split, or a loss year's diluted count
    held at basic).
    """
    year = best.get((shares_fld, end, "annual"))
    qs = [best.get((shares_fld, q, "quarterly")) for q in quarter_ends]
    if not year or not all(qs) or year["value"] <= 0:
        return None
    vals = [year["value"]] + [q["value"] for q in qs]
    q4 = 4 * year["value"] - sum(v["value"] for v in qs)
    if not 0.9 <= q4 / qs[-1]["value"] <= 1.1:
        return None
    # Each filed count is off by up to half its unit; four times the year's,
    # plus the three quarters'.
    return q4, 3.5 * _rounding_unit(vals)


def _own_count(best: dict, shares_fld: str, end: str,
               quarter_ends: list[str]) -> tuple[float, float] | None:
    """The fourth quarter's weighted count, four times the year's less the
    three quarters', with no limit on how far it lies from the third's; and how
    far rounding can move it."""
    year = best.get((shares_fld, end, "annual"))
    qs = [best.get((shares_fld, q, "quarterly")) for q in quarter_ends]
    if not year or not all(qs) or year["value"] <= 0:
        return None
    q4 = 4 * year["value"] - sum(q["value"] for q in qs)
    if q4 <= 0:
        return None
    return q4, 3.5 * _rounding_unit([year["value"]] + [q["value"] for q in qs])


def _between_neighbours(best: dict, shares_fld: str, count: float, end: str,
                        last_quarter: str) -> bool:
    """Whether a derived fourth-quarter count lies between the third quarter's
    and the next year's first (5% either side), or within a tenth of the third
    quarter's where no later quarter is filed. A year and quarters on different
    bases fail it: CF Industries' 2013 year restated for a later split beside
    its quarters as filed (a $0.34 quarter for $5.71), or a stock dividend
    restating one and not the others."""
    q3 = best.get((shares_fld, last_quarter, "quarterly"))
    if not q3 or q3["value"] <= 0:
        return False
    nxt = [r for (f, pe, pt), r in best.items()
           if f == shares_fld and pt == "quarterly" and 60 <= _days_between(end, pe) <= 120]
    if nxt:
        lo = min(q3["value"], nxt[0]["value"]) * 0.95
        hi = max(q3["value"], nxt[0]["value"]) * 1.05
    else:
        lo, hi = q3["value"] * 0.9, q3["value"] * 1.1
    return lo <= count <= hi


def _counts_prove_eps(best: dict, eps_fld: str, shares_fld: str, end: str,
                      last_quarter: str) -> bool:
    """Whether the year's and the third quarter's filed EPS are their net
    income over these counts: the counts are on the per-share figures' scale
    (not in thousands, as Nutanix files them) and describe the same shares."""
    for pe, pt in ((end, "annual"), (last_quarter, "quarterly")):
        eps, ni, sh = (best.get((f, pe, pt)) for f in (eps_fld, "net_income", shares_fld))
        if not eps or not ni or not sh or sh["value"] <= 0:
            return False
        if abs(ni["value"] / sh["value"] - eps["value"]) > max(0.02, 0.05 * abs(eps["value"])):
            return False
    return True


def _struck_over_own_count(best: dict, fld: str, end: str, quarter_ends: list[str],
                           ni: float) -> tuple[float, float, str] | None:
    """The fourth quarter's EPS as its net income over its own weighted count,
    where the filed figures prove the counts: (EPS, count, count field).

    Exact however far the count moved within the year, where the year less
    three quarters is not: EPS struck over different counts does not add up.
    IREN's count grew from 271M to 362M through fiscal 2026, and the year less
    three quarters put its June quarter at -$2.04 diluted for -$1.89.

    A loss quarter's diluted EPS is its basic one (dilution would reduce the
    loss), so it is struck over the basic count. A profitable quarter's diluted
    count lies between its basic count and half as much again; IREN's fiscal
    2025 year was diluted and its three loss quarters were not, so the year
    less three quarters put the fourth at $0.83 diluted above $0.74 basic.
    """
    basic_fld = "shares_basic"
    basic_eps = "eps_basic" if (fld == "eps_basic" or best.get(("eps_basic", end, "annual"))) \
        else fld
    basic = _own_count(best, basic_fld, end, quarter_ends)
    if basic and not _counts_prove_eps(best, basic_eps, basic_fld, end, quarter_ends[-1]):
        basic = None
    if basic and not _between_neighbours(best, basic_fld, basic[0], end, quarter_ends[-1]):
        basic = None
    if fld == "eps_basic" or (fld == "eps_diluted" and ni < 0):
        if not basic:
            return None
        count, slack = basic
        shares_fld = basic_fld
    else:
        dil = _own_count(best, "shares_diluted", end, quarter_ends)
        if not dil or not basic or not _counts_prove_eps(best, fld, "shares_diluted", end,
                                                         quarter_ends[-1]):
            return None
        count, slack = dil
        if not basic[0] - basic[1] - slack <= count <= 1.5 * basic[0]:
            return None
        if not _between_neighbours(best, "shares_diluted", count, end, quarter_ends[-1]):
            return None
        shares_fld = "shares_diluted"
    eps = ni / count
    if abs(eps) * slack / count >= 0.02:
        return None         # rounding in the counts moves the cents
    # Net income is the numerator only where nothing comes between it and the
    # common holders. The filed figures give the quarter's own: the year's EPS
    # times its count less each quarter's. A quarter that differs (preferred
    # dividends, minority interests, a two-class split) is left to the
    # arithmetic below.
    eps_fld = fld if shares_fld != basic_fld else basic_eps
    parts = [(best.get((eps_fld, end, "annual")), best.get((shares_fld, end, "annual")))]
    parts += [(best.get((eps_fld, q, "quarterly")), best.get((shares_fld, q, "quarterly")))
              for q in quarter_ends]
    if not all(e and c for e, c in parts):
        return None
    common = parts[0][0]["value"] * parts[0][1]["value"] - sum(
        e["value"] * c["value"] for e, c in parts[1:])
    if abs(common / count - eps) > max(0.03, 0.05 * abs(eps)):
        return None
    return eps, count, shares_fld


def _count_moved(best: dict, shares_fld: str, end: str, quarter_ends: list[str]) -> bool:
    """Whether the year's weighted count puts the fourth quarter's more than a
    tenth from the third's: the share count moved within the year."""
    year = best.get((shares_fld, end, "annual"))
    qs = [best.get((shares_fld, q, "quarterly")) for q in quarter_ends]
    if not year or not all(qs) or qs[-1]["value"] <= 0:
        return False
    q4 = 4 * year["value"] - sum(q["value"] for q in qs)
    return not 0.9 <= q4 / qs[-1]["value"] <= 1.1


def _fourth_quarter_eps(best: dict) -> list[tuple]:
    """Fourth-quarter EPS, and the share count it is struck over.

    A 10-K reports EPS for the year and nowhere for its last three months, so
    every December filer's fourth quarter had net income and no EPS — NetApp's
    April 2026 quarter, Everpure's February one.

    Two ways to it, and the one rounding disturbs least is taken:

    - The quarter's net income over its own weighted share count
      (`_fourth_quarter_shares`). Exact where counts are filed to the
      hundred thousand: Marvell's 396.1M over 869.1M is the 0.46 its release
      prints.
    - The year's EPS less its three quarters'. Each is rounded to the cent, so
      the difference can be two cents out: Marvell's came to 0.45, and its
      basic figure to 0.44. But NetApp files its counts in round millions,
      which move the share route by more than that.

    Against 2,052 fourth quarters whose release printed GAAP EPS, the year less
    three quarters matched 46% of them to the cent, the share count 68%.

    Either way the result is checked against the quarter's net income over the
    latest quarterly share count, and refused where the two disagree by more
    than five percent or two cents: the share count then moved too much within
    the year for the figure to stand for the quarter.

    Returns (key, row, key of the year it came from).
    """
    out: list[tuple] = []
    for fld, shares_fld in _EPS_SHARES.items():
        years = [r for (f, _pe, pt), r in best.items() if f == fld and pt == "annual"]
        quarters = sorted((date.fromisoformat(r["period_end"]), r)
                          for (f, _pe, pt), r in best.items() if f == fld and pt == "quarterly")
        for y in years:
            try:
                end = date.fromisoformat(y["period_end"])
            except ValueError:
                continue
            if any(abs((d - end).days) <= 10 for d, _ in quarters):
                continue
            inside = [(d, r) for d, r in quarters if 45 <= (end - d).days <= 300]
            if len(inside) != 3:
                continue
            gaps = [(b[0] - a[0]).days for a, b in zip(inside, inside[1:], strict=False)]
            gaps.append((end - inside[-1][0]).days)
            if not all(60 <= g <= 120 for g in gaps):
                continue
            ni = best.get(("net_income", y["period_end"], "quarterly"))
            shares = best.get((shares_fld, inside[-1][1]["period_end"], "quarterly"))
            if not ni or not shares or shares["value"] <= 0:
                continue
            q_ends = [r["period_end"] for _, r in inside]
            own = _struck_over_own_count(best, fld, y["period_end"], q_ends, ni["value"])
            if own:
                eps, count, count_fld = own
                out.append(((fld, y["period_end"], "quarterly"),
                            {**y, "period_type": "quarterly", "fp": "Q4",
                             "value": float(round(eps, 2)),
                             "tag": f"net_income/{count_fld}-Q4", "arithmetic": True},
                            (fld, y["period_end"], "annual")))
                sh_key = (shares_fld, y["period_end"], "quarterly")
                year_sh = best.get((count_fld, y["period_end"], "annual"))
                if sh_key not in best and year_sh:
                    out.append((sh_key, {**year_sh, "field": shares_fld,
                                         "period_type": "quarterly", "fp": "Q4",
                                         "value": float(round(count)),
                                         "tag": f"{year_sh['tag']}-Q1..Q3", "arithmetic": True},
                                (shares_fld, y["period_end"], "annual")))
                continue
            q4 = round(y["value"] - sum(r["value"] for _, r in inside), 2)
            q4_shares = _fourth_quarter_shares(best, shares_fld, y["period_end"], q_ends)
            # Judged on the basic count: a loss year holds its diluted count
            # at basic, which only looks like a move.
            if q4_shares is None and _count_moved(best, "shares_basic", y["period_end"], q_ends):
                # EPS struck over counts that far apart does not add up to the
                # year's: Lumentum's fourth quarter came to -$96.11 that way
                # against a released -$84.65, converts having taken its count
                # from 71.5M to 84.6M. No figure beats that one.
                continue
            tag = f"{y['tag']}-Q1..Q3"
            if q4_shares:
                count, slack = q4_shares
                eps = ni["value"] / count
                # The filed per-share figures referee the counts: every count
                # filed in thousands agrees with itself, and made a $205 EPS
                # of a $0.19 quarter. Off by more than rounding, it is refused.
                if abs(eps - q4) > max(0.03, 0.1 * abs(q4)):
                    q4_shares = None
                elif abs(eps) * slack / count < 0.02:
                    q4, tag = round(eps, 2), f"net_income/{shares_fld}-Q4"
            check = ni["value"] / shares["value"]
            if abs(q4 - check) > max(0.02, 0.05 * abs(check)):
                continue
            key = (fld, y["period_end"], "quarterly")
            out.append((key, {**y, "period_type": "quarterly", "fp": "Q4", "value": float(q4),
                              "tag": tag, "arithmetic": True},
                        (fld, y["period_end"], "annual")))
            sh_key = (shares_fld, y["period_end"], "quarterly")
            year_sh = best.get((shares_fld, y["period_end"], "annual"))
            if q4_shares and year_sh and sh_key not in best:
                out.append((sh_key, {**year_sh, "period_type": "quarterly", "fp": "Q4",
                                     "value": float(round(q4_shares[0])),
                                     "tag": f"{year_sh['tag']}-Q1..Q3", "arithmetic": True},
                            (shares_fld, y["period_end"], "annual")))
    return _dilution_checked(out, best)


def _dilution_checked(out: list[tuple], best: dict) -> list[tuple]:
    """Drop a derived diluted EPS that dilution could not produce: above the
    basic figure on a profit, or below it on a loss. A loss year's diluted EPS
    is its basic one while its profitable quarters are diluted, so the year
    less three quarters overstates a profitable fourth: Viavi's fiscal 2026
    came to $0.15 diluted against $0.14 basic (its release: $0.13)."""
    eps = {k: r["value"] for k, r, _ in out}
    eps.update({k: r["value"] for k, r in best.items() if k[0] == "eps_basic"})
    kept = []
    for key, row, src in out:
        if key[0] == "eps_diluted":
            basic = eps.get(("eps_basic", key[1], key[2]))
            ni = best.get(("net_income", key[1], key[2]))
            if basic is not None and ni and (
                    (ni["value"] > 0 and row["value"] > basic + 0.005)
                    or (ni["value"] < 0 and row["value"] < basic - 0.005)):
                continue
        kept.append((key, row, src))
    return kept


#: How long after a split a filing can still come out on the old basis.
_SPLIT_LAG_DAYS = 120


def _onto_the_split_basis(raw: list[dict], cf: dict, gmap: list[dict]) -> list[dict]:
    """Put a filing made after a split, but still on the old basis, on the new one.

    Everything downstream takes a share count filed after a split to be on the
    new basis (executors._K). CrowdStrike split 4-for-1 on 3 June 2026 and filed
    its first-quarter 10-Q the next day with every count pre-split — 257.9M
    diluted shares, its comparative quarter the 248.4M first filed a year
    earlier — and its July market cap read $47bn for ~$190bn. A filing that
    repeats a pre-split count unchanged is on the old basis: its counts are
    multiplied by the ratio and its per-share figures divided by it.
    """
    from src.ingest.splits import corroborated

    try:
        confirmed, _ = corroborated(cf)
    except Exception:  # noqa: BLE001 - a malformed split tag is no split
        return raw
    if not confirmed:
        return raw
    unit = {f["field"]: f.get("unit") for f in gmap}
    shares = [r for r in raw if unit.get(r["field"]) == "shares" and r["value"] > 0]
    scale: dict[str, float] = {}
    for when, ratio in confirmed:
        if _same_figure(ratio, 1.0):
            continue
        stale: set[str] = set()
        before = {(r["field"], r["period_end"], r["period_type"]): r["value"]
                  for r in shares if r["filed"] < when}
        for r in shares:
            if not when <= r["filed"] or _days_between(when, r["filed"]) > _SPLIT_LAG_DAYS:
                continue
            v = before.get((r["field"], r["period_end"], r["period_type"]))
            if v and _same_figure(r["value"], v):
                stale.add(r["filed"])
        for filed in stale:
            scale[filed] = scale.get(filed, 1.0) * ratio
    if not scale:
        return raw
    out = []
    for r in raw:
        k = scale.get(r["filed"])
        if k and unit.get(r["field"]) == "shares":
            r = {**r, "value": r["value"] * k}
        elif k and unit.get(r["field"]) == "per_share":
            r = {**r, "value": r["value"] / k}
        out.append(r)
    return out


#: How far a filed gross profit may sit below revenue less cost of revenue.
_GROSS_PROFIT_TOLERANCE = 0.03
#: How closely revenue less total costs and expenses must give operating income.
_SINGLE_STEP_TOLERANCE = 0.005
#: Periods in which the filer's own GrossProfit was revenue less the cost tag.
_GROSS_PROFIT_PROOFS = 2


def _gross_profit_of_a_single_step_statement(best: dict, raw: list[dict], usgaap: dict) -> None:
    """Gross profit is revenue less cost of revenue where the filing's income
    statement has no gross profit line and its GrossProfit says otherwise.

    TeraWulf's statement of operations is single-step: revenue, then total
    costs and expenses (cost of revenue among them), then operating income. Its
    GrossProfit is the segment note's "segment profit", revenue less cost of
    revenue less operating expenses: $11.6M in September 2026 against $51.0M of
    revenue less cost, a 15.2% gross margin for a 67.0% one.

    A filing is single-step where it files CostsAndExpenses for a period and
    revenue less that is its operating income. There, a gross profit more than
    `_GROSS_PROFIT_TOLERANCE` of revenue below the same filing's revenue less
    cost of revenue (a profit after more costs than cost of revenue, as a
    segment profit is) is replaced by that difference, when the difference
    lies between zero and revenue, and only where the cost tag is shown to be the whole cost of revenue: in
    `_GROSS_PROFIT_PROOFS` or more periods the filer's GrossProfit was exactly
    revenue less it (TeraWulf's 2023 and early 2024 quarters). Without that,
    the cost tag may be one part of the cost (Centene's $2.7B cost of services
    beside $180B of medical costs) and the tagged figure stands. A multi-step
    statement's gross profit is its own line and stands too, whatever the
    cost tag holds (a cost of revenue before D&A beside a gross profit after it).
    """
    by_span: dict[tuple, list[float]] = defaultdict(list)
    for r in raw:
        if r["field"] in ("revenue", "operating_income"):
            by_span[(r["field"], r["period_end"], r["period_type"], r["filed"])].append(r["value"])
    single_step: set[str] = set()
    for pts in ((usgaap.get("CostsAndExpenses") or {}).get("units") or {}).values():
        for p in pts:
            pt = _period_type(p.get("fp"), p)
            if pt is None or not p.get("start") or not p.get("val") or p["val"] <= 0:
                continue
            span = (p["end"], pt, p.get("filed", ""))
            if any(rev > 0 and abs(rev - p["val"] - oi) <= _SINGLE_STEP_TOLERANCE * rev
                   for rev in by_span.get(("revenue",) + span, ())
                   for oi in by_span.get(("operating_income",) + span, ())):
                single_step.add(p.get("filed", ""))
    if not single_step:
        return
    cases = []
    proofs: dict[str, int] = defaultdict(int)          # cost tag -> periods it made gross profit
    for key in [k for k in best if k[0] == "gross_profit"]:
        gp = best[key]
        rev, cost = best.get(("revenue",) + key[1:]), best.get(("cost_of_revenue",) + key[1:])
        if rev is None or cost is None or rev["value"] <= 0 or cost["filed"] != gp["filed"]:
            continue
        diff = rev["value"] - cost["value"]
        if abs(gp["value"] - diff) <= _SINGLE_STEP_TOLERANCE * rev["value"]:
            proofs[cost["tag"]] += 1
        elif (gp["filed"] in single_step and 0 <= diff <= rev["value"]
              and diff - gp["value"] > _GROSS_PROFIT_TOLERANCE * rev["value"]):
            cases.append((key, gp, cost["tag"], diff))
    for key, gp, cost_tag, diff in cases:
        if proofs[cost_tag] >= _GROSS_PROFIT_PROOFS:
            best[key] = {**gp, "value": float(diff), "tag": "revenue-cost_of_revenue",
                         "arithmetic": True}


def _cost_from_gross_profit(best: dict) -> list[tuple]:
    """Cost of revenue as revenue less gross profit, where no cost line is tagged.

    Lumentum tags cost of sales in two parts, before amortization ($599.5M)
    and amortization ($19.1M), with no total, so it had no cost of revenue
    and its days of inventory and payables were served from 2020. Gross profit
    is revenue less that cost by definition: $1,262.6M less $644.0M. Only
    where the result lies between zero and revenue.

    Returns (key, row, keys of the figures it came from).
    """
    out: list[tuple] = []
    for (field, end, pt), gp in best.items():
        if field != "gross_profit" or ("cost_of_revenue", end, pt) in best:
            continue
        rev = best.get(("revenue", end, pt))
        if rev is None:
            continue
        cost = rev["value"] - gp["value"]
        if not 0 <= cost <= rev["value"]:
            continue
        out.append((("cost_of_revenue", end, pt),
                    {**gp, "field": "cost_of_revenue", "value": float(cost),
                     "filed": max(gp["filed"], rev["filed"]),
                     "tag": "revenue-GrossProfit", "arithmetic": True},
                    [("gross_profit", end, pt), ("revenue", end, pt)]))
    return out


#: Equity tags that are total equity, minority interests included: IFRS
#: `Equity` and the US total. A filer that tags no parent figure leaves one of
#: them as `stockholders_equity`.
_TOTAL_EQUITY_TAGS = frozenset({
    "Equity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"})


def _parent_equity_from_total(best: dict) -> None:
    """Shareholders' equity as total equity less minority interest, where the
    filer tags only the total and reports a minority interest for the period.

    163 filers (38 IFRS, 125 US) carried total equity as shareholders' equity
    beside their own nonzero minority interest: book value, P/B and ROE
    included equity that belongs to others, by over 10% at 58 of them.
    `_prefer_primary_concept` mends this only where a parent figure is filed
    at all. The balance sheet's own subtraction gives it back; without a
    reported minority interest (Brookfield tags none) the total stands.
    """
    for (fld, pe, pt), eq in list(best.items()):
        if fld != "stockholders_equity" or eq.get("arithmetic") or eq.get("tag") not in _TOTAL_EQUITY_TAGS:
            continue
        mi = best.get(("minority_interest", pe, pt))
        # A minority interest above the total is a shareholders' deficit
        # (Energy Transfer's partners, 2016: $22.4B total, $24.1B minority):
        # taken only from the balance sheet that shows the total.
        if mi is None or not mi["value"] or (
                abs(mi["value"]) >= abs(eq["value"]) and mi["filed"] != eq["filed"]):
            continue
        best[(fld, pe, pt)] = {**eq, "value": float(eq["value"] - mi["value"]),
                               "tag": f"{eq['tag']}-MinorityInterest", "arithmetic": True,
                               "filed": max(eq["filed"], mi["filed"])}


def _minority_beside(best: dict, raw: list[dict]) -> dict[tuple, float]:
    """The equity that belongs to others, per period whose shareholders' equity
    is the parent's: total equity less the parent's, else the filed minority
    interest.

    Only from a balance sheet that shows the parent equity being used: one
    filed no earlier than it, or with the same figure. An older total beside a
    restated parent equity differs from it by the restatement as well.

    A total below the parent's equity, or no smaller than the assets, counts
    only where the filed minority interest says the same: Hurco files its other
    comprehensive loss under the total's tag, and Nike and HCA have too.
    """
    parent: dict[tuple, set] = {}
    totals: dict[tuple, list[dict]] = {}
    for r in raw:
        if r["field"] != "stockholders_equity":
            continue
        key = (r["period_end"], r["period_type"])
        if r["tag"] in _TOTAL_EQUITY_TAGS:
            totals.setdefault(key, []).append(r)
        else:
            parent.setdefault((*key, r["filed"]), set()).add(r["value"])
    out: dict[tuple, float] = {}
    for (fld, pe, pt), eq in best.items():
        if fld != "stockholders_equity" or eq["tag"] in _TOTAL_EQUITY_TAGS:
            continue
        mi = best.get(("minority_interest", pe, pt))
        if eq["tag"].endswith("-MinorityInterest"):     # _parent_equity_from_total
            out[(pe, pt)] = mi["value"]
            continue

        def shows(r: dict, eq=eq, key=(pe, pt)) -> bool:
            return r["filed"] >= eq["filed"] or eq["value"] in parent.get((*key, r["filed"]), ())

        total = max((r for r in totals.get((pe, pt), []) if shows(r)),
                    key=lambda r: r["filed"], default=None)
        filed = mi["value"] if mi is not None and shows(mi) else None
        if total is not None:
            gap = total["value"] - eq["value"]
            assets = best.get(("total_assets", pe, pt))
            agrees = filed is not None and abs(gap - filed) <= 0.02 * max(abs(gap), abs(filed))
            if agrees or (gap > 0 and assets and total["value"] < assets["value"]):
                out[(pe, pt)] = gap
                continue
        if filed is not None:
            out[(pe, pt)] = filed
    return out


def _liabilities_from_balance(best: dict, raw: list[dict]) -> list[tuple]:
    """Total liabilities as total assets less equity, where none is filed.

    AMD and Amazon never tag a liabilities total: their balance sheets list the
    lines and go straight to "total liabilities and equity". The balance sheet
    identity gives it back. The equity taken is everyone's: `stockholders_equity`
    is the parent's, and what the other owners of a subsidiary hold is not owed
    (`_minority_beside`; $7.3bn at Sempra). Redeemable interests, shown between
    liabilities and equity, stay in. Only filled, never replacing a filed total.
    """
    out: list[tuple] = []
    minority = _minority_beside(best, raw)
    for (fld, pe, pt), assets in best.items():
        if fld != "total_assets" or ("total_liabilities", pe, pt) in best:
            continue
        equity = best.get(("stockholders_equity", pe, pt))
        if equity is None or assets["value"] <= 0:
            continue
        others = minority.get((pe, pt), 0.0)
        value = assets["value"] - equity["value"] - others
        if value < 0:
            continue
        out.append((("total_liabilities", pe, pt),
                    {**assets, "field": "total_liabilities", "value": float(value),
                     "tag": "Assets-StockholdersEquity" + ("-MinorityInterest" if others else ""),
                     "arithmetic": True, "filed": max(assets["filed"], equity["filed"])},
                    ("total_assets", pe, pt)))
    return out


#: How close a rescaled share count must come to the cover page's to count as
#: the same number. Dilution, buybacks and a weighted average against a point
#: count move the two apart by percent, not by multiples.
_SHARE_SCALE_TOLERANCE = 2.0
#: How far apart in time the two counts may be dated and still be compared.
_SHARE_SCALE_WINDOW_DAYS = 120


#: How close a share count implied by the filer's own EPS must be to count as
#: the same number. Rounding of EPS to the cent is the main source of spread.
_EPS_SCALE_TOLERANCE = 1.25
#: EPS below this is rounded too coarsely to imply a share count.
_MIN_EPS_FOR_SCALE = 0.05
#: A diluted share count above this is judged by the filer's neighbouring
#: periods when no other referee can (see `_rescale_share_counts`).
_IMPLAUSIBLE_SHARE_COUNT = 20e9


#: The equity statement's lines for stock pay (see sbc in facts.yaml).
_EQUITY_STATEMENT_SBC = frozenset({
    "AdjustmentsToAdditionalPaidInCapitalSharebasedCompensationRequisiteServicePeriodRecognitionValue",
    "AdjustmentsToAdditionalPaidInCapitalShareBasedCompensationStockOptionsRequisiteServicePeriodRecognition",
})


def _equity_statement_sbc_last(best: dict, raw: list[dict], derived_rows: list[dict]) -> None:
    """Serve stock pay from the equity statement only where the cash flow has
    no figure for the period, filed or differenced.

    The equity statement's line is the same charge to a first approximation,
    not exactly (capitalised stock pay, liability awards). A filer tagging the
    cash-flow line only year-to-date would otherwise have its Q2 and Q3 served
    from the equity statement beside a cash-flow Q1 and year, mixing the two in
    one trailing twelve months.
    """
    for key in [k for k in best if k[0] == "sbc"]:
        if best[key].get("tag") not in _EQUITY_STATEMENT_SBC:
            continue
        same = [x for x in raw if (x["field"], x["period_end"], x["period_type"]) == key
                and x.get("tag") not in _EQUITY_STATEMENT_SBC]
        if not same:
            same = [x for x in derived_rows
                    if (x["field"], x["period_end"], x["period_type"]) == key
                    and x.get("tag") not in _EQUITY_STATEMENT_SBC
                    and not (x.get("arithmetic") and x["value"] < 0)]
        if same:
            best[key] = max(same, key=lambda x: x["filed"])


#: An EPS further than this from its period's income over its share count, in
#: either direction, is not the period's EPS. Wide on purpose: income to common
#: against net income, basic against diluted counts and a cent of rounding all
#: stay well inside it; a slip of a thousand does not.
_EPS_CONTRADICTION = 50.0
#: An EPS is dropped, rather than left as filed, only against at least this
#: much income: below it the income is as likely to be the broken figure.
_EPS_DROP_MIN_INCOME = 1_000_000.0
#: How far a period's income may sit from the median of its other periods and
#: still referee its EPS. A loss year beside thin profits is within it; a figure
#: filed in thousands is not.
_INCOME_SCALE_SPREAD = 100.0
#: An EPS at least this large beside income over shares below
#: `_ORDINARY_EPS` is a slip whichever count is right: judged without a cover
#: to vouch for the count, and dropped whatever the income when nothing
#: repairs it. Berkshire's class A earns thousands a share, and its income
#: over shares says so too.
_SLIPPED_EPS = 1000.0
_ORDINARY_EPS = 100.0
#: An EPS this close to its income over shares, at the opposite sign, has
#: lost its sign.
_LOST_SIGN_TOLERANCE = 0.02
#: Fewer shares than this is no share count.
_MIN_SHARE_COUNT = 100


def _incomes_by_period(rows) -> dict[tuple, list[tuple[str, float]]]:
    """Each income field's magnitudes by period type, as (period_end, |value|)."""
    incomes: dict[tuple, list[tuple[str, float]]] = {}
    for r in rows:
        if r["field"] in ("net_income", "net_income_to_common") and r["value"]:
            incomes.setdefault((r["field"], r["period_type"]), []).append(
                (r["period_end"], abs(r["value"])))
    return incomes


def _income_in_scale(incomes: dict, fld: str, end: str, pt: str, value: float) -> bool:
    """The income sits within 100x of the median of its other periods (at
    least two). Arithmetic on it trusts it, and income can be the slipped
    figure: Landmark Bancorp's 2025 10-K has $18.8M of net income as 18,775.
    Income to common tagged for too few periods is judged against net income
    (Worksport tags it for one quarter)."""
    others = sorted(v for e, v in incomes.get((fld, pt), []) if e != end)
    if len(others) < 2 and fld == "net_income_to_common":
        others = sorted(v for e, v in incomes.get(("net_income", pt), []) if e != end)
    if len(others) < 2:
        return False
    mid = len(others) // 2
    median = others[mid] if len(others) % 2 else (others[mid - 1] + others[mid]) / 2
    return 1 / _INCOME_SCALE_SPREAD <= abs(value) / median <= _INCOME_SCALE_SPREAD


#: Income to common this close to a power of a thousand times net income has
#: slipped a scale; no preferred dividend lands it there.
_TO_COMMON_SCALE_TOLERANCE = 0.05
#: Income to common at least this many times net income, and this many times
#: the company's total assets, is no figure at all.
_TO_COMMON_IMPLAUSIBLE = 1000.0
_TO_COMMON_OVER_ASSETS = 100.0


def _income_to_common_on_scale(best: dict) -> None:
    """Rescale or drop income to common that its own net income contradicts.

    It differs from net income by preferred dividends and the like, and EPS
    divides it. First Northwest's 2017 comparative and KFFB's fiscal 2026
    quarters file it a thousand times net income (8,960,766,000 beside
    $8,961K): rescaled. Ascent Solar's 2026 quarters file +$13.8 billion
    beside a $2.5M loss on $10M of assets, a scale no dividend explains:
    dropped, and net income stands in for it.
    """
    for key in [k for k in best if k[0] == "net_income_to_common"]:
        _, end, pt = key
        ni = best.get(("net_income", end, pt))
        tc = best[key]
        if not ni or not ni["value"] or not tc["value"]:
            continue
        ratio = tc["value"] / ni["value"]
        if ratio > 0:
            fixed = _power_of_thousand_fix(tc["value"], ni["value"], 1 + _TO_COMMON_SCALE_TOLERANCE)
            if fixed is not None:
                power = round(math.log10(tc["value"] / fixed) / 3)
                scale = f"/{1000 ** power:g}" if power > 0 else f"x{1000 ** -power:g}"
                best[key] = {**tc, "value": fixed, "tag": f"{tc.get('tag', '')} (rescaled {scale})"}
                continue
        assets = best.get(("total_assets", end, pt)) or best.get(("total_assets", end, "annual"))
        if (abs(ratio) >= _TO_COMMON_IMPLAUSIBLE and assets and assets["value"] > 0
                and abs(tc["value"]) >= _TO_COMMON_OVER_ASSETS * assets["value"]):
            del best[key]


def _split_between(cf: dict | None, first: str, last: str) -> float:
    """The product of the splits made after a filing of `first` and by `last`."""
    from src.ingest.splits import corroborated

    try:
        confirmed = corroborated(cf)[0] if cf and first < last else []
    except Exception:  # noqa: BLE001 - a malformed split tag is no split
        return 1.0
    return math.prod(ratio for when, ratio in confirmed if first < when <= last)


def _eps_against_its_own_income(best: dict, raw: list[dict], rescaled: set | None = None,
                                cf: dict | None = None) -> None:
    """Repair or drop a per-share figure its own period contradicts.

    EPS referees the share counts (`_rescale_share_counts`), but nothing
    referees the EPS. Bloom Energy's Q3 2025 10-Q re-tagged its Q3 2024
    comparative as -60 a share (the original 10-Q: -0.06) beside a $14.6M loss
    on 228 million shares, and as the latest filing it won. Our EPS forecast
    added that quarter's change to the drift and expected $20 a share for each
    of the next three quarters, which the Overview showed as 96-99% misses.
    LYCA's only Q3 2026 filing carries -3,740 for -3.74.

    Judged against income over the period's own count, and only where a cover
    count within the share window vouches for that count's scale: a count filed
    in thousands also makes a correct EPS look a thousand times off, and that
    one belongs to the count rescale. In order: an earlier filing's figure for
    the period that agrees is kept; else a whole power of a thousand that brings
    it within 25%; else the figure is dropped, because no EPS beats a wrong one.

    Run again after the share rescale with `rescaled`, the share keys it
    corrected: only their periods are judged, and the corrected count needs no
    cover to vouch for it. Taboola's Q3 2026 10-Q re-files Q3 2025 at 305.7
    billion shares and $20.00 a share; neither could referee the other before.
    """
    incomes = _incomes_by_period(best.values())

    def income_in_scale(fld: str, end: str, pt: str, value: float) -> bool:
        return _income_in_scale(incomes, fld, end, pt, value)

    covers: list[tuple[date, float]] = []
    for (fld, end, _pt), r in best.items():
        if fld == "shares_outstanding" and r["value"] > 0:
            try:
                covers.append((date.fromisoformat(end), r["value"]))
            except ValueError:
                continue
    for key in [k for k in best if k[0] in _EPS_SHARES]:
        fld, end, pt = key
        r = best[key]
        eps = r["value"]
        sh_key = (_EPS_SHARES[fld], end, pt)
        if rescaled is not None and sh_key not in rescaled:
            continue
        ni_row = best.get(("net_income_to_common", end, pt)) or best.get(("net_income", end, pt))
        sh_row = best.get(sh_key)
        if sh_row is None and eps and abs(eps) >= _SLIPPED_EPS:
            # A year with no count of its own (CervoMed's 2020 and 2021 10-K
            # EPS read 53.8 million and 1.9 million) is judged by the counts
            # filed around it.
            sh_row = _nearby_count(best, _EPS_SHARES[fld], end)
        if not eps or not ni_row or not sh_row or not ni_row["value"] or not sh_row["value"] > 0:
            continue
        implied = ni_row["value"] / sh_row["value"]
        # The EPS is income over shares to the cent but the other way round,
        # and every income the period files agrees on the sign: Greenland's
        # restated Q3 2024 reads +1,092 on a $5.1M loss over 4,663 shares.
        incomes_signs = {math.copysign(1, x["value"]) for x in
                         (best.get(("net_income", end, pt)),
                          best.get(("net_income_to_common", end, pt)))
                         if x and x["value"]}
        # Only where the income above net income agrees on that sign: a net
        # loss beside $51M of pretax profit (CIK 1047340, 2012-13) leaves the
        # income in doubt, not the EPS. And never on a count of a few shares,
        # which is an EPS and a count tagged the other way round.
        above = best.get(("pretax_income", end, pt)) or best.get(("operating_income", end, pt))
        if (abs(eps / implied + 1) <= _LOST_SIGN_TOLERANCE and len(incomes_signs) == 1
                and abs(ni_row["value"]) >= _EPS_DROP_MIN_INCOME
                and sh_row["value"] >= _MIN_SHARE_COUNT
                and (not above or not above["value"]
                     or (above["value"] > 0) == (ni_row["value"] > 0))):
            best[key] = {**r, "value": -eps, "tag": f"{r.get('tag', '')} (sign restored)"}
            continue
        # Magnitude only: a small loss to common beside a small profit (after
        # preferred dividends) is a sign apart and still the period's EPS.
        if 1 / _EPS_CONTRADICTION <= abs(eps / implied) <= _EPS_CONTRADICTION:
            continue
        try:
            when = date.fromisoformat(end)
        except ValueError:
            continue
        near = [v for d, v in covers if abs((d - when).days) <= _SHARE_SCALE_WINDOW_DAYS]
        # LYCA's pre-IPO count (3.26 million) has no cover to vouch for it,
        # only the 57.7 million after the IPO, and its EPS of -3,740 for -3.74
        # stood. An EPS that size over an ordinary one needs no cover — unless
        # the count is itself a thousand times a cover's: then the count is the
        # broken figure, and the EPS may be one of the few that size.
        slipped = (abs(eps) >= _SLIPPED_EPS and abs(implied) < _ORDINARY_EPS
                   and not any(_power_of_thousand_fix(sh_row["value"], v, _SHARE_SCALE_TOLERANCE)
                               for v in near))
        if (rescaled is None and not slipped
                and not any(1 / 3 <= sh_row["value"] / v <= 3 for v in near)):
            continue
        if not income_in_scale(ni_row["field"], end, pt, ni_row["value"]):
            continue
        agreeing = [x for x in raw
                    if x["field"] == fld and x["period_end"] == end and x["period_type"] == pt
                    and x["value"] and 0.5 <= abs(x["value"] / implied) <= 2.0]
        if agreeing:
            keep = max(agreeing, key=lambda x: x["filed"])
            # Stamped with the contradicted filing's date: the stored row is
            # keyed by it, and only a row of the same key replaces it. When the
            # figure first became public is `first_filed`, set from every version.
            note = f"earlier filing {keep['filed']}; {r['filed']} off"
            # And so on that filing's share basis: Intercontinental Exchange's
            # 2.76 of November 2016, dated February 2017, read as already split.
            value = keep["value"] / _split_between(cf, keep["filed"], r["filed"])
            best[key] = {**r, "value": value, "tag": f"{keep.get('tag', '')} ({note})"}
            continue
        # No power of a thousand repairs a sign.
        fixed = (_power_of_thousand_fix(eps, implied, _EPS_SCALE_TOLERANCE)
                 if eps / implied > 0 else None)
        if fixed is not None:
            power = round(math.log10(eps / fixed) / 3)
            scale = f"/{1000 ** power:g}" if power > 0 else f"x{1000 ** -power:g}"
            best[key] = {**r, "value": round(fixed, 4),
                         "tag": f"{r.get('tag', '')} (rescaled {scale})"}
        elif slipped or abs(ni_row["value"]) >= _EPS_DROP_MIN_INCOME:
            del best[key]
        # An immaterial income leaves the EPS as filed: it is more often the
        # income that is broken (CIK 1755672 tags its EPS, 0.78, as net income
        # too, and "income over shares" reads 0.000).


def _nearby_count(best: dict, shares_fld: str, end: str) -> dict | None:
    """The median `shares_fld` count of any period type dated within a year of
    `end`, as a row, when at least two are filed; else None."""
    try:
        when = date.fromisoformat(end)
    except ValueError:
        return None
    near = []
    for (f, e, _pt), r in best.items():
        if f != shares_fld or not r["value"] > 0 or e == end:
            continue
        try:
            if abs((date.fromisoformat(e) - when).days) <= _COVER_NEIGHBOUR_DAYS:
                near.append(r["value"])
        except ValueError:
            continue
    if len(near) < 2:
        return None
    return {"field": shares_fld, "value": sorted(near)[len(near) // 2]}


def _power_of_thousand_fix(value: float, target: float, tolerance: float) -> float | None:
    """`value` rescaled by a whole power of a thousand to within `tolerance` of
    `target`, or None when it is already there or no power gets it there."""
    ratio = value / target
    if 1 / tolerance <= ratio <= tolerance:
        return None
    power = round(math.log10(ratio) / 3)
    fixed = value / 1000 ** power
    if power != 0 and 1 / tolerance <= fixed / target <= tolerance:
        return fixed
    return None


#: How far apart two cover-page counts may be dated and still vouch for each
#: other's scale.
_COVER_NEIGHBOUR_DAYS = 400
#: A cover rescaled to its neighbours must land this close to them. Wider than
#: the diluted tolerance: a company can double its shares between two covers
#: (Karyopharm went from 8.7 to 17.1 million in a quarter).
_COVER_SCALE_TOLERANCE = 3.0


#: A cover brought down on the period's EPS alone lands on a listed company's
#: size, not on the few thousand shares a reverse split leaves.
_MIN_RESCALED_COVER = 1_000_000


def _cover_by_own_eps(value: float, witness: float | None, diluted: list[float]) -> float | None:
    """A cover count settled by its own period's net income over EPS: itself
    when that agrees within 25%, the count brought down by a power of a
    thousand when that does, None when it says neither.

    A diluted count near the cover as filed outranks it: then the net income is
    what is in the wrong unit. Only down: a net income tagged a thousand times
    over would otherwise lift a correct cover with it. And only a count printed
    in thousands and multiplied again, which ends in three zeros: an EPS
    restated for later reverse splits is a thousand times off its period's
    real cover too (Ascent Solar's 36,928,917 shares of 2022)."""
    if not witness or witness <= 0:
        return None
    if abs(value / witness - 1) <= 0.25:
        return value
    fixed = _power_of_thousand_fix(value, witness, _COVER_SCALE_TOLERANCE)
    if fixed is None or fixed > value or abs(fixed / witness - 1) > 0.25:
        return None
    if value % 1000 or fixed < _MIN_RESCALED_COVER:
        return None
    if any(1 / _COVER_SCALE_TOLERANCE <= value / d <= _COVER_SCALE_TOLERANCE for d in diluted):
        return None
    return fixed


#: How long after its period a report's cover is dated, at the most: an annual
#: report's cover may follow the year by four months.
_COVER_LAG_DAYS = 130


def _implied_count(implied: dict[str, float], when: date) -> float | None:
    """Net income over EPS for the period a cover dated `when` reports on: the
    latest one ending on that date or up to `_COVER_LAG_DAYS` before it. A cover
    carries its own date here (Chesapeake's 2024-08-05, on its June 10-Q), not
    the period's."""
    ends = [e for e in implied
            if len(e) == 10 and 0 <= (when - date.fromisoformat(e)).days <= _COVER_LAG_DAYS]
    return implied[max(ends)] if ends else None


def _rescale_cover_counts(rows: list[dict]) -> list[dict]:
    """Correct cover-page share counts filed at the wrong scale.

    The cover page is usually the reliable count, but not always: Karyopharm's
    November 2025 10-Q puts 17,050,876,000 shares on it, between covers of 8.7
    and 18.3 million. The market-cap metric reads the cover count directly, and
    the diluted-count check below leans on it, so a bad cover spreads.

    A cover is judged against the two covers dated nearest to it, within 400
    days, and rescaled only when a whole power of a thousand brings it within
    3x of both. Two, not one: judged against its single neighbour, the correct
    8.7 million cover was "corrected" to match the broken one beside it.

    Neighbours can be wrong together — AEP's 2010 covers sit either side of a
    correct 480.8 million — so a rescale must also not move the cover further
    from a diluted count filed within 120 days. Karyopharm's fix moves toward
    its diluted count; AEP's would have moved a million times away from it.

    A recent listing has one neighbour, not two. JBS N.V. filed 1,070,929,187,000
    shares on its June 2026 cover against 1,068,508,877 on its December one,
    and was valued at $14.6 trillion. With one neighbour the rescale also needs
    the filer's own arithmetic to agree: net income over diluted EPS for the
    same period (JBS: 1.13 billion) within 25% of the corrected count. JBS's
    current companyfacts document holds only the June cover, so with no
    neighbour at all that arithmetic decides alone: only a whole power of a
    thousand can bring a count within 25% of it.

    With its September cover JBS had two broken counts side by side, each the
    other's neighbour, and the correct December one between them and nothing.
    So the filer's own arithmetic is asked first (`_cover_by_own_eps`): a cover
    it confirms is never rescaled, and one it puts exactly a power of a
    thousand too high is brought down, before any neighbour is consulted.
    """
    implied: dict[str, float] = {}
    per_period: dict[str, dict[str, float]] = {}
    for r in rows:
        if r["field"] in ("net_income", "eps_diluted"):
            per_period.setdefault(r["period_end"], {})[r["field"]] = r["value"]
    for end, f in per_period.items():
        ni, eps = f.get("net_income"), f.get("eps_diluted")
        if ni and eps and (ni > 0) == (eps > 0):
            implied[end] = ni / eps
    idx = [(i, date.fromisoformat(r["period_end"]), r["value"])
           for i, r in enumerate(rows)
           if r["field"] == "shares_outstanding" and r["value"] > 0
           and len(r["period_end"]) == 10]
    idx.sort(key=lambda t: t[1])
    diluted = [(date.fromisoformat(r["period_end"]), r["value"]) for r in rows
               if r["field"] == "shares_diluted" and r["value"] > 0
               and len(r["period_end"]) == 10]
    out = list(rows)
    settled: set[int] = set()
    for pos, (i, when, value) in enumerate(idx):
        witness = _implied_count(implied, when)
        near = [v for d, v in diluted if abs((d - when).days) <= _SHARE_SCALE_WINDOW_DAYS]
        verdict = _cover_by_own_eps(value, witness, near)
        if verdict is None:
            continue
        settled.add(i)
        if verdict != value:
            power = round(math.log10(value / verdict) / 3)
            out[i] = {**rows[i], "value": verdict,
                      "tag": f"{rows[i].get('tag', '')} (rescaled /{1000 ** power:g})"}
            idx[pos] = (i, when, verdict)
    for pos, (i, when, value) in enumerate(idx):
        if i in settled:
            continue
        nearest = sorted((abs((d - when).days), v) for j, (_, d, v) in enumerate(idx) if j != pos)
        neighbours = [v for gap, v in nearest[:2] if gap <= _COVER_NEIGHBOUR_DAYS]
        if len(neighbours) < 2:
            # One neighbour, or none in this document (the earlier covers sit
            # in older loads): the filer's own arithmetic has to agree.
            witness = _implied_count(implied, when)
            if not witness:
                continue
            fix = _power_of_thousand_fix(value, neighbours[0] if neighbours else witness,
                                         _COVER_SCALE_TOLERANCE)
            if fix is None or abs(fix / witness - 1) > 0.25:
                continue
            if not neighbours and fix < value and (value % 1000 or fix < _MIN_RESCALED_COVER):
                continue  # the EPS is the odd one out (`_cover_by_own_eps`)
            fixes = [fix]
        else:
            fixes = [_power_of_thousand_fix(value, n, _COVER_SCALE_TOLERANCE) for n in neighbours]
            if not all(f is not None for f in fixes):
                # One of the two nearest can be broken the same way (Hecla's May
                # and August 2024 covers): judge by every cover within the window
                # instead, when at least three agree among themselves, some of
                # them before and some after, and only to scale it down. A cover
                # beside a reverse split has agreeing covers on one side only.
                near = [(d, v) for j, (_, d, v) in enumerate(idx)
                        if j != pos and abs((d - when).days) <= _COVER_NEIGHBOUR_DAYS]
                others = sorted(v for _, v in near)
                mid = others[len(others) // 2] if others else None
                agree = [(d, v) for d, v in near if mid and 1 / 1.5 <= v / mid <= 1.5]
                if (len(agree) >= 3 and value > mid
                        and any(d < when for d, _ in agree) and any(d > when for d, _ in agree)):
                    fixes = [_power_of_thousand_fix(value, sorted(v for _, v in agree)[len(agree) // 2],
                                                    _COVER_SCALE_TOLERANCE)]
        if all(f is not None for f in fixes) and len({round(f) for f in fixes}) == 1:
            fixed = fixes[0]
            near = [v for d, v in diluted if abs((d - when).days) <= _SHARE_SCALE_WINDOW_DAYS]
            if near:
                dil = min(near, key=lambda v: abs(math.log(v / value)))
                if abs(math.log(fixed / dil)) > abs(math.log(value / dil)):
                    continue
            power = round(math.log10(value / fixed) / 3)
            scale = f"/{1000 ** power:g}" if power > 0 else f"x{1000 ** -power:g}"
            out[i] = {**rows[i], "value": fixed,
                      "tag": f"{rows[i].get('tag', '')} (rescaled {scale})"}
    return out


def _align_basic_scale(rows: list[dict]) -> list[dict]:
    """Put the basic count on the scale of the period's (corrected) diluted one.

    A filer that tags its diluted count without the statement's "in thousands"
    tags basic the same way, and only diluted has EPS to referee it
    (`_rescale_share_counts`). Basic is never more than a few percent from
    diluted, so a whole power of a thousand between them is the scale.
    """
    diluted = {(r["period_end"], r["period_type"]): r["value"] for r in rows
               if r["field"] == "shares_diluted" and r["value"] > 0}
    out = []
    for r in rows:
        d = diluted.get((r["period_end"], r["period_type"]))
        if r["field"] == "shares_basic" and d and r["value"] > 0 and not 0.5 <= r["value"] / d <= 2:
            for power in (-3, -2, -1, 1, 2, 3):
                fixed = r["value"] * 1000 ** power
                if 0.8 <= fixed / d <= 1.25:
                    r = {**r, "value": float(fixed),
                         "tag": f"{r.get('tag', '')} (rescaled x{1000 ** power:g})"}
                    break
        out.append(r)
    return out


def _rescale_share_counts(rows: list[dict]) -> list[dict]:
    """Correct weighted diluted share counts filed at the wrong scale.

    Statements are presented "in thousands" or "in millions" and many filers
    tag the weighted share count without the scale: Nutanix files 292,183
    diluted shares where it has 292 million, Karyopharm 28,938. A few apply it
    twice: Waters files 98,204,000,000 against 98.2 million. Every per-share
    figure and market value built on those counts is off a thousand times over
    — Waters was served at a $30.8 trillion market cap, Nutanix at $14.6
    million, and Landmark Bancorp ranked as a peer of JPMorgan.

    The referee is the filer's own arithmetic: net income over diluted EPS is
    the share count it actually divided by. Where both are filed for the
    period, the count is kept when it is within 2x of that, and rescaled only
    when a whole power of a thousand brings it within 25%. The cover-page count
    was tried as the yardstick first and got 504 of 2,820 cases wrong — Alcoa's
    and AEP's counts were right and their cover figures were the ones off — so
    it is used only where no EPS is filed. Anything that fits neither rule is
    left exactly as filed. The tag records every correction.
    """
    by_period: dict[tuple, dict[str, float]] = {}
    covers: list[tuple[date, float]] = []
    for r in rows:
        if r["field"] in ("net_income", "net_income_to_common", "eps_diluted"):
            by_period.setdefault((r["period_end"], r["period_type"]), {})[r["field"]] = r["value"]
        elif r["field"] == "shares_outstanding" and r["value"] > 0:
            try:
                covers.append((date.fromisoformat(r["period_end"]), r["value"]))
            except ValueError:
                continue

    incomes = _incomes_by_period(rows)
    diluted: list[tuple[date, float]] = []
    for r in rows:
        if r["field"] == "shares_diluted" and r["value"] > 0:
            try:
                diluted.append((date.fromisoformat(r["period_end"]), r["value"]))
            except ValueError:
                continue

    def neighbours(end: date, value: float,
                   pool: list[tuple[date, float]] | None = None) -> float | None:
        """The median diluted count of the periods around this one, when at
        least two exist within a year either side and agree with each other."""
        near = sorted(v for d, v in (diluted if pool is None else pool)
                      if d != end and abs((d - end).days) <= 400)
        if len(near) < 2:
            return None
        # Robust to a neighbour that is itself mis-scaled (Taboola's two bad
        # quarters are a year apart): keep those within 1.5x of the median.
        mid = near[len(near) // 2]
        agree = [v for v in near if 1 / 1.5 <= v / mid <= 1.5]
        return agree[len(agree) // 2] if len(agree) >= 2 else None

    # The counts their own period's EPS confirms, even a coarse one: income
    # over a one-cent EPS says "hundreds of millions", and a count within 3x
    # of that is on the right scale. Their consensus can overrule a period
    # whose EPS is itself the broken figure (Taboola's Q3 2025 at $20.00).
    confirmed: list[tuple[date, float]] = []
    for r in rows:
        if r["field"] != "shares_diluted" or not r["value"] > 0:
            continue
        f = by_period.get((r["period_end"], r["period_type"]), {})
        ni_, eps_ = f.get("net_income_to_common") or f.get("net_income"), f.get("eps_diluted")
        if ni_ and eps_ and ni_ / eps_ > 0 and 1 / 3 <= r["value"] / (ni_ / eps_) <= 3:
            try:
                confirmed.append((date.fromisoformat(r["period_end"]), r["value"]))
            except ValueError:
                continue

    def to_the_cent(ni: float | None, eps: float | None, count: float) -> bool:
        """Income over `count` rounds to the filed EPS: the test a coarse EPS
        can still pass. -$5.9M over 616M shares is -0.0096, filed as -0.01."""
        return bool(ni and eps) and abs(ni / count - eps) <= 0.0051

    out = []
    for r in rows:
        if r["field"] != "shares_diluted" or not r["value"] > 0:
            out.append(r)
            continue
        facts = by_period.get((r["period_end"], r["period_type"]), {})
        # EPS divides income available to common holders, not net income: with
        # large preferred dividends the two differ by 2x and more. Wheeler REIT's
        # September 2023 quarter: -$30.0M to common over -$11,019.82 is exactly
        # the 2,724 shares filed, where net income implied 1,276 — and the count
        # was "corrected" to 2.7 million.
        ni = facts.get("net_income_to_common") or facts.get("net_income")
        eps = facts.get("eps_diluted")
        cover = None
        try:
            end = date.fromisoformat(r["period_end"])
            gap, nearest = min((abs((d - end).days), v) for d, v in covers) if covers else (None, None)
            if gap is not None and gap <= _SHARE_SCALE_WINDOW_DAYS:
                cover = nearest
        except ValueError:
            pass
        fixed = None
        # Set when the fix overrules this period's own EPS, which is then
        # judged again against the corrected count (`standardize_company`).
        against_eps = False
        eps_confirms = bool(ni and eps and abs(eps) >= _MIN_EPS_FOR_SCALE and ni / eps > 0
                            and 0.5 <= r["value"] / (ni / eps) <= 2.0)
        coarse_eps = bool(eps) and abs(eps) < _MIN_EPS_FOR_SCALE
        # The EPS confirms the count in size, if not in sign or not over income
        # to common: the count is the filer's own and stays. Greenland's
        # restated Q3 2024 has 4,663 shares after a 1-for-1,200 reverse split
        # and +1,092 on a $5.1M loss; HIND's -1,419 is net income over its 386
        # shares. Both counts went to a pre-split cover a thousand times over.
        if not eps_confirms and eps and abs(eps) >= _MIN_EPS_FOR_SCALE and any(
                x and 0.5 <= r["value"] / abs(x / eps) <= 2.0
                for x in (facts.get("net_income_to_common"), facts.get("net_income"))):
            out.append(r)
            continue
        try:
            vouched = neighbours(date.fromisoformat(r["period_end"]), r["value"], confirmed)
        except ValueError:
            vouched = None
        if ni and eps and abs(eps) >= _MIN_EPS_FOR_SCALE and ni / eps > 0:
            implied = ni / eps
            if not 0.5 <= r["value"] / implied <= 2.0:
                fixed = _power_of_thousand_fix(r["value"], implied, _EPS_SCALE_TOLERANCE)
                # Net income can be mis-scaled in the same filing: Landmark
                # Bancorp's 2025 10-K has it at 18,775 and the share count at
                # 6.1 billion, and their ratio "confirms" 6,119 shares. A count
                # the cover page contradicts is not a correction; the cover
                # page's own rescale is tried instead.
                # The EPS may also be too coarse to land within 25% — Karyopharm's
                # Q1 2026 loss per share implies 18.1 million shares against
                # 24.7 million weighted — so a count off by a clean power of a
                # thousand falls back to the cover page as well.
                # Unless the income is in line with the filer's other periods:
                # then the EPS arithmetic is its own, and a cover that disagrees
                # predates a change in the share count. CBL's Q3 2021 count is
                # 196,454 (thousands), its EPS says 196.5 million, and the cover
                # six weeks later is the 20 million shares issued on emerging
                # from bankruptcy; restated comparatives after a reverse split
                # (Karyopharm, Calidi) meet a pre-split cover the same way.
                # Up only — a count filed in thousands. Down, it is as likely the
                # EPS that slipped: LYCA's 3.26 million pre-IPO shares beside an
                # EPS of -3,740 for -3.74 would become 3,255.
                ni_fld = ("net_income_to_common" if facts.get("net_income_to_common")
                          else "net_income")
                own_arithmetic = fixed is not None and fixed > r["value"] and _income_in_scale(
                    incomes, ni_fld, r["period_end"], r["period_type"], ni)
                if cover is not None and not own_arithmetic and (fixed is None or not (
                    1 / _SHARE_SCALE_TOLERANCE <= fixed / cover <= _SHARE_SCALE_TOLERANCE
                )):
                    fixed = _power_of_thousand_fix(r["value"], cover, _SHARE_SCALE_TOLERANCE)
                # A count no company has, beside neighbours their own EPS confirm,
                # is brought to them even against this period's EPS: Taboola's
                # re-filed Q3 2025 has 305.7 billion shares and $20.00 a share,
                # and the EPS "confirmed" 305,679 shares.
                if (r["value"] > _IMPLAUSIBLE_SHARE_COUNT and cover is None and vouched
                        and (fixed is None or not 1 / 3 <= fixed / vouched <= 3)):
                    to_them = _power_of_thousand_fix(r["value"], vouched, _SHARE_SCALE_TOLERANCE)
                    if to_them is not None:
                        fixed, against_eps = to_them, True
        elif cover is not None:
            fixed = _power_of_thousand_fix(r["value"], cover, _SHARE_SCALE_TOLERANCE)
        # The third referee, for a period neither of the others can judge: the
        # filer's own counts around it. Taboola's EPS is a cent — too coarse —
        # and its cover count stops in 2024, and its Q2 counts are filed at
        # 313.6 and 291.4 billion between quarters of ~300 million: a $1.09
        # trillion market cap for a $1 billion company.
        # An EPS too coarse to referee can still veto: a one-cent EPS says
        # "hundreds of millions of shares", not which hundreds. A count within
        # 3x of it is left alone, and a fix that lands outside 3x is refused —
        # the neighbours can be the mis-scaled ones (Taboola's are, twice).
        coarse = ni / eps if ni and eps and ni / eps > 0 else None

        def near_coarse(v: float) -> bool:
            return coarse is not None and 1 / 3 <= v / coarse <= 3

        # Only for counts no company has: a neighbour majority can itself be the
        # mis-scaled side (Acorn Energy's quarters around 2015 are filed in
        # thousands), so the rule scales DOWN a count above 20 billion and does
        # nothing else. Lloyds' ~60 billion ordinary shares have neighbours of
        # the same size and never trigger it.
        if (fixed is None and not eps_confirms and not near_coarse(r["value"])
                and r["value"] > _IMPLAUSIBLE_SHARE_COUNT):
            try:
                ref = neighbours(date.fromisoformat(r["period_end"]), r["value"])
            except ValueError:
                ref = None
            if ref is not None and not 0.5 <= r["value"] / ref <= 2.0:
                fixed = _power_of_thousand_fix(r["value"], ref, _SHARE_SCALE_TOLERANCE)
                # The period's own EPS vetoes a fix it disagrees with, unless
                # the neighbours their own EPS confirm agree with the fix: then
                # the EPS is the broken figure (Taboola's Q3 2025 at $20.00).
                if fixed is not None and coarse is not None and not near_coarse(fixed):
                    if vouched and 0.5 <= fixed / vouched <= 2.0:
                        against_eps = True
                    else:
                        fixed = None
        # Last, a coarse EPS alone: a count a whole power of a thousand from one
        # it matches to the cent. Yum China's first 10-K has 363,758,219,000
        # shares for 2014 beside -$0.02 on a $7M loss, and nothing else to ask.
        # Down only, and from counts no company has: income is as often the
        # mis-scaled figure, and a count raised to match it is a wrong count.
        if (fixed is None and coarse_eps and coarse is not None and not near_coarse(r["value"])
                and r["value"] > _IMPLAUSIBLE_SHARE_COUNT):
            cand = _power_of_thousand_fix(r["value"], coarse, 3.0)
            if cand is not None and to_the_cent(ni, eps, cand):
                fixed = cand
        if fixed is None:
            out.append(r)
            continue
        power = round(math.log10(r["value"] / fixed) / 3)
        scale = f"/{1000 ** power:g}" if power > 0 else f"x{1000 ** -power:g}"
        note = " to its neighbours" if against_eps else ""
        out.append({**r, "value": fixed, "tag": f"{r.get('tag', '')} (rescaled {scale}{note})"})
    return out


def _drop_cover_page_periods(rows: list[dict], dei_fields: set[str]) -> list[dict]:
    """Remove periods that exist only because of a cover-page date.

    `dei:EntityCommonStockSharesOutstanding` is dated the day the filing was
    SIGNED, not the day the fiscal period ended. Treated like any other fact it
    invents a period: Lumentum gained quarters at 2025-10-28, 2026-01-27 and
    2026-04-30 holding one field each and no income statement at all.

    Across the platform 225,735 of 632,571 periods — 35.7%, touching 6,667
    symbols — were these. They put blank columns in statement charts and, worse,
    won `max(period_end)`, so a company's data looked a quarter fresher than the
    newest figures it had actually reported.

    A period is dropped only when EVERY field in it is a cover-page one. Where
    the same fact lands on a genuine period end alongside real statement lines,
    it is kept — the share count is wanted, just not as a period of its own.

    companyfacts dates the count only on the cover date, so dropping the period
    dropped the count: Fabrinet's 10-Q of 3 November 2026 counts 35,717,516
    shares on 23 October and findata kept serving the August cover, as for
    1,085 of 1,290 companies that had filed since mid-October. A cover-only row
    moves instead onto the latest real period of its type that ended up to
    `_COVER_LAG_DAYS` before it, which is the period its filing reports on
    (as `filing_xbrl.add_cover_shares` does), unless that period has the field
    already. Its `first_filed` stays the filing's, so nothing reads it earlier.
    """
    by_period: dict[tuple, list[dict]] = {}
    for r in rows:
        by_period.setdefault((r["period_end"], r["period_type"]), []).append(r)

    real = {k for k, group in by_period.items() if not all(r["field"] in dei_fields for r in group)}
    have = {(r["field"], r["period_end"], r["period_type"]) for k in real for r in by_period[k]}
    ends: dict[str, list[str]] = {}
    for end, ptype in real:
        ends.setdefault(ptype, []).append(end)
    out: list[dict] = []
    for key, group in by_period.items():
        if key in real:
            out.extend(group)
            continue
        cover, ptype = key
        before = [e for e in ends.get(ptype, ())
                  if 0 < _days(cover) - _days(e) <= _COVER_LAG_DAYS]
        if not before:
            continue
        end = max(before)
        for r in group:
            if (r["field"], end, ptype) not in have:
                have.add((r["field"], end, ptype))
                out.append({**r, "period_end": end})
    return out


#: How long after its period a filing's cover page may be dated: a 10-K is due
#: 60-90 days after the year ends, a late filer's later still.
_COVER_LAG_DAYS = 120


def _days(iso: str) -> int:
    from datetime import date

    return date.fromisoformat(iso).toordinal()


#: How far a derived value may sit from the reported one and still count as
#: confirming the identity. Half a percent absorbs rounding in filings that
#: report to the thousand; anything larger is a different quantity.
_IDENTITY_TOLERANCE = 0.005


#: How far apart two tags must be, on every period both report, before they
#: count as different concepts rather than two names for one figure.
_CONCEPT_TOLERANCE = 0.10


def _align_instants(best: dict, balance: set[str], sheets: set[tuple[str, str]]) -> None:
    """One balance-sheet figure per date, whichever period type it is filed under.

    A balance at 31 December is the same fact in a 10-Q's comparative and in
    the 10-K, and the one filed later is the better figure: a restatement, or a
    recast after a merger. Kept per period type, the two drifted apart — Banc of
    California's December 2022 quarter read $9.2B of assets from the 10-Q while
    its year read $41.2B from the 10-K recast to PacWest, and quarterly
    readers paired the old balance sheet with recast flows.

    A row `_prefer_primary_concept` chose beats a later one: otherwise a 10-Q
    repeating a year-end balance as total equity put it back over the 10-K's
    parent equity (INNOVATE's 2019 quarters, $100M of minority interest apart).
    So does, for the fields an equity roll-forward repeats, a row from a filing
    with that date's balance sheet (`sheets`: (date, filed) pairs reporting
    total assets), as `_from_balance_sheets` requires within one period type:
    INNOVATE's later 10-Qs label the repeats fiscal-year, which put them under
    the annual key where no balance sheet competed.
    """
    by_date: dict[tuple, list[tuple]] = defaultdict(list)
    for key in best:
        if key[0] in balance:
            by_date[(key[0], key[1])].append(key)
    for keys in by_date.values():
        if len(keys) < 2:
            continue
        latest = max((best[k] for k in keys), key=lambda r: (
            bool(r.get("primary")),
            r["field"] not in _ROLL_FORWARD or (r["period_end"], r["filed"]) in sheets,
            r["filed"]))
        for k in keys:
            if best[k] is not latest and best[k]["value"] != latest["value"]:
                best[k] = {**latest, "period_type": k[2]}


#: Balance-sheet figures an equity roll-forward repeats at earlier period ends.
_ROLL_FORWARD = frozenset({"stockholders_equity", "retained_earnings", "aoci", "minority_interest"})


def _from_balance_sheets(raw: list[dict]) -> list[dict]:
    """A balance-sheet figure from a balance sheet, where one reports it.

    The statement of stockholders' equity in every 10-Q and 10-K repeats the
    equity balances of earlier period ends, and after a merger or a de-SPAC
    it repeats them recast to the accounting acquirer. Filed later, those
    repetitions won the point-in-time dedupe, and a period ended up with the
    SPAC's assets and liabilities beside the merged company's equity (TMSWW,
    June 2025: $236.7M of assets and $14.1M of liabilities against $95.3M of
    equity) — 270 of the 321 equity figures the accuracy audit found to
    disagree with the filer's own balance sheet.

    So for the fields a roll-forward repeats, a row is kept only from a filing
    that also reports total assets for that date, wherever such a filing
    exists for the figure. A restated balance sheet is still a balance sheet:
    the 10-K restating last year reports last year's assets too. Where no
    filing does, the roll-forward value is all there is and stays.
    """
    sheets: dict[str, set[str]] = defaultdict(set)
    for r in raw:
        if r["field"] == "total_assets":
            sheets[r["period_end"]].add(r["filed"])
    anchored = {(r["field"], r["period_end"], r["period_type"]) for r in raw
                if r["field"] in _ROLL_FORWARD and r["filed"] in sheets.get(r["period_end"], ())}
    return [r for r in raw
            if r["field"] not in _ROLL_FORWARD
            or (r["field"], r["period_end"], r["period_type"]) not in anchored
            or r["filed"] in sheets.get(r["period_end"], ())]


#: A total below this share of its own contracts is one stream under the
#: total's tag, not a total with losses in it (Quest Patent: $1K beside $3.5M).
_TOTAL_FLOOR = 0.1
#: How often a total has to sit above the contract tags to be shown as one:
#: this many periods, and this share of those that give both. Kopin's `Revenues`
#: is one line of its sales that passed them in 6 periods of 50.
_ABOVE_PERIODS, _ABOVE_SHARE = 3, 0.15


def _is_the_total(raw: list[dict], derived_rows: list[dict], field: str, rule: dict) -> bool:
    """Whether this filer's `rule["tag"]` is its total even where the tags in
    `rule["total_over"]` are larger.

    The filer's own statements settle it where they can: costs plus operating
    income, or cost of revenue plus gross profit, give one of the two in more
    periods than the other. (Cannae's give the contract tag, although its
    `Revenues` is above it in half its periods.) Otherwise the total is above
    its parts in some periods and below them in others, by the losses it
    carries; a single stream filed under the total's tag never is above."""
    over = set(rule.get("total_over") or ())
    if not over:
        return False
    ours: dict[tuple, float] = {}
    parts: dict[tuple, float] = {}
    sums: dict[tuple, list[float]] = defaultdict(list)
    cost, profit = {}, {}
    for r in raw:
        key = (r["period_end"], r["period_type"], r["filed"])
        if r["field"] == field and r["tag"] == rule["tag"]:
            ours[key] = r["value"]
        elif r["field"] == field and r["tag"] in over:
            parts[key] = max(r["value"], parts.get(key, r["value"]))
        elif r["field"] == "cost_of_revenue":
            cost[key] = r["value"]
        elif r["field"] == "gross_profit":
            profit[key] = r["value"]
    for r in derived_rows:
        if r["field"] == field and not r.get("arithmetic"):
            sums[(r["period_end"], r["period_type"], r["filed"])].append(r["value"])
    for key in cost.keys() & profit.keys():
        sums[key].append(cost[key] + profit[key])

    both = {k for k in ours.keys() & parts.keys() if parts[k] > 0}
    below = {k for k in both if ours[k] < (1 - rule["within"]) * parts[k]}
    if not below:
        return False
    for_ours = for_parts = 0
    for k in below:
        for total in sums.get(k, ()):
            if abs(total - ours[k]) <= 0.005 * abs(ours[k]):
                for_ours += 1
            elif abs(total - parts[k]) <= 0.005 * parts[k]:
                for_parts += 1
    if for_ours or for_parts:
        return for_ours > for_parts
    periods = {k[:2] for k in both}
    above = {k[:2] for k in both if ours[k] > 1.01 * parts[k]}
    return len(above) >= _ABOVE_PERIODS and len(above) >= _ABOVE_SHARE * len(periods)


def _near_max_leads(raw: list[dict], near: dict[str, dict],
                    derived_rows: list[dict] = ()) -> set[int]:
    """ids of the rows a `near_max` rule lifts above the value ranking: per
    filing and period, the named tag where it is positive and within the
    margin of the largest candidate, or, for a filer whose named tag is shown
    to be its total (`_is_the_total`), wherever it is not a mere fraction."""
    if not near:
        return set()
    margin = {field: 1 - _TOTAL_FLOOR if _is_the_total(raw, derived_rows, field, rule) else rule["within"]
              for field, rule in near.items()}
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for r in raw:
        if r["field"] in near:
            groups[(r["field"], r["period_end"], r["period_type"], r["filed"])].append(r)
    leads: set[int] = set()
    for (field, *_), rows in groups.items():
        rule = near[field]
        top = max(r["value"] for r in rows)
        for r in rows:
            if r["tag"] == rule["tag"] and 0 < r["value"] and r["value"] >= (1 - margin[field]) * top:
                leads.add(id(r))
    return leads


def _prefer_primary_tag_quarters(best: dict, raw: list[dict], derived_rows: list[dict],
                                 max_select: set[str]) -> None:
    """Let the map's first-ranked tag win a quarter it only reports year-to-date.

    Derived quarters otherwise only fill gaps, so a lower-ranked tag's reported
    quarter beats the primary tag's differenced one. Usually harmless — the
    fallback means the same thing. Not for Teradata: it tags
    `ShareBasedCompensation` (the cash-flow line) only cumulatively, and
    `AllocatedShareBasedCompensationExpense` per quarter — a footnote slice of
    $17M against a $112M year. The slice won every Q2 and Q3, and TTM SBC read
    $67M against a filed $121M.

    The override must be earned per filer, as `_validated_derived` makes an
    identity earn its use: the two tags must disagree by more than
    `_CONCEPT_TOLERANCE` on EVERY period both report (Q1, the year), and there
    must be at least one. Where they agree, the fallback is the same figure and
    the filer's own discrete number stays — a differenced quarter carries
    rounding, and old filings difference into nonsense (a negative quarter of
    depreciation). `select: max` fields rank by value and are left to that rule.
    """
    reported: dict[tuple, float] = {}
    for r in sorted(raw, key=lambda x: x["filed"]):
        reported[(r["field"], r["tag"], r["period_end"], r["period_type"])] = r["value"]

    def different_concepts(field: str, a: str, b: str) -> bool:
        checks = 0
        for (f, tag, end, pt), va in reported.items():
            if f != field or tag != a:
                continue
            vb = reported.get((field, b, end, pt))
            if vb is None:
                continue
            checks += 1
            if abs(va - vb) <= _CONCEPT_TOLERANCE * max(abs(va), abs(vb), 1.0):
                return False
        return checks > 0

    verdicts: dict[tuple, bool] = {}
    for r in sorted((d for d in derived_rows if d.get("arithmetic")), key=lambda x: x["filed"]):
        if r["field"] in max_select or (r["field"] in _NON_NEGATIVE and r["value"] < 0):
            continue
        key = (r["field"], r["period_end"], r["period_type"])
        cur = best.get(key)
        if cur is None or cur.get("arithmetic") or r["tag_rank"] >= cur["tag_rank"]:
            continue
        pair = (r["field"], r["tag"], cur["tag"])
        if pair not in verdicts:
            verdicts[pair] = different_concepts(*pair)
        if verdicts[pair]:
            best[key] = r


#: Fields whose fallback tags differ from the first by a quantity the filer
#: also reports: where that quantity is nonzero for a period, the first-ranked
#: tag is the only right one (see `_prefer_primary_concept`).
_CONCEPT_WITNESS = {"stockholders_equity": "minority_interest"}


#: Fallback tags that are another concept whenever they differ at all, so no
#: proof by margin is needed: the cash-flow statement's total with restricted
#: cash is cash plus restricted cash. Astera Labs' later 10-Qs repeat it for
#: earlier quarters ($141.5M against $140.4M of balance-sheet cash at
#: September 2025), and being filed later it replaced the balance-sheet line:
#: 0.8% apart, under the 10% proof, at 922 companies since 2023.
_ALWAYS_ANOTHER_CONCEPT = {("cash_and_equivalents", _CASH_TOTAL)}


def _prefer_primary_concept(best: dict, raw: list[dict], fields: dict[str, set[str]]) -> None:
    """Keep a field on the map's first-ranked concept where the filer proves the
    lesser tag is a different one.

    Only for `fields` (registry `primary_concept: [tags]`), and only over the
    fallback tags listed there, which are known to be other concepts. Applied
    to every field and tag, it took two tags merely
    disagreeing once as proof, and pinned the first tag's stale row over later
    restatements: Hayward's interest expense read -$0.4M from a negative
    component line against $51.4M of `InterestExpenseDebt`, and T3 Defense's
    diluted shares the 14.0M from before its reverse split against 1.75M.

    A later filing wins the point-in-time dedupe even from a lesser tag, so that
    a restatement replaces the number it corrects. But some fallbacks are not
    another name for the figure: `StockholdersEquityIncludingPortionAttributable
    ToNoncontrollingInterest` is total equity, `ProfitLoss` is income including
    minority interests. Later 10-Qs repeat the old total-equity balance in the
    equity roll-forward, which made it the latest filing: NuScale's June 2023
    equity read $224.2M, its total, against $110.1M attributable to
    shareholders — book value, P/B and ROE off by 2x, for 585 companies.

    The proof is the filer's own: one filing reporting both tags for the same
    period with different values. Then the first-ranked tag's latest value wins
    every period it reports. Without such a filing nothing changes, so a
    restatement under a lesser tag still supersedes. A row chosen here is
    marked `primary`, so `_align_instants` keeps it across period types.
    """
    by_filing: dict[tuple, dict[str, float]] = defaultdict(dict)
    # (field, period_end, period_type) -> tag -> that tag's latest-filed row
    latest: dict[tuple, dict[str, dict]] = defaultdict(dict)
    for r in sorted(raw, key=lambda x: x["filed"]):
        if r["field"] not in fields:
            continue
        filing = (r["field"], r["period_end"], r["period_type"], r["filed"])
        by_filing[filing][r["tag"]] = r["value"]
        latest[(r["field"], r["period_end"], r["period_type"])][r["tag"]] = r
    distinct: set[tuple[str, str, str]] = set()
    for (field, *_), tags in by_filing.items():
        names = list(tags)
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                va, vb = tags[a], tags[b]
                if abs(va - vb) > _CONCEPT_TOLERANCE * max(abs(va), abs(vb), 1.0):
                    distinct.update({(field, a, b), (field, b, a)})
    for key, cur in list(best.items()):
        field, period_end, period_type = key
        if cur["tag"] not in fields.get(field, ()) or cur.get("arithmetic"):
            continue
        # The second proof: the filer's own figure for what separates the two.
        # Minority interest reported for the period means total equity is not
        # parent equity, even where no single filing shows both tags — 149
        # periods at 33 companies served total equity that way.
        witness = _CONCEPT_WITNESS.get(field)
        w = best.get((witness, period_end, period_type)) if witness else None
        witnessed = w is not None and abs(w["value"]) > 0
        other = (field, cur["tag"]) in _ALWAYS_ANOTHER_CONCEPT
        better = [r for t, r in latest.get(key, {}).items()
                  if r["tag_rank"] < cur["tag_rank"]
                  and (witnessed or (field, t, cur["tag"]) in distinct
                       or (other and r["value"] != cur["value"]))]
        if better:
            best[key] = {**min(better, key=lambda r: r["tag_rank"]), "primary": True}


def _zero_revenue_beside_its_cost(best: dict) -> None:
    """Drop a revenue of zero where the same period has a cost of revenue.

    CleanSpark's FY2026 10-K tags `Revenues` 0 for the year while its statement
    reads "Bitcoin mining revenue, net $576,534" (thousands) beside $342.3M of
    cost of revenues. Served, the zero was the year's revenue; worse, as a
    reported figure it contradicted `CostsAndExpenses + OperatingIncomeLoss`
    and so discarded that identity for every quarter it had recovered. Without
    the zero, the identity is checked on the other periods and fills the year.

    A zero stands beside no cost of revenue (a pre-revenue company's figure),
    and where the filer's gross profit is minus that cost: a gross loss equal
    to the cost is the filer's own statement that it sold nothing (Clearone,
    Lomond and others, quarters of cost with no sales). Hammer's July 2024
    quarter is the other case: $0 of revenue beside $2.4M of cost and $0.9M of
    gross profit."""
    for (field, pe, pt), r in list(best.items()):
        if field != "revenue" or r["value"] != 0:
            continue
        cost = best.get(("cost_of_revenue", pe, pt))
        if cost is None or cost["value"] <= 0:
            continue
        gp = best.get(("gross_profit", pe, pt))
        if gp is not None and abs(gp["value"] + cost["value"]) <= (
                _IDENTITY_TOLERANCE * cost["value"]):
            continue
        del best[(field, pe, pt)]


def _validated_derived(best: dict, derived_rows: list[dict],
                       verify_fields: set[str]) -> list[dict]:
    """Keep derived rows, verifying the ones that are identities rather than sums.

    Two different things share the `components` mechanism, and only one of them
    can be wrong:

    * A SUM decomposes a field into its own parts — `Depreciation +
      AmortizationOfIntangibleAssets` is depreciation and amortisation, by
      definition. Nothing to verify; the parts are the whole.
    * An IDENTITY rearranges the income statement to recover a field that was
      never tagged — `CostsAndExpenses + OperatingIncomeLoss` for revenue. Its
      truth depends on how the filer scoped `CostsAndExpenses`, which varies.

    Fields in `verify_fields` are identities and must earn their use per filer.

    A component identity is an accounting assumption, and filers do not all tag
    to it. `CostsAndExpenses + OperatingIncomeLoss` recovers revenue for
    CleanSpark exactly, 30 periods out of 30 — but for Marvell the same
    arithmetic lands almost exactly half the true figure, because Marvell's
    `CostsAndExpenses` excludes cost of revenue, making the identity yield gross
    profit instead. Marvell is unharmed today only because it reports revenue
    directly and reported values win.

    That safety is accidental, and the combination that breaks it is ordinary:
    a filer who tags like Marvell and has a gap like CleanSpark would be served
    gross profit labelled as revenue, with nothing to signal it.

    So the identity has to earn its use per company and per field. Where the
    filer reports the field directly for some periods, those periods are the
    test: every overlap must agree, and there must be at least one, or the
    derived values for that field are discarded entirely. A company that never
    reports the field offers no way to check the assumption, so the assumption
    is not made.
    """
    by_field: dict[str, list[dict]] = {}
    for r in derived_rows:
        by_field.setdefault(r["field"], []).append(r)

    out: list[dict] = [r for r in derived_rows if r.get("arithmetic")]
    for field, rows in by_field.items():
        rows = [r for r in rows if not r.get("arithmetic")]
        if not rows:
            continue
        if field not in verify_fields:
            out.extend(rows)   # a sum of parts needs no proof
            continue
        checks = agreements = 0
        for r in rows:
            reported = best.get((field, r["period_end"], r["period_type"]))
            if reported is None:
                continue
            checks += 1
            denom = max(abs(reported["value"]), 1.0)
            if abs(r["value"] - reported["value"]) / denom <= _IDENTITY_TOLERANCE:
                agreements += 1
        # Every overlap must agree, and silence is not consent: with no overlap
        # at all there is no evidence the identity applies to this filer.
        if checks > 0 and agreements == checks:
            out.extend(rows)
    return out


def _fetch(cik: str) -> dict:
    # Route through sec._get so companyfacts fetches share the throttle + retry.
    from src.ingest import sec

    url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik.zfill(10)}.json"
    return json.loads(sec._get(url))


if __name__ == "__main__":
    cik = sys.argv[1] if len(sys.argv) > 1 else "0000320193"
    rows = standardize_company(_fetch(cik))
    latest_annual = [r for r in rows if r["period_type"] == "annual"]
    latest_annual.sort(key=lambda r: r["period_end"])
    print(f"{len(rows)} standardized rows; latest annual by field:")
    seen = {}
    for r in latest_annual:
        seen[r["field"]] = r
    for field, r in sorted(seen.items()):
        print(f"  {field:24} {r['period_end']}  {r['value']:>18,.0f}  <- {r['tag']}")
