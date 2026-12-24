"""Quarterly results from a foreign private issuer's 6-K, validated against its 20-F.

A foreign private issuer files one 20-F a year, with XBRL, and furnishes its
quarters on 6-K as press releases or interim statements without it. findata
read only the 20-F, so 1,341 filers (TSMC, ASML, Alibaba, Shell, AstraZeneca,
Nebius) carried no quarter newer than their last fiscal year: Nebius's newest
figures were its 2025 year, $530M of revenue against $1.36bn over the latest
twelve months.

The exhibits are untagged HTML, and their names follow no rule (TSMC:
`a3q26e_withguidancexfinal.htm`, ASML: `financialstatementsusgaa.htm`), so a
document is chosen by its content: tables that hold an income statement.
Nothing is taken on the strength of the parse:

1. **A fiscal year the 20-F covers.** Proven down its year-to-date columns
   from the 20-F's figure, in the currency the release prints: nine months +
   Q4 = the year, half year + Q3 = nine months, Q1 + Q2 = half year, each with
   exactly one answer (`chain_year`). The identities prove the rows, the
   columns and the scale together.
2. **A quarter after the last 20-F.** The release's year-ago column must equal
   a proven quarter, and for a later quarter its year-to-date column the
   proven quarters plus the new one (`current_quarter`).

Values are translated to USD at the quarter's average rate (`transform/fx`, as
every flow), tagged `6-K:<accession>` with the 6-K's date as `filed`, so a
later XBRL figure for the same period supersedes them.
"""
from __future__ import annotations

import bisect
import functools
import re
import time
from datetime import date, timedelta

from src.ingest.earnings_release import SCALES, _label, _Tables, parse_number
from src.ingest.flash_results import FIELDS, PER_SHARE, _HEADER_ROWS, names_period

#: Currency markers in a table's unit line, most specific first.
_CURRENCIES = [
    ("TWD", r"\bNT\$|\bNTD\b|new\s+taiwan\s+dollars?"),
    ("CNY", r"\bRMB\b|renminbi|\bCNY\b"),
    ("HKD", r"\bHK\$|\bHKD\b|hong\s+kong\s+dollars?"),
    ("EUR", r"€|\bEUR\b|\beuros?\b"),
    ("GBP", r"£|\bGBP\b|pounds?\s+sterling"),
    ("JPY", r"¥|\bJPY\b|\byen\b"),
    ("KRW", r"₩|\bKRW\b|korean\s+won"),
    ("DKK", r"\bDKK\b|danish\s+kron"),
    ("SEK", r"\bSEK\b|swedish\s+kron"),
    ("CHF", r"\bCHF\b|swiss\s+francs?"),
    ("INR", r"₹|\bINR\b|\brupees?\b"),
    ("BRL", r"R\$|\bBRL\b|\breais\b"),
    ("MXN", r"\bMXN\b|mexican\s+pesos?|\bPs\.\s"),
    ("CAD", r"\bC\$|\bCAD\b|canadian\s+dollars?"),
    ("AUD", r"\bA\$|\bAUD\b|australian\s+dollars?"),
    ("ILS", r"₪|\bNIS\b|\bILS\b|new\s+israeli\s+shekels?"),
    ("USD", r"\bUS\$|\bU\.S\.\s*\$|\bUSD\b|u\.s\.\s+dollars?|united\s+states\s+dollars?"),
]
_CCY_SYMBOLS = re.compile(r"NT\$|US\$|HK\$|R\$|C\$|A\$|RMB|€|£|¥|₩|₹|₪")


def currency_of(text: str) -> str | None:
    """The currency a document's unit line names, or None."""
    best = None
    for ccy, pat in _CURRENCIES:
        n = len(re.findall(pat, text, re.I))
        if n and (best is None or n > best[1]):
            best = (ccy, n)
    return best[0] if best else None


def number(cell: str) -> float | None:
    """A printed figure, with any currency symbol beside it."""
    return parse_number(_CCY_SYMBOLS.sub("", cell).strip())


class _SpanTables(_Tables):
    """`earnings_release`'s table parser, with a spanning cell repeated across
    its span: "Three months ended March 31," over "2026 | 2025" must reach both
    columns, or the year-ago one — where a restated quarter is read — is lost."""

    def handle_starttag(self, tag, attrs):
        if tag in ("td", "th"):
            try:
                self._span = max(1, min(int(dict(attrs).get("colspan") or 1), 20))
            except ValueError:
                self._span = 1
        super().handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        span = getattr(self, "_span", 1)
        had_cell = tag in ("td", "th") and self._cell is not None and self._row is not None
        super().handle_endtag(tag)
        if had_cell and span > 1:
            self._row.extend([self._row[-1]] * (span - 1))
        if tag in ("td", "th"):
            self._span = 1


def tables_of(html: str) -> list[list[list[str]]]:
    from html import unescape

    p = _SpanTables()
    p.feed(unescape(html))
    return p.tables


def currencies(named: list[str]) -> list[str]:
    """The currencies to try a company's figures in: every one its releases
    name, most named first (ties by name, never by the process's string
    hashing), then US dollars. A wrong currency fails the proof."""
    order = sorted(set(named), key=lambda c: (-named.count(c), c))
    return list(dict.fromkeys([*order, "USD"]))


def is_results_document(html: str) -> bool:
    """Tables carrying an income statement: a revenue and a net income row."""
    tables = tables_of(html)
    if len(tables) < 2:
        return False
    labels = {_label(r) for t in tables for r in t}
    return (any(_matches("revenue", lb) for lb in labels)
            and any(_matches("net_income", lb) for lb in labels))


#: Wordings a 6-K uses that the 8-K patterns do not: IFRS ("operating
#: profit", "profit for the period") and a loss-maker's "loss from operations".
#: A table of several columns says "for the periods" (Bitdeer's fourth-quarter
#: 2025 release), and was no results document: no 2025 year could be proven.
EXTRA: dict[str, re.Pattern] = {
    "operating_income": re.compile(
        r"^(operating\s+(profit|loss|income)(\s*/?\s*\((loss|profit)\))?|(loss|profit)\s+from\s+operations"
        # Endava since it turned loss-making: "operating (loss) / profit".
        r"|operating\s+\((loss|profit)\)\s*/\s*(profit|loss|income))$"),
    "net_income": re.compile(
        r"^(net\s+)?(?:(profit|loss)(\s*/?\s*\((loss|profit)\))?|\((loss|profit)\)\s*/\s*(profit|loss))"
        r"\s+for\s+the\s+(periods?|years?|quarters?)$"
        # IFRS's "net profit / (loss)": Bitdeer's summary table, the one that
        # heads its columns by quarter, said it after a profitable quarter.
        r"|^net\s+profit(\s*/?\s*\(loss\))?$"
        r"|^(net\s+)?(profit|income|earnings)\s+attributable\s+to\s+(owners|shareholders|equity\s+holders)"
        r"\s+of\s+the\s+(parent|company)$"),
    "revenue": re.compile(r"^total\s+(net\s+)?revenues?$|^net\s+sales$|^revenues?\s+from\s+contracts\s+with\s+customers$"),
}


def _matches(fld: str, label: str) -> bool:
    return bool(FIELDS[fld].match(label) or (fld in EXTRA and EXTRA[fld].match(label)))


def fiscal_quarter(period_end: date, fye: date) -> tuple[int, int]:
    """(quarter, fiscal year) of `period_end` on a calendar whose years end in
    `fye`'s month: a March year end's June quarter is Q1 of the next year."""
    y = period_end.year if period_end.month <= fye.month else period_end.year + 1
    months = (y - period_end.year) * 12 + fye.month - period_end.month
    return 4 - months // 3, y


#: The first cell of a header row that starts at the figures, not at a label:
#: a year or a currency unit ("2025", "£'000", "$", "(in millions)").
_UNDER_A_LABEL = re.compile(r"^\s*(?:\(?(?:19|20)\d\d\)?|[£$€¥₹]\s*(?:['’]?000|m|million)?|"
                            r"\(?in\s+(?:thousands|millions)|[£$€¥₹]?\s*['’]000)\s*$", re.I)


def _column_headers(t: list[list[str]]) -> list[str]:
    """Per cell index, the header text above it (the first rows joined); a
    spacer cell takes the header to its left."""
    if not t:
        return []
    # Each row's label is tested once, not once per column: proving a company
    # rebuilt these headers 24,760 times and spent 117 s of its 178 s here.
    rows = [r for r in t[:_HEADER_ROWS] if r and not _matches_any(r[0])]
    width = max(len(r) for r in t[:_HEADER_ROWS])
    # A header row that begins with its years or units sits under a label cell
    # merged down from the row above, which leaves it short on the left:
    # Endava's "2025 | 2025 | 2024 | 2024" under "Nine Months Ended March 31",
    # read from column 0, put 2024 above the 2025 columns.
    rows = [[""] * (width - len(r)) + r if len(r) < width and _UNDER_A_LABEL.match(r[0]) else r
            for r in rows]
    heads = [" ".join(r[j] for r in rows if j < len(r)).strip() for j in range(width)]
    for j in range(2, width):  # never from column 0, the row labels
        if not heads[j]:
            heads[j] = heads[j - 1]
    return heads


@functools.lru_cache(maxsize=65_536)
def _matches_any(label: str) -> bool:
    lb = _label([label])
    return any(_matches(f, lb) for f in FIELDS)


def quarter_candidates(tables, period_end: date, fld: str, fye: date | None = None) -> set[float]:
    """Every reading of `fld` for `period_end`, at every scale: the gates
    choose among them. Where a table heads its columns with periods (ASML:
    "Q3 2025 | Q4 2025 | FY 2024 | FY 2025"), only the column naming the
    quarter is read; otherwise a table whose header names it gives its rows."""
    per_share = fld in PER_SHARE
    fq, fy = fiscal_quarter(period_end, fye) if fye else (None, None)
    out: set[float] = set()
    for t in tables:
        if not _income_statement(t):
            continue
        heads = _column_headers(t)
        named_cols = [j for j, h in enumerate(heads) if j > 0 and names_period(h, period_end, fq, fy)]
        # Only columns whose own header names the quarter (or its year to
        # date) are read: a table that does not head its columns with periods
        # gives nothing. Reading whole rows let other years' and full-year
        # columns in, and with the quarter's own figure absent a wrong
        # combination could be the only one that summed.
        if not named_cols:
            continue
        aligned = True
        for row in t:
            if not _matches(fld, _label(row)):
                continue
            cells = [row[j] for j in named_cols if j < len(row)] if aligned else row[1:]
            # The first matching row only: the consolidated total comes first,
            # and a "Revenue" line in a segment block below it is not the total.
            for c in cells:
                v = number(c)
                if v is None:
                    continue
                for s in (1.0,) if per_share else SCALES:
                    out.add(round(v * s, 4))
            break
    return out


def _income_statement(t: list[list[str]]) -> bool:
    """A table holding both a revenue and a net income row. A segment
    breakdown, whose rows may also be labelled "Revenue", holds no net income."""
    labels = [_label(r) for r in t]
    return any(_matches("revenue", lb) for lb in labels) and any(_matches("net_income", lb) for lb in labels)


#: A reading below this share of the figure it must sum to is no part of it
#: (a percentage, an unscaled cell), and one equal to it is that figure's own
#: column: Q4's candidates hold the full-year column, which "summed" to the
#: year with a stray 0.4.
MIN_PART = 0.005


def _pair(a: set[float], b: set[float], target: float, rel_tol: float) -> tuple[float, float] | None:
    """The one (x, y), x from `a` and y from `b`, with x + y = target."""
    tol = max(rel_tol * abs(target), 1e-6)

    def part(v: float) -> bool:
        return abs(v) >= MIN_PART * abs(target) and abs(v - target) > tol

    # Each x has its y within `tol` of target - x, found by bisection; and as
    # in `sum_year`, hits more than twice `tol` apart already mean no answer.
    # Matches keep `b`'s own order, so the answer is the one first found.
    order = {y: k for k, y in enumerate(b)}
    ys = sorted(y for y in b if part(y))
    hits = []
    lo = [float("inf")] * 2
    hi = [float("-inf")] * 2
    for x in a:
        if not part(x):
            continue
        i = bisect.bisect_left(ys, target - x - tol - 0.01)
        near = []
        while i < len(ys) and ys[i] <= target - x + tol + 0.01:
            if abs(x + ys[i] - target) <= tol:
                near.append(ys[i])
            i += 1
        for y in sorted(near, key=order.__getitem__):
            hits.append((x, y))
            for j, v in enumerate((x, y)):
                lo[j], hi[j] = min(lo[j], v), max(hi[j], v)
                if hi[j] - lo[j] > 2 * tol:
                    return None
    hits = _distinct(hits, tol)
    return hits[0] if len(hits) == 1 else None


def _distinct(hits: list[tuple], tol: float) -> list[tuple]:
    """Answers within tolerance of one another are one answer: the same figure
    printed in millions and in thousands is not two. The one answer keeps the
    finer printing of each figure: once Bitdeer's and Alarum's summary tables
    (in millions, to one decimal) were read as well, 7,133 thousand came back
    as 7.1 million."""
    out: list[tuple] = []
    for h in hits:
        for i, o in enumerate(out):
            if all(abs(a - b) <= tol for a, b in zip(h, o)):
                out[i] = tuple(_finer(a, b) for a, b in zip(o, h))
                break
        else:
            out.append(h)
    return out


def chain_year(cands: dict[date, set[float]], annual: float, rel_tol: float = 0.0015) -> dict[date, float] | None:
    """The four quarters of a fiscal year, proven down its year-to-date columns
    from the 20-F's `annual`: nine months + Q4 = the year, half year + Q3 =
    nine months, Q1 + Q2 = half year. Each step must have exactly one answer.

    Not the sum of the quarters as first printed: releases restate. Nebius's
    first three 2025 quarters were printed 55.3 + 105.1 + 146.1 = 306.5; its
    nine-month column reads 302.1, and Q1 2025 reappears as 50.9 a year later.
    A quarter's candidates come from every release naming its date, the
    restated year-ago columns among them.
    """
    if len(cands) != 4 or any(not c for c in cands.values()):
        return None
    q1, q2, q3, q4 = sorted(cands)
    step = _pair(cands[q3], cands[q4], annual, rel_tol)  # nine months, Q4
    if step is None:
        return None
    nine, v4 = step
    step = _pair(cands[q2], cands[q3], nine, rel_tol)  # half year, Q3
    if step is None:
        return None
    half, v3 = step
    step = _pair(cands[q1], cands[q2], half, rel_tol)  # Q1, Q2
    if step is None:
        return None
    v1, v2 = step
    return {q1: v1, q2: v2, q3: v3, q4: v4}


def sum_year(cands: dict[date, set[float]], annual: float, rel_tol: float = 0.0015) -> dict[date, float] | None:
    """For an issuer that prints quarters and years but no year-to-date
    columns (ASML): the one pick per quarter whose four sum to `annual`."""
    if len(cands) != 4 or any(not c for c in cands.values()):
        return None
    q1, q2, q3, q4 = sorted(cands)
    tol = max(rel_tol * abs(annual), 1e-6)
    first: dict[float, set] = {}
    for a in cands[q1]:
        for b in cands[q2]:
            first.setdefault(round(a + b, 2), set()).add((a, b))
    # Only the half-year keys within `tol` of what (Q3, Q4) leaves, found by
    # bisection: every key against every pair held the scheduler for ten hours
    # on 6 November 2026, a release with hundreds of figures per quarter.
    # One answer means every hit lies within `tol` of the first, so two hits
    # more than twice that apart in any quarter already mean no answer.
    keys = sorted(first)
    found = set()
    lo = [float("inf")] * 4
    hi = [float("-inf")] * 4
    for c in cands[q3]:
        for d in cands[q4]:
            need = annual - c - d
            i = bisect.bisect_left(keys, need - tol - 0.01)
            while i < len(keys) and keys[i] <= need + tol + 0.01:
                if abs(keys[i] + c + d - annual) <= tol:
                    for a, b in first[keys[i]]:
                        hit = (a, b, c, d)
                        if all(abs(v) >= MIN_PART * abs(annual) for v in hit):
                            found.add(hit)
                            for j, v in enumerate(hit):
                                lo[j], hi[j] = min(lo[j], v), max(hi[j], v)
                                if hi[j] - lo[j] > 2 * tol:
                                    return None
                i += 1
    found = _distinct(sorted(found), tol)
    return dict(zip((q1, q2, q3, q4), found[0])) if len(found) == 1 else None


def prove_year(cands: dict[date, set[float]], annual: float) -> dict[date, float] | None:
    """A fiscal year's quarters by whichever identity the releases support:
    their year-to-date columns (`chain_year`) or their quarters alone
    (`sum_year`). Two answers that disagree prove nothing; two that differ by
    a release's rounding are one answer, at its finer figures. Bitdeer prints
    each quarter twice, in millions to one decimal and in thousands: 70.1
    and 70,128 proved the same 2025 two ways, and the year was refused.
    """
    a, b = chain_year(cands, annual), sum_year(cands, annual)
    if a and b and a != b:
        tol = max(rel_tol_default * abs(annual), 1e-6)
        if any(abs(a[q] - b[q]) > tol for q in a):
            return None
        return {q: _finer(a[q], b[q]) for q in a}
    return a or b


#: chain_year's and sum_year's own tolerance.
rel_tol_default = 0.0015


def _finer(x: float, y: float) -> float:
    """Of two printings of one figure, the one with more significant digits."""
    def digits(v: float) -> int:
        return len(f"{abs(v):.0f}".rstrip("0"))
    return x if digits(x) >= digits(y) else y


def current_quarter(tables_list, period_end: date, fld: str, year_ago: float, ytd_before: float,
                    k: int, rel_tol: float = 0.0015) -> float | None:
    """A quarter after the last 20-F: in a row whose figures include the
    proven `year_ago` quarter (that proves the row and the scale), the one
    other figure for a first quarter (`k` = 1), or for a later one the figure
    `c` with `ytd_before` + c equal to another figure in the row (its
    year-to-date column). One answer, or none.

    Not `flash_results.extract`, whose unconfirmed pick must be the size of a
    recent quarter: Nebius's first 2026 quarter, $399.0M, is eight times its
    first 2025 one."""
    picks: set[float] = set()
    for tables in tables_list:
        for t in tables:
            if not names_period(" ".join(" ".join(r) for r in t[:_HEADER_ROWS]), period_end):
                continue
            for row in t:
                if not _matches(fld, _label(row)):
                    continue
                nums = [v for v in (number(c) for c in row[1:]) if v is not None]
                for s in SCALES:
                    vals = [v * s for v in nums]
                    tol = max(rel_tol * abs(year_ago), 0.6 * s)
                    if not any(abs(v - year_ago) <= tol for v in vals):
                        continue
                    others = [v for v in vals if abs(v - year_ago) > tol]
                    if k == 1:
                        if len(set(others)) == 1:
                            picks.add(round(others[0], 4))
                        continue
                    for c in others:
                        if any(y != c and abs(ytd_before + c - y) <= max(rel_tol * abs(y), 2 * s) for y in others):
                            picks.add(round(c, 4))
    picks_ = _distinct([(p,) for p in sorted(picks)], max(rel_tol * abs(year_ago), 1e-6))
    return picks_[0][0] if len(picks_) == 1 else None


def _aligned(heads: list[str]) -> bool:
    return sum(1 for j, h in enumerate(heads) if j > 0 and re.search(r"\b(q[1-4]|fy|20\d\d)\b", h, re.I)) >= 2


def aligned_quarter(tables_list, period_end: date, fld: str, fye: date, proven: dict[date, float],
                    rel_tol: float = 0.0015) -> float | None:
    """A quarter after the last 20-F, from a table that heads its columns with
    periods (ASML: "Q4 2025 | Q1 2026"): the figure in the column naming it,
    in a row where another column names a proven quarter and carries its
    proven figure — which proves the row and the scale. One answer, or none."""
    fq, fy = fiscal_quarter(period_end, fye)
    picks: set[float] = set()
    for tables in tables_list:
        for t in tables:
            heads = _column_headers(t)
            if not _aligned(heads):
                continue
            target = [j for j, h in enumerate(heads) if j > 0 and names_period(h, period_end, fq, fy)]
            anchors = [(j, p) for p in proven for j, h in enumerate(heads)
                       if j > 0 and j not in target and names_period(h, p, *fiscal_quarter(p, fye))]
            if not target or not anchors:
                continue
            for row in t:
                if not _matches(fld, _label(row)):
                    continue
                for s in SCALES:
                    if not any(j < len(row) and number(row[j]) is not None
                               and abs(number(row[j]) * s - proven[p]) <= max(rel_tol * abs(proven[p]), 0.6 * s)
                               for j, p in anchors):
                        continue
                    vals = {round(number(row[j]) * s, 4) for j in target if j < len(row) and number(row[j]) is not None}
                    if len(vals) == 1:
                        picks |= vals
    tol = max((rel_tol * abs(v) for v in proven.values()), default=1e-6)
    picks_ = _distinct([(p,) for p in sorted(picks)], tol)
    return picks_[0][0] if len(picks_) == 1 else None


def pinned_quarter(tables_list, period_end: date, fld: str, revenue: float,
                   rel_tol: float = 0.0015) -> float | None:
    """A quarter after the last 20-F whose year-ago figure was restated: the
    figure in the column where the same income statement prints the quarter's
    proven revenue, which proves the column and the scale. One answer, or none.

    Bitdeer reports under US GAAP from 2026 and its 2025 quarters were proven
    under IFRS: the year-ago net loss its third-quarter release prints, $30.1M,
    is the $266.7M one restated, and no 2026 quarter had a net income. Revenue
    is the same under both, and was proven."""
    picks: list[tuple] = []
    for tables in tables_list:
        for t in tables:
            if not (_income_statement(t) and names_period(
                    " ".join(" ".join(r) for r in t[:_HEADER_ROWS]), period_end)):
                continue
            rev = next(r for r in t if _matches("revenue", _label(r)))
            row = next((r for r in t if _matches(fld, _label(r))), None)
            for s in SCALES if row else ():
                tol = max(rel_tol * abs(revenue), 0.6 * s)
                cols = [j for j in range(1, len(rev))
                        if number(rev[j]) is not None and abs(number(rev[j]) * s - revenue) <= tol]
                vals = {round(number(row[j]) * s, 4) for j in cols
                        if j < len(row) and number(row[j]) is not None}
                if len(vals) == 1:
                    picks.append((vals.pop(),))
    picks = _distinct(sorted(picks), max(rel_tol * abs(revenue), 1e-6))
    if len(picks) != 1:
        return None
    # A cost printed in brackets, as Bitdeer's "(309.9)", is still a cost.
    return abs(picks[0][0]) if fld == "cost_of_revenue" else picks[0][0]


def unbalanced_pins(quarter: dict[str, float], pinned: set[str], rel_tol: float = 0.01) -> set[str]:
    """The pinned gross-margin lines of a quarter whose revenue less cost is
    not its gross profit: a release can print cost of sales before a
    depreciation line that gross profit is after, as North American
    Construction's does, and that cost is not the 20-F's."""
    rev, cost, gp = (quarter.get(f) for f in ("revenue", "cost_of_revenue", "gross_profit"))
    if rev is None or cost is None or gp is None or abs(rev - cost - gp) <= rel_tol * abs(rev):
        return set()
    return pinned & {"cost_of_revenue", "gross_profit"}


def _month_end(y: int, m: int) -> date:
    return date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1)


def quarter_ends(fiscal_year_end: date, n: int = 4) -> list[date] | None:
    """The `n` quarter ends of the fiscal year ending `fiscal_year_end`, or
    None for a 52/53-week year (one not ending on a month's last day): its
    quarters fall on the weekdays its filings name, and month-end dates would
    match neither them nor the annual row."""
    if fiscal_year_end != _month_end(fiscal_year_end.year, fiscal_year_end.month):
        return None
    out = []
    for k in range(n, 0, -1):
        m = fiscal_year_end.month - 3 * (k - 1)
        y = fiscal_year_end.year if m > 0 else fiscal_year_end.year - 1
        out.append(_month_end(y, (m - 1) % 12 + 1))
    return out


def origin_of(value: float, origin: dict[float, tuple[str, date]], rel_tol: float = 0.0015) -> tuple[str, date] | None:
    """The (accession, filed) of the earliest document that printed `value`:
    when the figure became public, which is what `first_filed` must say."""
    near = [(k, o) for k, o in origin.items() if abs(k - value) <= max(rel_tol * abs(value), 1e-6)]
    return min((o for _, o in near), key=lambda o: o[1]) if near else None


def reported_period(filed: date, fiscal_year_end: date) -> date:
    """The quarter a results 6-K filed on `filed` reports: the last quarter
    end, on the company's fiscal calendar, at least ten days before it."""
    ends = []
    for y in range(filed.year - 1, filed.year + 2):
        ends += quarter_ends(_month_end(y, fiscal_year_end.month)) or []
    return max(e for e in ends if e <= filed - timedelta(days=10))


# ---------------------------------------------------------------- network / db

#: Income-statement fields proven against the 20-F (per-share figures are left
#: to the filing that tags them: no share count is filed between 20-Fs).
YEAR_FIELDS = ("revenue", "operating_income", "net_income", "gross_profit", "cost_of_revenue")
#: How far back a company's 6-Ks are read: two proven years plus the current one.
LOOKBACK_DAYS = 3 * 365 + 120
#: Documents read per 6-K at most: results come with a cover page, a
#: presentation and, at most, a release and interim statements.
DOCS_PER_FILING = 4


def _json(url: str):  # pragma: no cover - network
    import json

    from src.ingest.sec import _get
    return json.loads(_get(url))


def _html(url: str) -> str:  # pragma: no cover - network
    from src.ingest.sec import _get
    return _get(url).decode("utf-8", "replace")


def _bytes(url: str) -> bytes:  # pragma: no cover - network
    from src.ingest.sec import _get
    return _get(url)


#: In `images.json`: pictures nobody has asked AI to read yet.
UNREAD = "unread"


def results_documents(cik: int, since: date, data_dir: str | None = None, reader=None) -> list[dict]:
    """[{accession, filed, url, html}] for every 6-K results document since
    `since`. With `data_dir`, each accession is classified once: its results
    documents are kept under bronze and the rest remembered as none, so a
    daily run fetches only the accessions it has not seen (Shell files a
    buyback 6-K most days).

    With `reader` (an Anthropic client, `sixk_images`), a statements exhibit
    filed only as pictures is read into tables and kept like a text one. An
    accession classified before the reader existed is looked at again once,
    where it was a results filing: ASML's image statements sit beside a text
    release. `images.json` remembers which accessions the reader has seen."""
    import json
    from pathlib import Path

    from src.ingest import sixk_images

    cache_dir = Path(data_dir) / "bronze" / "edgar" / "sixk" / str(cik) if data_dir else None
    seen: dict[str, list[str]] = {}
    imaged: dict[str, str] = {}
    if cache_dir and (cache_dir / "seen.json").exists():
        seen = json.loads((cache_dir / "seen.json").read_text())
    if cache_dir and (cache_dir / "images.json").exists():
        imaged = json.loads((cache_dir / "images.json").read_text())
    sub = _json(f"https://data.sec.gov/submissions/CIK{cik:010d}.json")["filings"]["recent"]
    out = []

    def keep(acc: str, filed: str, base: str, name: str, html: str) -> None:
        out.append({"accession": acc, "filed": date.fromisoformat(filed), "url": f"{base}/{name}", "html": html})
        if cache_dir:
            (cache_dir / acc).mkdir(parents=True, exist_ok=True)
            (cache_dir / acc / name).write_text(html)

    def read_images(acc: str, filed: str, base: str, names: list[str], kept: list[str]) -> bool:
        """Read the filing's image statements into `kept`; False when the run
        could not finish them (tried again next run)."""
        for name in sixk_images.image_documents(names):
            if name in kept:
                continue
            html = _html(f"{base}/{name}")
            if not sixk_images.is_statements_document(html, name):
                continue
            try:
                read = sixk_images.transcribe(html, lambda n: _bytes(f"{base}/{n}"), reader)
            except sixk_images.NotRead as exc:
                print(f"[sixk-images] {acc}: {exc}", flush=True)
                return False
            if read and is_results_document(read):
                kept.append(name)
                keep(acc, filed, base, name, read)
        return True

    for form, filed, acc in zip(sub["form"], sub["filingDate"], sub["accessionNumber"]):
        if form != "6-K" or date.fromisoformat(filed) < since:
            continue
        base = f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}"
        if acc in seen:
            for name in seen[acc]:
                out.append({"accession": acc, "filed": date.fromisoformat(filed), "url": f"{base}/{name}",
                            "html": (cache_dir / acc / name).read_text(errors="ignore")})
            if reader is not None and imaged.get(acc) != sixk_images.VERSION and (seen[acc] or imaged.get(acc) == UNREAD):
                names = [i["name"] for i in _json(f"{base}/index.json")["directory"]["item"]]
                if read_images(acc, filed, base, names, seen[acc]):
                    imaged[acc] = sixk_images.VERSION
            continue
        every = [i["name"] for i in _json(f"{base}/index.json")["directory"]["item"]]
        names = [n for n in every if n.lower().endswith((".htm", ".html")) and "index" not in n.lower()]
        kept = []
        for name in names[:DOCS_PER_FILING]:
            html = _html(f"{base}/{name}")
            if is_results_document(html):
                kept.append(name)
                keep(acc, filed, base, name, html)
        if reader is not None:
            if not read_images(acc, filed, base, every, kept):
                continue  # not classified: the next run reads it whole
            imaged[acc] = sixk_images.VERSION
        elif sixk_images.image_documents(every):
            imaged[acc] = UNREAD
        seen[acc] = kept
    if cache_dir:
        cache_dir.mkdir(parents=True, exist_ok=True)
        (cache_dir / "seen.json").write_text(json.dumps(seen))
        (cache_dir / "images.json").write_text(json.dumps(imaged))
    return out


def _local_annual(ch, symbol: str, fx, ccy: str) -> dict[str, dict[date, float]]:  # pragma: no cover - db
    """The 20-F's flows in the release's currency: financials_std holds them in
    USD at the year's average rate (`normalize`), which is reversed here."""
    rows = ch.query(
        "SELECT field, period_end, argMax(value, filed) FROM financials_std "
        "WHERE symbol = {s:String} AND period_type = 'annual' AND field IN {f:Array(String)} "
        "GROUP BY field, period_end", parameters={"s": symbol, "f": list(YEAR_FIELDS)}).result_rows
    out: dict[str, dict[date, float]] = {}
    for fld, pe, usd in rows:
        conv = fx.to_usd(1.0, ccy, pe.isoformat(), (pe - timedelta(days=364)).isoformat())
        if conv and conv[1]:
            out.setdefault(fld, {})[pe] = usd / conv[1]
    return out


def company(ch, fx, symbol: str, cik: int, today: date | None = None, data_dir: str | None = None):  # pragma: no cover - network
    """Every quarter the company's 6-Ks prove: ({period_end: {field: local}},
    currency, {(period_end, field): (accession, filed)})."""
    today = today or date.today()
    from src.ingest import sixk_images

    docs = results_documents(cik, today - timedelta(days=LOOKBACK_DAYS), data_dir, sixk_images.client())
    if not docs:
        return {}, None, {}
    ccys = [c for c in (currency_of(re.sub(r"<[^>]+>", " ", d["html"])) for d in docs) if c]
    detected = currencies(ccys)[0]
    parsed = [tables_of(d["html"]) for d in docs]
    # Each named currency, most named first, then US dollars: a USD reporter whose
    # releases mention a sterling dividend reads as GBP, and a currency the
    # rates do not cover (no New Taiwan dollar at the ECB) cannot be proven
    # in. A wrong currency fails the proof; it never passes it.
    for ccy in currencies(ccys):
        proven, source = _prove(ch, fx, symbol, docs, parsed, ccy)
        if proven:
            return proven, ccy, source
    return {}, detected, {}


def _prove(ch, fx, symbol, docs, parsed, ccy):  # pragma: no cover - db
    annual = _local_annual(ch, symbol, fx, ccy)
    fyes = sorted({pe for by in annual.values() for pe in by})
    if not fyes or quarter_ends(fyes[-1]) is None:
        return {}, {}
    fye = fyes[-1]
    by_q: dict[date, list[int]] = {}
    for i, d in enumerate(docs):
        by_q.setdefault(reported_period(d["filed"], fye), []).append(i)
    proven: dict[date, dict[str, float]] = {}
    source: dict[tuple[date, str], tuple[str, date]] = {}

    def origins(q: date, fld: str) -> dict[float, tuple[str, date]]:
        out: dict[float, tuple[str, date]] = {}
        for i, d in enumerate(docs):
            if d["filed"] < q:
                continue  # a quarter that had not ended: a mis-read column
            for v in quarter_candidates(parsed[i], q, fld, fye):
                if v not in out or d["filed"] < out[v][1]:
                    out[v] = (d["accession"], d["filed"])
        return out

    def keep(q: date, fld: str, v: float, origin: dict) -> None:
        proven.setdefault(q, {})[fld] = v
        first = origin_of(v, origin)
        source[(q, fld)] = first or (docs[by_q[q][0]]["accession"], docs[by_q[q][0]]["filed"])

    # 1. Years the 20-F covers, proven from it.
    for y_end in fyes:
        qs = quarter_ends(y_end)
        if qs is None or not all(q in by_q for q in qs):
            continue
        for fld in YEAR_FIELDS:
            if y_end not in annual.get(fld, {}):
                continue
            orig = {q: origins(q, fld) for q in qs}
            picked = prove_year({q: set(orig[q]) for q in qs}, annual[fld][y_end])
            for q, v in (picked or {}).items():
                keep(q, fld, v, orig[q])
    # 2. Quarters after the last 20-F, in order.
    after = sorted(q for q in by_q if q > fye)[:4]
    for i, q in enumerate(after):
        k = i + 1
        pinned: set[str] = set()
        for fld in YEAR_FIELDS:
            ago = next((v[fld] for d, v in proven.items() if fld in v and abs((q - d).days - 365) <= 20), None)
            ytd = sum(proven[p][fld] for p in after[:i] if fld in proven.get(p, {}))
            gapped = k > 1 and any(fld not in proven.get(p, {}) for p in after[:i])
            since = [parsed[j] for j, d in enumerate(docs) if d["filed"] >= q]
            v = current_quarter(since, q, fld, ago, ytd, k) if ago is not None and not gapped else None
            if v is None:
                v = aligned_quarter(since, q, fld, fye, {d: x[fld] for d, x in proven.items() if fld in x})
            if v is None and fld != "revenue" and "revenue" in proven.get(q, {}):
                v = pinned_quarter(since, q, fld, proven[q]["revenue"])
                pinned |= {fld} if v is not None else set()
            if v is not None:
                keep(q, fld, v, origins(q, fld))
        for fld in unbalanced_pins(proven.get(q, {}), pinned):
            del proven[q][fld], source[(q, fld)]
    return proven, source


def rows(proven: dict[date, dict[str, float]], ccy: str, source: dict[tuple[date, str], tuple[str, date]], fx,
         symbols: list[str], cik: int, fye: date, already: set | None = None) -> list[dict]:
    """financials_std rows in USD, a flow at its quarter's average rate, under
    every ticker; a (quarter, field) the filings already carry (`already`) is
    left alone, as XBRL outranks a release."""
    already = already or set()
    out = []
    for q, vals in sorted(proven.items()):
        fq, fy = fiscal_quarter(q, fye)
        start = (q - timedelta(days=91)).isoformat()
        for fld, v in vals.items():
            if (q, fld) in already:
                continue
            acc, filed = source[(q, fld)]
            conv = fx.to_usd(v, ccy, q.isoformat(), start)
            if not conv:
                continue
            for sym in symbols:
                out.append({"cik": cik, "symbol": sym, "field": fld, "statement": "income",
                            "period_end": q.isoformat(), "period_type": "quarterly", "fy": fy, "fp": f"Q{fq}",
                            "filed": filed.isoformat(), "first_filed": filed.isoformat(),
                            "value": float(conv[0]), "tag": f"6-K:{acc}", "tag_rank": 0})
    return out


def ingest(ch, fx, symbol: str, cik: int, data_dir: str, as_of: str) -> int:  # pragma: no cover - network
    """Prove a company's 6-K quarters, write the new ones, load them."""
    from pathlib import Path

    import polars as pl

    from src.load import clickhouse

    proven, ccy, source = company(ch, fx, symbol, cik, data_dir=data_dir)
    if not proven:
        return 0
    # Every quarter already on file, from XBRL or an earlier run: financials_std
    # is a plain MergeTree, so writing a proven quarter again each time the
    # company files a 6-K would pile up copies.
    already = {(pe, f) for f, pe in ch.query(
        "SELECT field, period_end FROM financials_std WHERE symbol = {s:String} AND period_type = 'quarterly' "
        "GROUP BY field, period_end", parameters={"s": symbol}).result_rows}
    fyes = [pe for (pe,) in ch.query(
        "SELECT max(period_end) FROM financials_std WHERE symbol = {s:String} AND period_type = 'annual'",
        parameters={"s": symbol}).result_rows if pe]
    if not fyes:
        return 0
    out = rows(proven, ccy, source, fx, [symbol], cik, fyes[0], already)
    if not out:
        return 0
    # One partition per company, loaded on its own: a shared one reloaded
    # every earlier company's rows with each new one.
    part = f"{as_of}-sixk-{cik}"
    d = Path(data_dir) / "silver" / "financials_std" / f"dt={part}"
    d.mkdir(parents=True, exist_ok=True)
    # A part per run: a second run writes only the fields the first did not,
    # and over part-0 it erased the first run's rows from silver.
    path = d / f"part-{time.time_ns()}.parquet"
    pl.DataFrame(out).write_parquet(path)
    clickhouse.load(ch, "financials_std", part, files=[path])
    return len(out)


def _statements(ch, fx, symbol: str, cik: int, data_dir: str, as_of: str) -> int:  # pragma: no cover - network
    """The rest of the company's statements from the same 6-Ks (sixk_statements)."""
    from src.ingest import sixk_statements

    return sixk_statements.ingest(ch, fx, symbol, cik, data_dir, as_of)


#: A 6-K release's bare "$" in a filer's own dollars; otherwise US dollars.
_DOLLARS = {"CAD", "AUD", "HKD", "TWD", "SGD"}
#: 6-K results releases read for guidance, newest first.
GUIDANCE_RELEASES = 8


def guidance_filings(docs: list[dict], symbol: str, cik: int, fye: str) -> list[dict]:
    """The newest results 6-Ks as `company_guidance.ingest_filings` reads them:
    each accession's results documents as one text, with the currency its
    bare "$" and "¥" mean."""
    from html import unescape

    by: dict[str, dict] = {}
    for d in docs:
        f = by.setdefault(d["accession"], {"symbol": symbol, "cik": cik, "fye": fye,
                                           "accession": d["accession"],
                                           "filed": d["filed"].isoformat(), "text": ""})
        f["text"] += " " + re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", d["html"])))
    out = sorted(by.values(), key=lambda f: f["filed"], reverse=True)[:GUIDANCE_RELEASES]
    for f in out:
        ccy = currency_of(f["text"])
        f["dollar"] = ccy if ccy in _DOLLARS else "USD"
        f["yen"] = "CNY" if ccy == "CNY" else "JPY"
    return out


def guidance(ch, fx, symbol: str, cik: int, data_dir: str, as_of: str) -> int:  # pragma: no cover - network
    """A foreign filer's revenue outlook from its 6-K results releases, which
    the 8-K guidance reader never sees ("ASML expects Q4 2026 total net sales
    between €14.2 billion and €15.2 billion"). The documents are the ones
    already classified and kept in bronze."""
    from src.ingest import company_guidance
    from src.load import clickhouse

    docs = results_documents(cik, date.fromisoformat(as_of) - timedelta(days=400), data_dir)
    fyes = [pe for (pe,) in ch.query(
        "SELECT max(period_end) FROM financials_std WHERE symbol = {s:String} AND period_type = 'annual'",
        parameters={"s": symbol}).result_rows if pe]
    filings = guidance_filings(docs, symbol, cik, fyes[0].strftime("%m%d") if fyes else "1231")
    if not filings:
        return 0
    n = company_guidance.ingest_filings(filings, ch=ch, as_of=as_of, data_dir=data_dir,
                                        dataset="company_guidance_6k", fx=fx, companies=1)
    if n:
        clickhouse.load(ch, "company_guidance_6k", as_of, skip_loaded=True)
    return n


def filed_6k_since(subs: dict, since: date) -> bool:
    """Whether a submissions listing holds a 6-K filed on or after `since`."""
    return newest_6k(subs) >= since


def newest_6k(subs: dict) -> date:
    """The newest 6-K's filing date in a submissions listing (date.min if none)."""
    return max((date.fromisoformat(d) for f, d in zip(subs["form"], subs["filingDate"]) if f == "6-K"),
               default=date.min)


#: Filers whose newest quarter is older than their newest year: foreign
#: private issuers on 20-F (1,341 in October 2026).
TARGETS_SQL = (
    "WITH a AS (SELECT symbol FROM financials_std WHERE field = 'revenue' AND period_type = 'annual' "
    "           AND period_end >= today() - 550 GROUP BY symbol), "
    "q AS (SELECT symbol FROM financials_std WHERE field = 'revenue' AND period_type = 'quarterly' "
    "      AND period_end >= today() - 300 AND NOT startsWith(tag, '6-K:') GROUP BY symbol) "
    "SELECT symbol FROM a WHERE symbol NOT IN (SELECT symbol FROM q) ORDER BY symbol")


def _ciks() -> dict[str, int]:  # pragma: no cover - network
    return {v["ticker"]: int(v["cik_str"]) for v in _json("https://www.sec.gov/files/company_tickers.json").values()}


def one(ch, fx, sym: str, cik: int, data_dir: str, as_of: str) -> int:
    """One company's quarters, statements and outlook; rows written."""
    n = ingest(ch, fx, sym, cik, data_dir, as_of)
    # After the year proof, whose quarters anchor the statements' columns.
    n += _statements(ch, fx, sym, cik, data_dir, as_of)
    try:
        guidance(ch, fx, sym, cik, data_dir, as_of)
    except Exception as exc:  # noqa: BLE001 - an outlook is not the quarter
        print(f"[sixk-guidance] {sym}: {str(exc)[:120]}", flush=True)
    return n


def run(ch, fx, as_of: str, data_dir: str, *, days: int | None = 3,
        budget_s: float | None = None) -> int:
    """Every target with a 6-K in the last `days` (all of them when None),
    until `budget_s` seconds are spent. The scheduler runs this in the lane
    load:all and compute wait in: in earnings season a company's 6-K takes
    minutes, and on 29 October 2026 the run took ten hours and the morning's
    load ran at 17:33. Newest 6-K first: a spent budget leaves the older
    filings, each of which had its turn on the day it was newest."""
    ciks, written = _ciks(), 0
    since = date.fromisoformat(as_of) - timedelta(days=days) if days is not None else None
    start = time.monotonic()
    todo: list[tuple[date, str, int]] = []
    for (sym,) in ch.query(TARGETS_SQL).result_rows:
        cik = ciks.get(sym)
        if cik is None:
            continue
        newest = date.min
        if since is not None:
            try:
                newest = newest_6k(_json(f"https://data.sec.gov/submissions/CIK{cik:010d}.json")["filings"]["recent"])
            except Exception as exc:  # noqa: BLE001 - one company is not the run
                print(f"[sixk] {sym}: {str(exc)[:120]}", flush=True)
                continue
            if newest < since:
                continue
        todo.append((newest, sym, cik))
    todo.sort(key=lambda t: t[0], reverse=True)  # stable: alphabetical within a day
    for i, (_, sym, cik) in enumerate(todo):
        if budget_s is not None and time.monotonic() - start > budget_s:
            print(f"[sixk] time budget spent; {len(todo) - i} left for the next run", flush=True)
            break
        try:
            n = one(ch, fx, sym, cik, data_dir, as_of)
        except Exception as exc:  # noqa: BLE001 - one company is not the run
            print(f"[sixk] {sym}: {str(exc)[:120]}", flush=True)
            continue
        if n:
            print(f"[sixk] {sym}: {n} rows", flush=True)
        written += n
    return written


if __name__ == "__main__":  # pragma: no cover - operator entry point
    import os
    import sys
    from datetime import UTC, datetime

    from src.cli import _ch_client
    from src.transform.fx import load_from_clickhouse

    ch = _ch_client()
    today = datetime.now(UTC).date().isoformat()
    full = sys.argv[1:2] == ["backfill"]
    print(f"rows: {run(ch, load_from_clickhouse(ch), today, os.environ.get('DATA_DIR', './data'), days=None if full else 3)}")
