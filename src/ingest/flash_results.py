"""A quarter's results from the earnings release, minutes after it is filed.

A company's numbers reach the SEC twice. The earnings release — an 8-K under
Item 2.02, its press release attached as EX-99.1 — is accepted within minutes
of the announcement: Micron's fiscal 2026 fourth quarter was on EDGAR at 4:02pm
ET on 30 September, two minutes after the close. The 10-Q or 10-K that carries
the same quarter as tagged XBRL follows one to six weeks later. Until now
findata waited for the second, so a company that had reported read as a
quarter behind for a month.

This reads the first. Press-release tables are untagged HTML, so nothing is
taken on the strength of the parse — every value must pass a check against
figures the company has ALREADY filed:

1. **The year-ago column.** A release prints the same quarter a year earlier
   beside the new one. The row is used only if one of its figures equals the
   filed year-ago quarter, at one scale (units, thousands, millions). That
   proves the row, the column and the scale in one test.
2. **The year-to-date identity.** Where the release prints a six-, nine- or
   twelve-month column, the quarters already filed this fiscal year plus the
   new one must equal it. Among several candidates — Micron prints GAAP and
   non-GAAP side by side — this picks the one that is the filed accounting.
3. **Per-share figures** must equal net income over the latest diluted share
   count, within a few percent.

A value is written only when exactly one candidate survives. The rows carry the
8-K's accession as their tag and its date as `filed`; when the 10-Q or 10-K
arrives its XBRL figure is filed later and supersedes them (readers take the
latest filing), so this never has to be undone.

CLI:  python -m src.ingest.flash_results MU            (latest release)
      python -m src.ingest.flash_results MU 0000723125-26-000018
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from src.ingest.earnings_release import SCALES, _label, parse_number, parse_tables

#: The release lines read, by registry field. Liberal on purpose: the gates
#: judge the numbers, and a label that matches the wrong line fails them.
FIELDS: dict[str, re.Pattern] = {
    "revenue": re.compile(
        r"^(total\s+)?(net\s+)?(revenues?|sales)(,\s*net)?$|^total\s+net\s+(revenues?|sales)$"
        r"|^(total\s+)?net\s+operating\s+revenues?$"
    ),
    "cost_of_revenue": re.compile(
        r"^(total\s+)?cost\s+of\s+(goods\s+sold|revenues?|sales|products?\s+sold)$"
    ),
    "gross_profit": re.compile(r"^(gaap\s+)?gross\s+(profit|margin)$"),
    "research_and_development": re.compile(r"^research\s+and\s+development(\s+expenses?)?$"),
    "selling_general_admin": re.compile(
        r"^selling,?\s+general,?\s+and\s+administrative(\s+expenses?)?$"
    ),
    "operating_income": re.compile(
        r"^(gaap\s+)?(total\s+)?(operating\s+income|income\s+from\s+operations)(\s*\(loss\))?$"
        r"|^(operating\s+)?(income|loss)\s*\((loss|income)\)\s+from\s+operations$"
        r"|^operating\s+(income\s*)?\(loss\)(\s+income)?$"
    ),
    "net_income": re.compile(
        r"^(gaap\s+)?net\s+(income|earnings)(\s*(/\s*)?\(\s*loss\s*\))?"
        r"(\s+attributable\s+to\s+(?!.*non-?controlling).+)?$"
        r"|^net\s+\(loss\)\s+(income|earnings)$|^net\s+loss$"
    ),
    "eps_diluted": re.compile(
        r"^diluted$|^diluted\s+(net\s+)?(earnings|income|\(loss\)\s+income|income\s+\(loss\))"
        r"(\s+\(loss\))?\s+per\s+(common\s+)?share$"
        r"|^(net\s+)?(earnings|income)(\s+\(loss\))?\s+per\s+(common\s+)?share[\s,-]+diluted$"
    ),
}
PER_SHARE = {"eps_diluted"}

#: Balance-sheet lines: instants, so the gate is the prior column — the last
#: quarter end or the year-ago one — matching what is already filed for it.
BALANCE: dict[str, re.Pattern] = {
    "cash_and_equivalents": re.compile(r"^cash\s+and\s+(cash\s+)?equivalents$"),
    "short_term_investments": re.compile(
        r"^short[\s-]+term\s+(investments|marketable\s+securities)$|^marketable\s+securities$"
    ),
    "receivables": re.compile(
        r"^(accounts\s+)?receivables?(,\s*net)?$|^accounts\s+receivable(,\s*net)?$"
    ),
    "inventory": re.compile(r"^inventor(y|ies)$"),
    "current_assets": re.compile(r"^total\s+current\s+assets$"),
    "ppe_net": re.compile(r"^property,?\s+plant,?\s+and\s+equipment(,\s*net)?$"),
    "goodwill": re.compile(r"^goodwill$"),
    "total_assets": re.compile(r"^total\s+assets$"),
    "payables": re.compile(r"^accounts\s+payable(\s+and\s+accrued\s+expenses)?$"),
    "current_liabilities": re.compile(r"^total\s+current\s+liabilities$"),
    "debt_noncurrent": re.compile(
        r"^long[\s-]+term\s+debt(,\s*net)?(\s+less\s+current\s+portion)?$"
    ),
    "total_liabilities": re.compile(r"^total\s+liabilities$"),
    # "Total equity" includes any minority interest; the gate refuses it then,
    # because its prior column will not equal the filed parent's equity.
    "stockholders_equity": re.compile(
        r"^total\s+([a-z.&]+\s+)*(stockholders|shareholders|shareowners)['’]?\s+equity$"
        r"|^total\s+equity$"
    ),
}

#: Cash-flow lines. Releases print them year to date, and a few always
#: positive in the registry (capex, buybacks, dividends) are printed as outflows.
CASHFLOW: dict[str, re.Pattern] = {
    "operating_cash_flow": re.compile(r"^net\s+cash\b.*\boperating\s+activities$"),
    "investing_cash_flow": re.compile(r"^net\s+cash\b.*\binvesting\s+activities$"),
    "financing_cash_flow": re.compile(r"^net\s+cash\b.*\bfinancing\s+activities$"),
    "capex": re.compile(
        r"^(expenditures\s+for|purchases?\s+of|payments?\s+for)\s+property,?\s+(plant,?\s+)?and\s+equipment$|^capital\s+expenditures$"
    ),
    "depreciation_amortization": re.compile(
        r"^depreciation(\s+expense)?\s+and\s+amortization(\s+of\s+intangible\s+assets)?$"
    ),
    # Not stock-based compensation: Alphabet's release line ran 0.5% from the
    # filed concept. It arrives with the 10-Q; nothing waits on it.
}
ABS_FIELDS = {"capex"}


def _numbers(row: list[str]) -> list[float]:
    """The figures in a row, without its percentages. Nike's balance sheet has
    a "% Change" column whose "%" sits in a cell of its own, so a 5% change
    read as a figure of 5 — and scaled, as $5M of current assets."""
    cells = [c.strip() for c in row]
    out: list[float] = []
    for i, c in enumerate(cells):
        v = parse_number(c)
        if v is None:
            continue
        nxt = next((x for x in cells[i + 1 :] if x), "")
        if nxt.startswith("%"):
            continue
        out.append(v)
    return out


_MONTHS = (
    "january february march april may june july august september october november december"
).split()
_HEADER_ROWS = 6


_ORDINAL = {1: "first", 2: "second", 3: "third", 4: "fourth"}


def names_period(
    header: str, period_end: date, fiscal_quarter: int | None = None, fiscal_year: int | None = None
) -> bool:
    """Whether a table's header names `period_end`.

    By date — month, day and year, which releases split across rows ("Three
    Months Ended September 30," over "2026 | 2025") and spell out or abbreviate;
    Micron prints "September 3,2026", which must not read as September 30 — or,
    where the company's fiscal quarter is known, by its name: Everpure heads its
    columns "Second Quarter of Fiscal 2027" and prints no date at all.
    """
    text = " " + re.sub(r"[^a-z0-9]+", " ", header.lower()) + " "
    if f" {period_end.year} " in text:
        month = _MONTHS[period_end.month - 1]
        names = {month, month[:3], month[:4]}  # "Sept." is common
        if re.search(rf" (?:{'|'.join(names)}) {period_end.day} ", text):
            return True
    if not (fiscal_quarter and fiscal_year):
        return False
    n, fy, yy = fiscal_quarter, str(fiscal_year), str(fiscal_year)[2:]
    if not (f" {fy} " in text or f"fy{yy}" in text or f" {yy} " in text):
        return False
    return bool(
        re.search(
            rf" {_ORDINAL[n]} (?:fiscal )?quarter | q{n} | fq{n} | {n}q{yy} | q{n}{yy} | {n}q ",
            text,
        )
    )


@dataclass
class History:
    """What the company has already filed, for the gates."""

    quarterly: dict[str, dict[date, float]] = field(default_factory=dict)
    annual: dict[str, dict[date, float]] = field(default_factory=dict)
    shares_diluted: float | None = None

    def year_ago(self, fld: str, end: date) -> float | None:
        best, gap = None, None
        for d, v in self.quarterly.get(fld, {}).items():
            g = abs((end - d).days - 365)
            if g <= 20 and (gap is None or g < gap):
                best, gap = v, g
        return best

    def year_ago_ytd(self, fld: str, end: date, n: int) -> float | None:
        """The prior fiscal year's figure for its first `n` quarters."""
        if n == 4:
            prior = [v for d, v in self.annual.get(fld, {}).items() if 340 <= (end - d).days <= 390]
            return prior[0] if prior else None
        start = self.fiscal_year_start(end - timedelta(days=364))
        if start is None:
            return None
        qs = sorted(
            (d, v)
            for d, v in self.quarterly.get(fld, {}).items()
            if start < d < end - timedelta(days=300)
        )
        return sum(v for _, v in qs[:n]) if len(qs) >= n else None

    def fiscal_year_start(self, end: date) -> date | None:
        """The end of the fiscal year before the one `end` falls in."""
        ends = sorted({d for v in self.annual.values() for d in v})
        prior = [d for d in ends if d < end - timedelta(days=20)]
        if not prior:
            return None
        last = prior[-1]
        # A year end more than a year back means a whole fiscal year has passed
        # since: step forward by years until the one just before `end`.
        while (end - last).days > 380:
            last = last + timedelta(days=364)
        return last

    def ytd_before(self, fld: str, end: date) -> tuple[float, int] | None:
        """Filed quarters of `end`'s fiscal year before it: (sum, how many)."""
        start = self.fiscal_year_start(end)
        if start is None:
            return None
        qs = [
            v
            for d, v in self.quarterly.get(fld, {}).items()
            if start < d < end - timedelta(days=20)
        ]
        return sum(qs), len(qs)


@dataclass
class Result:
    period_end: date
    quarter: dict[str, float] = field(default_factory=dict)
    #: Fiscal-year totals, written only for a fourth quarter whose year column
    #: the identity confirmed.
    annual: dict[str, float] = field(default_factory=dict)
    rejected: dict[str, str] = field(default_factory=dict)
    fiscal_quarter: int | None = None


def _close(a: float, b: float, tol: float) -> bool:
    return abs(a - b) <= tol


def _tol(scale: float, ref: float, per_share: bool) -> float:
    if per_share:
        return 0.011
    return max(0.6 * scale, 0.0005 * abs(ref))


_GAAP_DILUTED_COUNT = re.compile(
    r"^(weighted[\s-]+average\s+)?shares\s+used\b(?!.*non-?gaap).*\bdiluted\b"
    r"|^weighted[\s-]+average\b(?!.*non-?gaap).*\bdiluted\b.*\bshares\b"
)


#: A heading over Basic and Diluted count rows ("Weighted-average shares used
#: in computing net income (loss) per share:").
_COUNT_HEADING = re.compile(
    r"^(weighted[\s-]+average\s+)?(common\s+)?shares\s+used\b(?!.*non-?gaap)"
    r"|^weighted[\s-]+average\s+(common\s+)?shares\b(?!.*non-?gaap)"
)


def _release_counts(tables) -> list[float]:
    """The first figure of each GAAP diluted share-count row: the quarter's.
    The row is named as one, or is a "Diluted" row under a count heading."""
    out = []
    for t in tables:
        under = False
        for row in t:
            label, nums = _label(row), _numbers(row)
            if not nums:
                under = bool(_COUNT_HEADING.match(label))
                continue
            if (_GAAP_DILUTED_COUNT.match(label) or (under and label == "diluted")) and nums[0] > 0:
                out.append(nums[0])
    return out


def _quarter_beside_both_years(
    vals: list[float], year_ago: float | None, year: float | None, prior: float | None,
    scale: float,
) -> float | None:
    """A fourth quarter's row holding this year and last as their 10-Ks filed
    them: the two figures left are the quarter and the year-ago quarter, told
    apart by which sits within 10% of the year-ago quarter on file. None unless
    exactly one does."""
    if year_ago is None or year is None or prior is None:
        return None
    rest = [v for v in vals
            if not _close(v, year, max(2.0 * scale, 1e-6 * abs(year)))
            and not _close(v, prior, max(2.0 * scale, 1e-6 * abs(prior)))]
    if len(vals) != 4 or len(rest) != 2:
        return None
    near = [abs(v - year_ago) <= 0.1 * abs(year_ago) for v in rest]
    if near.count(True) != 1:
        return None
    return rest[near.index(False)]


def extract(tables: list[list[list[str]]], period_end: date, hist: History) -> Result:
    """The quarter ending `period_end`, every field that passes the gates."""

    # Nothing at the period being read counts as filed: a re-run would find its
    # own earlier answer there and refuse every figure as already known.
    def before(d: dict) -> dict:
        return {
            f: {e: v for e, v in by.items() if abs((e - period_end).days) > 10}
            for f, by in d.items()
        }

    # The year a 10-K has since filed for this period, where a re-read finds one.
    year_filed = {f: v for f, by in hist.annual.items() for e, v in by.items()
                  if abs((e - period_end).days) <= 10}
    hist = History(before(hist.quarterly), before(hist.annual), hist.shares_diluted)
    res = Result(period_end)
    ytd_n = hist.ytd_before("revenue", period_end)
    res.fiscal_quarter = (ytd_n[1] + 1) if ytd_n else None
    is_q4 = res.fiscal_quarter == 4
    start = hist.fiscal_year_start(period_end)
    # A fiscal year is named for the year it ends in: the year end after `start`.
    fiscal_year = (start + timedelta(days=364)).year if start else None
    named = [
        t
        for t in tables
        if names_period(
            " ".join(" ".join(r) for r in t[:_HEADER_ROWS]),
            period_end,
            res.fiscal_quarter,
            fiscal_year,
        )
    ]

    for fld, pattern in FIELDS.items():
        per_share = fld in PER_SHARE
        year_ago = hist.year_ago(fld, period_end)
        filed_values = list(hist.quarterly.get(fld, {}).values()) + list(
            hist.annual.get(fld, {}).values()
        )
        ytd = hist.ytd_before(fld, period_end)
        prior_year = hist.year_ago_ytd(fld, period_end, 4) if is_q4 else None
        candidates: set[float] = set()
        confirmed: dict[float, float | None] = {}
        for t in named:
            for row in t:
                if not pattern.match(_label(row)):
                    continue
                nums = _numbers(row)
                if len(nums) < 2:
                    continue
                for scale in (1.0,) if per_share else SCALES:
                    vals = [n * scale for n in nums]
                    if year_ago is None or not any(
                        _close(v, year_ago, _tol(scale, year_ago, per_share)) for v in vals
                    ):
                        # The 10-K restated the year-ago quarter: CrowdStrike's
                        # fiscal 2025 Q4 is on file as -$88.3M, its release
                        # printed -$86.3M. Both years in the row, each its
                        # 10-K's to the dollar, prove the row instead.
                        q = (_quarter_beside_both_years(vals, year_ago, year_filed.get(fld),
                                                        prior_year, scale)
                             if is_q4 and not per_share else None)
                        if q is not None:
                            confirmed[round(q, 4)] = year_filed[fld]
                        continue
                    tol = _tol(scale, year_ago, per_share)
                    others = [v for v in vals if not _close(v, year_ago, tol)]
                    # Confirmation is tried on every figure but the year-ago
                    # one, filed or not: a quarter can equal the one before it
                    # (Lumentum's SG&A, $91.2M twice), and setting it aside as
                    # "already filed" left the year's total as the only figure.
                    if not per_share and ytd and ytd[1] > 0:
                        for c in others:
                            for y in others:
                                if y != c and _close(
                                    ytd[0] + c, y, max(2.0 * scale, 1e-6 * abs(y))
                                ):
                                    confirmed[round(c, 4)] = y
                    # A fourth quarter whose filed quarters no longer add up to
                    # the year: the 10-K revised them. CrowdStrike's restated
                    # first three plus the release's $38.7M missed its year by
                    # $20.7M; the release's year column is the 10-K's -$162.5M
                    # to the dollar, which proves the row, and so its quarter.
                    y0 = year_filed.get(fld)
                    if is_q4 and not per_share and y0 is not None and not confirmed:
                        for c in others:
                            if any(_close(c, f, tol) for f in filed_values):
                                continue
                            for y in others:
                                if y != c and _close(y, y0, max(2.0 * scale, 1e-6 * abs(y0))):
                                    confirmed[round(c, 4)] = y
                    for c in others:
                        if not any(_close(c, f, tol) for f in filed_values):
                            candidates.add(round(c, 4))
        if per_share:
            ni, shares = res.quarter.get("net_income"), hist.shares_diluted
            if ni is not None and shares:
                implied = ni / shares
                near = sorted(
                    (abs(c - implied), c)
                    for c in candidates
                    if abs(c - implied) <= max(0.02, 0.03 * abs(implied))
                )
                # GAAP and non-GAAP EPS can sit within 3% of each other (Micron:
                # $32.87 and $33.42 against an implied $32.93), so the nearer
                # wins — but only when it is clearly the nearer.
                if len(near) > 1 and near[1][0] < 2 * near[0][0] + 0.005:
                    near = near[:0]
                confirmed = {c: None for _, c in near[:1]}
            if ni is not None and not confirmed:
                # The latest count on file can be a later quarter's after the
                # count moved (Lumentum: 101.7M against the 84.6M its fourth
                # quarter was computed on). The release's own GAAP diluted
                # count, first column, divides its net income to the cent.
                hits = {
                    c
                    for n in _release_counts(tables)
                    for s in SCALES
                    for c in candidates
                    if abs(c - ni / (n * s)) <= max(0.005, 0.005 * abs(ni / (n * s)))
                }
                if len(hits) == 1:
                    confirmed = {hits.pop(): None}
        pick = None
        if len(confirmed) == 1:
            pick = next(iter(confirmed))
        elif not confirmed and len(candidates) == 1 and not per_share:
            # Unconfirmed, so it must at least be the size of one of this
            # company's quarters — a year or year-to-date total is not.
            only = next(iter(candidates))
            recent = sorted(hist.quarterly.get(fld, {}).items())[-4:]
            scale_ = sum(abs(v) for _, v in recent) / len(recent) if recent else 0
            if not scale_ or 0.2 * scale_ <= abs(only) <= 2.5 * scale_:
                pick = only
        if pick is None:
            res.rejected[fld] = (
                "no row matched the filed year-ago quarter"
                if not candidates
                else f"ambiguous: {sorted(candidates)[:4]}"
            )
            continue
        res.quarter[fld] = pick
        if is_q4 and confirmed.get(pick) is not None:
            res.annual[fld] = confirmed[pick]

    _extract_balance(named, hist, res)
    _extract_cashflow(named, hist, res)
    return res


def _rows(tables, pattern):
    for t in tables:
        for row in t:
            if pattern.match(_label(row)):
                nums = _numbers(row)
                if len(nums) >= 2:
                    yield nums


def _unique(found: set[float], res: Result, fld: str) -> float | None:
    if len(found) == 1:
        return next(iter(found))
    res.rejected[fld] = (
        "no row matched a filed figure" if not found else f"ambiguous: {sorted(found)[:4]}"
    )
    return None


def _extract_balance(tables, hist: History, res: Result) -> None:
    """Instants at the quarter end. A row counts when another of its columns
    equals a balance already filed for this company — the last quarter end or
    the year-ago one — and the one figure that matches nothing filed is new."""
    for fld, pattern in BALANCE.items():
        filed = list(hist.quarterly.get(fld, {}).values()) + list(hist.annual.get(fld, {}).values())
        if not filed:
            continue
        found: set[float] = set()
        unchanged: set[float] = set()
        for nums in _rows(tables, pattern):
            for scale in SCALES:
                vals = [n * scale for n in nums]
                known = [v for v in vals if any(_close(v, f, _tol(scale, f, False)) for f in filed)]
                if not known:
                    continue
                fresh = {round(v, 2) for v in vals if v not in known}
                found |= fresh
                # Every column filed and all equal: the line did not move
                # (Micron's goodwill, $1,150M at every date).
                if not fresh and len({round(v, 2) for v in vals}) == 1:
                    unchanged.add(round(vals[0], 2))
        if not found and len(unchanged) == 1:
            found = unchanged
        # A balance moves, but not by a factor of five in a quarter: anything
        # further from the last filed figure is a different line or a percent.
        latest = max(hist.quarterly.get(fld, {}).items(), default=None)
        if latest and latest[1]:
            ref = abs(latest[1])
            found = {v for v in found if 0.2 * ref <= abs(v) <= 5 * ref}
        pick = _unique(found, res, fld)
        if pick is not None:
            res.quarter[fld] = pick
            if res.fiscal_quarter == 4:
                res.annual[fld] = pick


def _extract_cashflow(tables, hist: History, res: Result) -> None:
    """Cash flows, printed year to date. The year-ago year-to-date figure must
    match what is filed; the quarter is then the new year-to-date figure less
    the quarters this fiscal year already filed."""
    n = res.fiscal_quarter
    if not n:
        return
    for fld, pattern in CASHFLOW.items():
        sign = abs if fld in ABS_FIELDS else (lambda v: v)
        ago = hist.year_ago_ytd(fld, res.period_end, n)
        ytd = hist.ytd_before(fld, res.period_end)
        if ago is None or ytd is None or ytd[1] != n - 1:
            continue
        found: set[float] = set()
        for nums in _rows(tables, pattern):
            for scale in SCALES:
                vals = [sign(x * scale) for x in nums]
                if not any(_close(v, ago, _tol(scale, ago, False)) for v in vals):
                    continue
                found |= {round(v, 2) for v in vals if not _close(v, ago, _tol(scale, ago, False))}
        # A release that also prints the quarter alone offers it beside the
        # year to date; only the year-to-date figure completes the identity
        # with the filed quarters, and the quarter alone equals it minus them.
        if len(found) > 1:
            found = {v for v in found if round(v - ytd[0], 2) in found} or found
        pick = _unique(found, res, fld)
        if pick is None:
            continue
        res.quarter[fld] = round(pick - ytd[0], 2)
        if n == 4:
            res.annual[fld] = pick


# ------------------------------------------------------------------------ I/O


def history(ch, cik: int) -> History:  # pragma: no cover - needs ClickHouse
    rows = ch.query(
        "SELECT field, period_type, period_end, argMax(value, filed) FROM financials_std FINAL "
        "WHERE cik = {cik:UInt64} AND field IN {f:Array(String)} AND period_end >= today() - 900 "
        "GROUP BY field, period_type, period_end",
        parameters={
            "cik": cik,
            "f": list(FIELDS) + list(BALANCE) + list(CASHFLOW) + ["shares_diluted"],
        },
    ).result_rows
    h = History()
    shares: dict[date, float] = {}
    for fld, ptype, end, value in rows:
        if fld == "shares_diluted":
            if ptype == "quarterly":
                shares[end] = value
            continue
        (h.quarterly if ptype == "quarterly" else h.annual).setdefault(fld, {})[end] = value
    if shares:
        h.shares_diluted = shares[max(shares)]
    return h


def target_period(ch, cik: int, filed: date, hist: History) -> date | None:  # pragma: no cover
    """The quarter a release filed on `filed` reports: the projected one if we
    projected it, else the quarter after the last one filed."""
    from src.ingest.earnings_dates import _next_period

    rows = ch.query(
        "SELECT period_end FROM earnings_projections FINAL WHERE cik = {cik:UInt64} "
        "AND period_end < {f:Date} AND period_end > {lo:Date} ORDER BY period_end DESC LIMIT 1",
        parameters={"cik": cik, "f": filed, "lo": filed - timedelta(days=120)},
    ).result_rows
    if rows:
        return rows[0][0]
    ends = sorted(hist.quarterly.get("revenue", {}) or hist.quarterly.get("net_income", {}))
    if not ends:
        return None
    nxt = _next_period(ends)
    return nxt if nxt < filed else None


def rows_for(res: Result, symbols: list[str], cik: int, accession: str, filed: date) -> list[dict]:
    """financials_std rows, under every ticker the issuer lists."""

    def statement(fld: str) -> str:
        return "balance" if fld in BALANCE else "cashflow" if fld in CASHFLOW else "income"

    fy = res.period_end.year
    fp = f"Q{res.fiscal_quarter}" if res.fiscal_quarter else ""
    out = []
    for sym in symbols:
        for ptype, values in (("quarterly", res.quarter), ("annual", res.annual)):
            for fld, v in values.items():
                out.append(
                    {
                        "cik": cik,
                        "symbol": sym,
                        "field": fld,
                        "statement": statement(fld),
                        "period_end": res.period_end.isoformat(),
                        "period_type": ptype,
                        "fy": fy,
                        "fp": "FY" if ptype == "annual" else fp,
                        "filed": filed.isoformat(),
                        "first_filed": filed.isoformat(),
                        "value": float(v),
                        "tag": f"8-K:{accession}",
                        "tag_rank": 0,
                    }
                )
    return out


def ingest(
    ch, cik: int, accession: str, filed: date, symbols: list[str], data_dir: str, as_of: str
) -> Result | None:  # pragma: no cover - network
    """Read one release, write what passes, load it. None when the quarter
    could not be placed."""
    from pathlib import Path

    import polars as pl

    from src.ingest import sec
    from src.ingest.earnings_release import _exhibit_urls
    from src.load import clickhouse

    hist = history(ch, cik)
    end = target_period(ch, cik, filed, hist)
    if end is None:
        return None
    bronze = Path(data_dir) / "bronze" / "edgar" / "earnings_release" / f"dt={as_of}"
    bronze.mkdir(parents=True, exist_ok=True)
    tables = []
    for n, url in enumerate(_exhibit_urls(cik, accession)[:2], start=1):
        path = bronze / f"{cik}-{accession}-{n}.htm"
        if not path.exists():
            path.write_text(sec.get_text(url))
        tables += parse_tables(path.read_text(errors="ignore"))
    res = extract(tables, end, hist)
    rows = rows_for(res, symbols, cik, accession, filed)
    if rows:
        part = f"{as_of}-flash"
        out = Path(data_dir) / "silver" / "financials_std" / f"dt={part}"
        out.mkdir(parents=True, exist_ok=True)
        pl.DataFrame(rows).write_parquet(out / f"part-{cik}-{accession}.parquet")
        clickhouse.load(ch, "financials_std", part)
    return res


#: A fiscal fourth quarter's EPS and share counts as its release printed them.
#:
#: The 10-K reports the year and never its last three months, so the fourth
#: quarter's per-share figures are arithmetic (`normalize._fourth_quarter_eps`):
#: the year less three rounded quarters, matching the release to the cent in
#: 46-68% of cases. Being filed later, they outranked the release: Micron's
#: fiscal 2026 Q4 read $32.99 against the $32.87 it printed. Where a release
#: figure passed this module's gates, a copy of it is filed a day after the
#: arithmetic, keeping the release's `first_filed` so it is public from the
#: release. Flows are left alone: the year less nine months states them
#: exactly, and a release table read in error would outrank a correct figure.
#: Mid-year quarters too: their 10-Q is the filed accounting.
RELEASE_FOURTH_QUARTER_SQL = """
INSERT INTO financials_std (symbol, cik, statement, period_end, period_type, fy, fp, field, value,
                            filed, map_version, tag, first_filed)
SELECT r.symbol, r.rcik, r.statement, r.period_end, 'quarterly', r.rfy, r.rfp, r.field, r.rv,
       addDays(l.lf, 1), r.rmv, r.rtag, r.ff
FROM (
    SELECT symbol, statement, period_end, field, argMax(value, filed) AS rv, max(filed) AS rf,
           argMax(cik, filed) AS rcik, argMax(fy, filed) AS rfy, argMax(fp, filed) AS rfp,
           argMax(map_version, filed) AS rmv, argMax(tag, filed) AS rtag,
           min(first_filed) AS ff
    FROM financials_std FINAL
    WHERE period_type = 'quarterly' AND startsWith(tag, '8-K:')
      AND field IN ('eps_diluted', 'eps_basic', 'shares_diluted', 'shares_basic')
    GROUP BY symbol, statement, period_end, field
) AS r
INNER JOIN (
    SELECT symbol, statement, period_end, field, argMax(value, filed) AS lv, max(filed) AS lf,
           argMax(tag, filed) AS lt
    FROM financials_std FINAL
    WHERE period_type = 'quarterly'
      AND field IN ('eps_diluted', 'eps_basic', 'shares_diluted', 'shares_basic')
    GROUP BY symbol, statement, period_end, field
) AS l ON l.symbol = r.symbol AND l.statement = r.statement AND l.period_end = r.period_end
      AND l.field = r.field
WHERE NOT startsWith(l.lt, '8-K:') AND l.lf > r.rf
  AND (r.symbol, r.period_end) IN (
      SELECT symbol, period_end FROM financials_std WHERE period_type = 'annual')
  AND abs(l.lv - r.rv) > if(startsWith(r.field, 'eps'), 0.005, 0.005 * abs(r.rv))
"""

#: A fourth quarter's flows, where the release printed them beside the year
#: its 10-K then filed. The year less nine months is exact only while the
#: nine months stand: CrowdStrike's 10-K revised its first three quarters of
#: fiscal 2026, so the year less their first-filed figures put its fourth
#: quarter's net income at $59.4M against the release's $38.7M. A release year
#: equal to the 10-K's says nothing moved after the release, so its quarter is
#: the one; where the 10-K changed the year, its own arithmetic stands.
RELEASE_FOURTH_QUARTER_FLOWS_SQL = """
INSERT INTO financials_std (symbol, cik, statement, period_end, period_type, fy, fp, field, value,
                            filed, map_version, tag, first_filed)
SELECT r.symbol, r.rcik, r.statement, r.period_end, 'quarterly', r.rfy, r.rfp, r.field, r.rv,
       addDays(l.lf, 1), r.rmv, r.rtag, r.ff
FROM (
    SELECT symbol, statement, period_end, field, argMax(value, filed) AS rv, max(filed) AS rf,
           argMax(cik, filed) AS rcik, argMax(fy, filed) AS rfy, argMax(fp, filed) AS rfp,
           argMax(map_version, filed) AS rmv, argMax(tag, filed) AS rtag,
           min(first_filed) AS ff
    FROM financials_std FINAL
    WHERE period_type = 'quarterly' AND startsWith(tag, '8-K:') AND statement IN ('income', 'cashflow')
      AND field NOT IN ('eps_diluted', 'eps_basic', 'shares_diluted', 'shares_basic')
    GROUP BY symbol, statement, period_end, field
) AS r
INNER JOIN (
    SELECT symbol, statement, period_end, field, argMax(value, filed) AS lv, max(filed) AS lf,
           argMax(tag, filed) AS lt
    FROM financials_std FINAL
    WHERE period_type = 'quarterly'
    GROUP BY symbol, statement, period_end, field
) AS l ON l.symbol = r.symbol AND l.statement = r.statement AND l.period_end = r.period_end
      AND l.field = r.field
INNER JOIN (
    SELECT symbol, statement, period_end, field, argMax(value, filed) AS rav
    FROM financials_std FINAL
    WHERE period_type = 'annual' AND startsWith(tag, '8-K:')
    GROUP BY symbol, statement, period_end, field
) AS ra ON ra.symbol = r.symbol AND ra.statement = r.statement AND ra.period_end = r.period_end
       AND ra.field = r.field
INNER JOIN (
    SELECT symbol, statement, period_end, field, argMax(value, filed) AS lav,
           argMax(tag, filed) AS lat
    FROM financials_std FINAL
    WHERE period_type = 'annual'
    GROUP BY symbol, statement, period_end, field
) AS la ON la.symbol = r.symbol AND la.statement = r.statement AND la.period_end = r.period_end
       AND la.field = r.field
WHERE NOT startsWith(l.lt, '8-K:') AND l.lf > r.rf AND NOT startsWith(la.lat, '8-K:')
  AND abs(ra.rav - la.lav) <= 0.0005 * abs(la.lav)
  AND abs(l.lv - r.rv) > 0.005 * abs(r.rv)
"""


def release_fourth_quarters(ch) -> int:  # pragma: no cover - needs ClickHouse
    """Apply `RELEASE_FOURTH_QUARTER_SQL` and `RELEASE_FOURTH_QUARTER_FLOWS_SQL`;
    returns the rows they wrote."""
    before = ch.query("SELECT count() FROM financials_std").result_rows[0][0]
    ch.command(RELEASE_FOURTH_QUARTER_SQL)
    ch.command(RELEASE_FOURTH_QUARTER_FLOWS_SQL)
    return ch.query("SELECT count() FROM financials_std").result_rows[0][0] - before


#: A release's quarter is dated by the projected period end (`target_period`),
#: and a projection can miss by a week: Motorola Solutions' 53-week third
#: quarter of 2026 closed on 3 October, projected 26 September. The 10-Q then
#: files the quarter under its own date and the release's row is never
#: replaced, so two copies of one quarter sit a week apart. The trailing year
#: is no longer four consecutive quarters and rolls forward with the quarter
#: counted twice: MSI's trailing revenue read $12.97B against $12.60B.
#: A release quarter whose company later filed a quarter within 20 days of it,
#: and nothing under the release's own date, is that quarter misdated.
MISDATED_RELEASE_SQL = """
SELECT DISTINCT f.symbol, f.statement, f.period_end
FROM (SELECT symbol, statement, period_end, max(filed) AS ff FROM financials_std FINAL
      WHERE period_type = 'quarterly' AND startsWith(tag, '8-K:')
      GROUP BY symbol, statement, period_end) AS f
INNER JOIN (SELECT symbol, statement, period_end, max(filed) AS xf FROM financials_std FINAL
            WHERE period_type = 'quarterly' AND NOT startsWith(tag, '8-K:')
            GROUP BY symbol, statement, period_end) AS x
  ON x.symbol = f.symbol AND x.statement = f.statement
WHERE x.period_end != f.period_end AND abs(dateDiff('day', f.period_end, x.period_end)) <= 20
  AND x.xf >= f.ff
  AND (f.symbol, f.statement, f.period_end) NOT IN (
      SELECT symbol, statement, period_end FROM financials_std
      WHERE period_type = 'quarterly' AND NOT startsWith(tag, '8-K:'))
"""


def delete_release_rows_sql(keys: list[tuple[str, str, date]]) -> str:
    """The mutation dropping the release rows of these (symbol, statement, period_end)."""
    def q(s: str) -> str:
        return "'" + s.replace("\\", "\\\\").replace("'", "\\'") + "'"
    tuples = ", ".join(f"({q(s)}, {q(st)}, toDate('{pe.isoformat()}'))" for s, st, pe in keys)
    return ("ALTER TABLE financials_std DELETE WHERE period_type = 'quarterly' "
            "AND startsWith(tag, '8-K:') "
            f"AND (symbol, statement, period_end) IN ({tuples}) SETTINGS mutations_sync = 2")


def retire_misdated(ch) -> list[str]:  # pragma: no cover - needs ClickHouse
    """Drop release quarters the company has since filed under another date;
    returns the symbols whose metrics need recomputing."""
    keys = [(s, st, pe) for s, st, pe in ch.query(MISDATED_RELEASE_SQL).result_rows]
    if not keys:
        return []
    ch.command(delete_release_rows_sql(keys))
    return sorted({k[0] for k in keys})


def main() -> int:  # pragma: no cover - operator entry point
    import os
    import sys
    from datetime import UTC, datetime

    from src.cli import _ch_client
    from src.ingest import sec

    sym = sys.argv[1].upper()
    ch = _ch_client()
    cik = int(
        ch.query(
            "SELECT any(cik) FROM company_profiles FINAL WHERE symbol = {s:String}",
            parameters={"s": sym},
        ).result_rows[0][0]
    )
    subs = sec.submissions(str(cik))["filings"]["recent"]
    picks = [i for i, f in enumerate(subs["form"]) if f == "8-K" and "2.02" in subs["items"][i]]
    i = next(i for i in picks if len(sys.argv) < 3 or subs["accessionNumber"][i] == sys.argv[2])
    acc, filed = subs["accessionNumber"][i], date.fromisoformat(subs["filingDate"][i])
    symbols = [
        r[0]
        for r in ch.query(
            "SELECT symbol FROM company_profiles FINAL WHERE cik = {c:UInt64}",
            parameters={"c": cik},
        ).result_rows
    ] or [sym]
    res = ingest(
        ch,
        cik,
        acc,
        filed,
        symbols,
        os.environ.get("DATA_DIR", "./data"),
        datetime.now(UTC).date().isoformat(),
    )
    if res is None:
        print("could not place the quarter")
        return 1
    print(f"{sym} {acc} -> period {res.period_end} (fiscal Q{res.fiscal_quarter})")
    for k, v in res.quarter.items():
        print(
            f"  quarter {k:<26} {v:,.2f}"
            + (f"   year {res.annual[k]:,.0f}" if k in res.annual else "")
        )
    for k, why in res.rejected.items():
        print(f"  skipped {k:<26} {why}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
