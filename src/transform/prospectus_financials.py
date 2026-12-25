"""The financial statements in an IPO prospectus, read from its HTML.

A company that has just listed has filed one or two 10-Qs and no 10-K. Its
XBRL holds the quarters those 10-Qs report, with their year-ago comparatives,
and nothing more, so no trailing twelve months can be formed: SpaceX's 10-Q
for June 2026 gives Q1 and Q2 of 2025 and of 2026, and the model said "not
enough filed data" for a $1.9T company. Its FY2025, audited, sits in the
424B4 prospectus, which is filed as HTML with no XBRL financial statements.

This module reads the prospectus's own statements (the F-pages: balance
sheets, statements of operations, statements of cash flows, annual and
interim) into periods of known length, and rolls them forward with the
10-Q's into trailing twelve months:

    TTM(p) = FY + YTD(p) - YTD(p a year earlier)

which needs no quarter the company never published. It also reads the
prospectus's quarterly results table (single quarters, checked against the
F-pages), its capitalization table (the accounting share count, and the
balance as adjusted for the offering), and the 8-Ks after the IPO that report
the underwriters' option.

The readers are pure: the HTML comes in as a string and the periods go out
as plain dicts. `build` loads them into prospectus_financials and, last,
bridges the recent listings' statements into financials_std (`bridge`).
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from html.parser import HTMLParser
from typing import NamedTuple

# ── tables ───────────────────────────────────────────────────────────────────


class _Tables(HTMLParser):
    """Top-level tables, each with the text that came before it (its title)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[dict] = []
        self._depth = 0
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self._text: list[str] = []
        self._cur: dict | None = None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._depth += 1
            if self._depth == 1:
                self._cur = {"before": " ".join(self._text[-60:]), "rows": []}
                self._text = []
        elif self._depth and tag == "tr":
            self._row = []
        elif self._depth and tag in ("td", "th"):
            self._cell = []
        elif self._depth and tag == "br" and self._cell is not None:
            self._cell.append(" ")

    def handle_endtag(self, tag):
        if tag == "table" and self._depth:
            self._depth -= 1
            if not self._depth and self._cur is not None:
                self.tables.append(self._cur)
        elif self._depth and tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(re.sub(r"\s+", " ", "".join(self._cell)).strip())
            self._cell = None
        elif self._depth and tag == "tr" and self._row is not None and self._cur is not None:
            if any(self._row):
                self._cur["rows"].append(self._row)
            self._row = None

    def handle_data(self, data):
        if self._depth and self._cell is not None:
            self._cell.append(data)
        elif not self._depth:
            data = data.strip()
            if data:
                self._text.append(data)


def tables(doc: str) -> list[dict]:
    p = _Tables()
    p.feed(doc)
    p.close()
    return p.tables


# ── statements ───────────────────────────────────────────────────────────────

#: The title a primary statement carries on its F-page, and what may follow
#: it: the period, the units, "(unaudited)", "(continued)". A summary table in
#: the front of the prospectus ("Statement of Cash Flows Data:") is a selection
#: of lines, often unaudited and sometimes pro forma; only the statements are
#: read, and the anchor at the end of the title is what tells them apart.
_TITLE = re.compile(
    r"(?:consolidated|combined|condensed|unaudited|interim|\s)*"
    r"(balance\s+sheets?|statements?\s+of\s+(?:financial\s+(?:position|condition)|"
    r"(?:consolidated\s+)?operations(?:\s+and\s+comprehensive\s+(?:income|loss|income\s*\(loss\)|\(loss\)\s*income))?"
    r"|(?:comprehensive\s+)?(?:income|loss|income\s*\(loss\)|\(loss\)\s*income)(?:\s+and\s+comprehensive\s+"
    r"(?:income|loss|income\s*\(loss\)|\(loss\)\s*income))?|cash\s+flows?))"
    r"(?:\s*(?:\([^()]*\)|(?:for\s+the|as\s+(?:of|at)|at)\s[^().:;]{0,140}|unaudited|continued|"
    r"and\s+\d{4}|in\s+(?:thousands|millions)[^().:;]{0,60}))*\s*$", re.I)

_UNITS = (("billion", 1e9), ("million", 1e6), ("thousand", 1e3))

#: A statement in another currency. financials_std holds USD; converting a
#: prospectus's RMB or HK$ at some rate is a later step, not a guess here.
_FOREIGN = re.compile(r"HK\$|NT\$|(?<![A-Z])[SAC]\$|RMB|Renminbi|€|£|¥|\bEUR\b|\bGBP\b|\bJPY\b|\bCNY\b|"
                      r"\bHKD\b|\bCHF\b|Hong\s+Kong\s+dollar|\beuros?\b|\bpounds?\s+sterling|\byen\b", re.I)

_MONTHS = {m: i + 1 for i, m in enumerate(
    ("january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"))}
_MON = {k[:3]: v for k, v in _MONTHS.items()}
_LENGTH = {"three": 3, "six": 6, "nine": 9, "twelve": 12, "3": 3, "6": 6, "9": 9, "12": 12}
_MONTH_RE = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*"
#: A date written any of the ways prospectuses write one: "December 31, 2025",
#: "31 December 2025", "31-Dec-25". The year is optional: a header often puts
#: it in a row of its own.
_DATE = (rf"(?:(?P<m1>{_MONTH_RE})\.?\s+(?P<d1>\d{{1,2}}),?(?:\s*(?P<y1>(?:19|20)\d\d))?"
         rf"|(?P<d2>\d{{1,2}})(?:\s+|-)(?P<m2>{_MONTH_RE})(?:-|,?\s*)(?P<y2>(?:19|20)?\d\d)?)")
_SPAN = re.compile(
    rf"(?:(?P<n>three|six|nine|twelve|3|6|9|12)[\s-]+months?|(?P<fy>(?:fiscal\s+|financial\s+)?years?)"
    rf"|(?P<from>period\s+from\s+.{{0,60}}?\s+(?:to|through)))\s*(?:ended\s*|ending\s*)?,?\s*{_DATE}", re.I)
_INSTANT = re.compile(rf"(?:as\s+(?:of|at)\s+)?{_DATE}", re.I)
_YEAR = re.compile(r"^(?:fiscal\s+|fy\s*)?((?:19|20)\d\d)$", re.I)


def statement_kind(title: str) -> str | None:
    """'balance', 'income' or 'cashflow' for a statement's title, else None."""
    m = _TITLE.search(title.strip()[-400:])
    if not m:
        return None
    k = re.sub(r"\s+", " ", m.group(1).lower())
    if k.startswith("balance") or "financial position" in k or "financial condition" in k:
        return "balance"
    if "cash flow" in k:
        return "cashflow"
    if k.startswith("statements of comprehensive") or k.startswith("statement of comprehensive"):
        return None                 # other comprehensive income only
    return "income"


def scale(text: str) -> float:
    """The multiplier a statement's amounts are stated in, from its title and
    header: "(in thousands, except per share data)", "(In US$ thousands)",
    "US$'000", "(amounts in millions)"."""
    t = text.lower().replace("’", "'")
    if re.search(r"in\s+(?:us\$\s*|usd\s*|\$\s*)?billions?|\bbillions\s+of", t):
        return 1e9
    if re.search(r"in\s+(?:us\$\s*|usd\s*|\$\s*)?millions?|\bmillions\s+of|\$\s*m\b", t):
        return 1e6
    if re.search(r"in\s+(?:us\$\s*|usd\s*|\$\s*)?thousands?|\bthousands\s+of|\$\s*'000|\b'000\b|\$000", t):
        return 1e3
    return 1.0


def _date(m: re.Match, year: int | None = None, force: bool = False) -> date | None:
    g = m.groupdict()
    mon, day, yr = (g.get("m1"), g.get("d1"), g.get("y1")) if g.get("m1") else (g.get("m2"), g.get("d2"), g.get("y2"))
    if not mon:
        return None
    y = year if force or not yr else int(yr)
    if y is None:
        return None
    if y < 100:
        y += 2000
    try:
        return date(y, _MON[mon.lower()[:3]], int(day))
    except (ValueError, KeyError):
        return None


@dataclass
class Column:
    end: date | None
    months: int | None     # 0 for a balance-sheet instant; None for a column not read


def _clean_cell(c: str) -> str:
    return re.sub(r"\s+", " ", c.replace("​", " ").replace(" ", " ")).strip()


def _span_months(m: re.Match) -> int | None:
    if m.group("from"):
        return None                 # inception to date: no fixed length
    if m.group("n"):
        return _LENGTH[m.group("n").lower()]
    return 12


def _split_runs(years: list[int], n: int) -> list[list[int]] | None:
    """Years under n spans, in order. A run ends where the years stop moving
    the way they started: (2026 2025)(2025 2024 2023), (2024 2025)(2024 2025)."""
    if n == 1:
        return [years]
    runs: list[list[int]] = [[years[0]]]
    step = 0
    for y in years[1:]:
        d = (y > runs[-1][-1]) - (y < runs[-1][-1])
        if d and (step == 0 or d == step):
            runs[-1].append(y)
            step = d
        else:
            runs.append([y])
            step = 0
    if len(runs) == n:
        return runs
    if len(years) % n == 0:
        k = len(years) // n
        return [years[i * k:(i + 1) * k] for i in range(n)]
    return None


def columns(header: list[list[str]], kind: str, title: str = "") -> list[Column] | None:
    """The period of each value column, from a statement's header rows, or None
    when the header cannot be read with certainty (a pro forma column, another
    currency, years out of step with the spans)."""
    header = [[_clean_cell(c) for c in r] for r in header]
    text = " ".join(c for r in header for c in r if c)
    if re.search(r"pro\s*forma|predecessor|successor|as\s+adjusted", text, re.I):
        return None
    if _FOREIGN.search(text) or _FOREIGN.search(title[-400:]):
        return None
    if kind == "balance":
        # A cell per date ("March 31, 2026 | December 31, 2025"), else one
        # date over a row of years ("December 31," / "2025 2024").
        for r in header:
            ds = [d for c in r for m in _INSTANT.finditer(c) if (d := _date(m))]
            if len(ds) >= 1 and sum(1 for c in r if _INSTANT.search(c)) == len(ds):
                cols = [Column(d, 0) for d in ds]
                rest = [y for rr in header for c in rr for t in c.split() if (y := _YEAR.match(t.strip(",.*")))]
                if not rest or len(cols) >= len(rest):
                    return cols
        dated = [m for c in header for x in c for m in _INSTANT.finditer(x)]
        years = [int(y.group(1)) for r in header for c in r for t in c.split()
                 if (y := _YEAR.match(t.strip(",.*")))]
        if len(dated) == 1 and years:
            out = [_date(dated[0], y) for y in years]
            return [Column(e, 0) for e in out] if all(out) else None
        if len(dated) == 2 and len(years) > 2:
            # "As of December 31," over 2024 2025 beside "As of September 30,"
            # over 2026 (Anthropic): the interim date holds the latest year
            # alone, on the side the years run towards. Years that are not one
            # step apart do not say where the split falls.
            steps = {b - a for a, b in zip(years, years[1:])}
            if steps == {1}:
                runs = [years[:-1], years[-1:]]
            elif steps == {-1}:
                runs = [years[:1], years[1:]]
            else:
                return None
            out = [_date(m, y) for m, run in zip(dated, runs) for y in run]
            return [Column(e, 0) for e in out] if all(out) else None
        if not dated and years:
            # "As of December 31," lives in the title: "Balance Sheets as of
            # December 31, 2025 and 2024".
            t = list(_INSTANT.finditer(title[-300:]))
            if t:
                out = [_date(t[-1], y) for y in years]
                return [Column(e, 0) for e in out] if all(out) else None
        return None
    # A cell per period, each with its own year: "6 months ended 31-Dec-25".
    for r in header:
        full = [(m, c) for c in r if c for m in [_SPAN.search(c)] if m]
        if len(full) >= 2 and all((_date(m) or m.group("from")) for m, _ in full):
            return [Column(_date(m), _span_months(m)) for m, _ in full]
    # Spans read cell by cell: joined, "December 31," would take the year of
    # the row beneath as its own.
    spans = [m for r in header for c in r if c for m in _SPAN.finditer(c)]
    # Every cell that names a span must have been read as one: a span missed
    # ("Year EndedDecember 31," run together) would shift every column after it.
    if sum(1 for r in header for c in r if re.search(r"ended|ending|period\s+from", c, re.I)) > len(spans):
        return None
    from_title = False
    if not spans:
        # "Statements of Operations For the years ended December 31, 2024 and
        # 2023" over a header of years alone.
        t = list(_SPAN.finditer(title[-300:]))
        spans, from_title = t[-1:], True
    years = [int(y.group(1)) for r in header for c in r for t in c.split()
             if (y := _YEAR.match(t.strip(",.*")))]
    if not spans:
        return None
    if not from_title and all(_date(m) for m in spans) and (not years or len(spans) >= len(years)):
        return [Column(_date(m), _span_months(m)) for m in spans]
    if not years or (not from_title and any(_date(m) for m in spans)):
        return None
    runs = _split_runs(years, len(spans))
    if runs is None:
        return None
    out: list[Column] = []
    for m, run in zip(spans, runs):
        for y in run:
            e = _date(m, y, force=from_title)
            if e is None:
                return None
            out.append(Column(e, _span_months(m)))
    return out


_NUM = re.compile(r"^\(?-?\$?\s*\(?\s*([\d,]+(?:\.\d+)?)\s*\)?%?$")
_DASH = {"—", "–", "-", "— ", "$—", "$ —", "$-", "nil"}


def number(cell: str) -> float | None:
    c = cell.replace("$", "").replace(" ", " ").strip()
    if not c:
        return None
    if c in _DASH or re.fullmatch(r"[—–-]+", c):
        return 0.0
    m = _NUM.match(c)
    if not m:
        return None
    v = float(m.group(1).replace(",", ""))
    return -v if "(" in c or c.startswith("-") else v


def _values(row: list[str]) -> list[float]:
    """The numbers in a statement row, a parenthesis split off into its own
    cell joined back to its number."""
    cells: list[str] = []
    for c in row[1:]:
        c = _clean_cell(c)
        if not c or c in ("$", "US$"):
            continue
        if c == ")" and cells:
            cells[-1] += ")"
            continue
        cells.append(c)
    out = []
    for c in cells:
        v = number(c)
        if v is None:
            return []
        out.append(v)
    return out


# ── lines ────────────────────────────────────────────────────────────────────

def _clean(label: str) -> str:
    label = re.sub(r"[.…·]{2,}.*$", "", label)        # dot leaders
    label = re.sub(r"\(\s*note[^)]*\)|\bnotes?\s+\d+\b", "", label, flags=re.I)
    # "(related party of $66, $-, and $- for ...)", "(net of cash acquired)":
    # a qualifier, not the line; "(loss)" and "(benefit)" are the line.
    label = re.sub(r"\((?!loss\)|benefit\)|deficit\)|used\s+in\))[^()]{12,}\)", "", label, flags=re.I)
    label = re.sub(r"\s*\(\d\)|\s*\([a-z]\)$", "", label)          # footnote markers
    label = re.sub(r"[:*]+$", "", label.strip())
    return re.sub(r"\s+", " ", label).strip().lower().replace("’", "'")


#: A statement line's label → field. First match per field wins, read top down,
#: so "Revenue" is the total line, never a component beneath it labelled
#: "Product revenue". Fields are financials_std's.
LINES: dict[str, list[tuple[str, str]]] = {
    "income": [
        ("revenue", r"^(?:total\s+)?(?:net\s+)?(?:operating\s+)?(?:revenues?|sales|net\s+sales)"
                    r"(?:\s*(?:,|—|–|-)\s*net)?(?:\s*(?:—|–|-|,)\s*related\s+part(?:y|ies))?$"
                    r"|^total\s+(?:net\s+)?(?:revenues?|net\s+sales|sales)(?:,\s*net)?(?:\s+and\s+other\s+income)?$"),
        ("cost_of_revenue", r"^(?:total\s+)?cost\s+of\s+(?:revenues?|sales|goods\s+sold|net\s+revenue)"
                            r"(?:\s*\(exclusive[^)]*\))?(?:\s*\(excluding[^)]*\))?$"),
        ("gross_profit", r"^gross\s+(?:profit|margin)(?:\s*\(loss\))?$"),
        ("research_and_development", r"^research\s+and\s+development(?:\s+expenses?)?$"),
        ("selling_general_admin", r"^(?:selling,\s+)?general\s+and\s+administrative(?:\s+expenses?)?$"
                                  r"|^selling,\s+general,?\s+and\s+administrative(?:\s+expenses?)?$"),
        ("operating_income", r"^(?:total\s+)?(?:operating\s+(?:income|loss|\(loss\)\s*income|income\s*\(loss\))"
                             r"|(?:income|loss|\(loss\)\s*income|income\s*\(loss\))\s+from\s+operations)$"),
        ("interest_expense", r"^interest\s+expense(?:,\s*net)?$"),
        ("pretax_income", r"^(?:net\s+)?(?:income|loss|\(loss\)\s*income|income\s*\(loss\))\s+before\s+"
                          r"(?:provision\s+for\s+|\(?benefit\s+from\)?\s+|\(benefit\)\s+)?income\s+tax"),
        ("income_tax_expense", r"^(?:\(?benefit\s+from\)?|provision\s+for|\(?provision\s+for\)?\s*benefit"
                               r"\s+from|\(benefit\)\s+provision\s+for|provision\s+for\s*\(benefit\s+from\))?"
                               r"\s*income\s+tax(?:es)?(?:\s+(?:expense|provision|benefit))?"
                               r"(?:\s*\((?:benefit|expense)\))?$"),
        ("net_income", r"^net\s+(?:income|loss|\(loss\)\s*income|income\s*\(loss\))$"),
        # financials_std's net_income is the parent's share (NetIncomeLoss),
        # not consolidated net income with the noncontrolling interest in it.
        ("net_income_parent", r"^net\s+(?:income|loss|\(loss\)\s*income|income\s*\(loss\))\s+attributable\s+to\s+"
                               r"(?!non-?\s*controlling|common|class|preferred|redeemable|participating)"),
        ("net_income_to_common", r"^net\s+(?:income|loss|\(loss\)\s*income|income\s*\(loss\))\s+"
                                 r"(?:attributable|available)\s+to\s+(?:common|class)"),
    ],
    "cashflow": [
        ("depreciation_amortization", r"^depreciation(?:,\s*depletion)?(?:\s+and\s+amortization)?$"),
        ("sbc", r"^(?:share|stock|equity)[\s-]+based\s+compensation(?:\s+expense)?$"),
        ("operating_cash_flow", r"^net\s+cash\s+(?:provided\s+by|used\s+in|\(used\s+in\)|from|"
                                r"provided\s+by\s*\(used\s+in\)|\(used\s+in\)\s*provided\s+by|"
                                r"used\s+in\)?\s*provided\s+by)\s+operating\s+activities"),
        ("capex", r"^(?:purchases?|acquisitions?|additions?)\s+(?:of|to)\s+property(?:,)?\s+(?:plant,?\s+)?"
                  r"(?:and\s+)?equipment|^capital\s+expenditures$"),
        ("dividends_paid", r"^(?:payments?\s+of\s+)?(?:cash\s+)?dividends\s+paid|^payments?\s+of\s+dividends"),
    ],
    "balance": [
        ("cash_and_equivalents", r"^cash\s+and\s+cash\s+equivalents$|^cash$"),
        ("current_assets", r"^total\s+current\s+assets$"),
        ("total_assets", r"^total\s+assets$"),
        ("current_liabilities", r"^total\s+current\s+liabilities$"),
        ("total_liabilities", r"^total\s+liabilities$"),
        ("short_term_investments", r"^short[\s-]term\s+investments$|^marketable\s+securities(?:,\s*current)?$"),
        ("debt_current", r"^(?:current\s+portion\s+of\s+(?:long[\s-]term\s+)?debt|short[\s-]term\s+(?:debt|borrowings)"
                         r"|debt(?:\s+and\s+finance\s+leases)?,\s*current)"
                         r"|^convertible\s+(?:senior\s+)?notes(?:\s+payable)?(?:,\s*net)?,\s*current$"),
        ("debt_noncurrent", r"^(?:long[\s-]term\s+debt(?:,\s*net)?(?:\s+of\s+current\s+portion)?"
                            r"|debt(?:\s+and\s+finance\s+leases)?,\s*net\s+of\s+current(?:\s+portion)?)"
                            # Anthropic's $130.5B of notes, $109.7B of which outlive the IPO.
                            r"|^convertible\s+(?:senior\s+)?notes(?:\s+payable)?(?:,\s*net)?"
                            r"(?:,\s*(?:non-?\s*current|net\s+of\s+current\s+portion))?$"),
        ("stockholders_equity", r"^total\s+(?:stockholders|shareholders)'\s+(?:equity|\(deficit\)\s*equity|"
                                r"equity\s*\(deficit\)|deficit)$"),
    ],
}
_COMPILED = {k: [(f, re.compile(p, re.I)) for f, p in v] for k, v in LINES.items()}

#: Lines financials_std holds as positive amounts however a statement signs
#: them: "Purchases of property and equipment (20,737)" is capex 20,737, and
#: "Interest expense (1,945)" is interest expense 1,945.
_OUTFLOWS = {"capex", "dividends_paid", "interest_expense", "cost_of_revenue", 
             "selling_general_admin", "research_and_development"}


@dataclass
class Statement:
    kind: str
    columns: list[Column]
    values: dict[str, list[float]] = field(default_factory=dict)


def read_statement(table: dict) -> Statement | None:
    kind = statement_kind(table["before"])
    if kind is None or re.search(r"parent\s+company|registrant\s+only|condensed\s+financial\s+information\s+of",
                                 table["before"][-400:], re.I):
        return None
    rows = table["rows"]
    # The parent company's own statements (Schedule I) carry its subsidiaries
    # as one equity-method line.
    if any(re.search(r"equity\s+in\s+(?:the\s+)?(?:net\s+)?(?:gain|loss|income|earnings|\(loss\)|comprehensive)[^,]{0,30}"
                     r"of\s+(?:the\s+)?subsidiar", _clean_cell(r[0]), re.I) for r in rows if r):
        return None
    # The first line with amounts. A label of zero-width spaces is no label,
    # and a row of years is the header's.
    first = next((i for i, r in enumerate(rows) if r and _clean_cell(r[0]) and _values(r)
                  and not all(_YEAR.match(_clean_cell(c)) for c in r[1:] if _clean_cell(c) not in ("", "$"))),
                 None)
    if first is None:
        return None
    cols = columns(rows[:first], kind, table["before"])
    if not cols:
        return None
    # A "Note" column holds note numbers, not amounts.
    note = any(_clean_cell(c).lower() in ("note", "notes") for r in rows[:first] for c in r)
    mult = scale(table["before"][-400:] + " " + " ".join(c for r in rows[:first] for c in r))
    st = Statement(kind, cols)
    for r in rows[first:]:
        label = _clean(_clean_cell(r[0])) if r else ""
        if not label:
            continue
        vals = _values(r)
        if note and len(vals) == len(cols) + 1:
            vals = vals[1:]
        if len(vals) != len(cols):
            continue
        for f, pat in _COMPILED[kind]:
            if f not in st.values and pat.search(label):
                v = [x * mult for x in vals]
                st.values[f] = [abs(x) for x in v] if f in _OUTFLOWS else v
                break
    return st if st.values else None


def statements(doc: str) -> list[Statement]:
    out = []
    for t in tables(doc):
        st = read_statement(t)
        if st is not None:
            out.append(st)
    return out


# ── periods ──────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Fact:
    statement: int      # which statement in the document it was read from
    end: date
    months: int         # 0 for a balance-sheet instant
    field: str
    value: float


def facts(doc: str) -> list[Fact]:
    """Every figure the prospectus's statements give, with the statement it
    came from, so a statement that disagrees with the filings can be dropped
    whole."""
    out = []
    for i, st in enumerate(statements(doc)):
        for f, vals in st.values.items():
            for c, v in zip(st.columns, vals):
                if c.end is not None and c.months is not None:
                    out.append(Fact(i, c.end, c.months, f, v))
    return out


def periods(doc: str) -> dict[tuple[date, int], dict[str, float]]:
    """{(period_end, months): {field: value}}. The first statement to give a
    period's field wins: the registrant's own statements come before any
    acquiree's."""
    out: dict[tuple[date, int], dict[str, float]] = {}
    for x in facts(doc):
        out.setdefault((x.end, x.months), {}).setdefault(x.field, x.value)
    return out


# ── validation ───────────────────────────────────────────────────────────────

def _agrees(a: float, b: float) -> bool:
    return abs(a - b) <= max(0.005 * max(abs(a), abs(b)), 1.0e3)


def validate(found: list[Fact], filed: dict[tuple[date, int, str], float]) -> list[Fact]:
    """The facts to keep, checked against what the company's XBRL filings say
    about the same periods (`filed`: (period_end, months, field) -> value,
    months 0 for an instant).

    The 10-Qs after an IPO restate the prospectus's latest interim and its
    year-end balance sheet as comparatives, so most statements can be checked.
    A statement whose overlapping figures mostly disagree is someone else's
    (an acquiree, a predecessor, a different unit) and is dropped whole; one
    that mostly agrees loses only the lines that disagree. A statement with no
    overlap is kept.

    Net income is checked as written and as attributable to the parent, and
    the reading that agrees is kept: financials_std's net_income is the
    filer's NetIncomeLoss, which some file before and some after the
    noncontrolling interest."""
    by_stmt: dict[int, list[Fact]] = {}
    for x in found:
        by_stmt.setdefault(x.statement, []).append(x)
    keep: list[Fact] = []
    for _, xs in sorted(by_stmt.items()):
        agree, disagree, bad = 0, 0, set()
        parent = {(x.end, x.months): x for x in xs if x.field == "net_income_parent"}
        plain = {(x.end, x.months): x for x in xs if x.field == "net_income"}
        use_parent = False
        for key, x in parent.items():
            v = filed.get((x.end, x.months, "net_income"))
            if v is not None and _agrees(x.value, v) and not (key in plain and _agrees(plain[key].value, v)):
                use_parent = True
        for x in xs:
            if x.field == ("net_income" if use_parent else "net_income_parent"):
                continue
            field = "net_income" if x.field == "net_income_parent" else x.field
            v = filed.get((x.end, x.months, field))
            if v is None:
                continue
            if _agrees(x.value, v):
                agree += 1
            else:
                disagree += 1
                bad.add((x.end, x.months, field))
        if disagree > agree:
            continue
        for x in xs:
            if x.field == ("net_income" if use_parent else "net_income_parent"):
                continue
            field = "net_income" if x.field == "net_income_parent" else x.field
            if (x.end, x.months, field) not in bad:
                keep.append(Fact(x.statement, x.end, x.months, field, x.value))
    return keep


# ── the quarterly results table ──────────────────────────────────────────────

#: "Quarterly Consolidated Statements of Operations" or "Quarterly Results of
#: Operations", with nothing after it but units. The anchor keeps out the
#: sibling tables of the same section ("... as a Percentage of Revenue",
#: "Quarterly Adjusted Net Income (Loss)").
_QUARTERLY_TITLE = re.compile(
    r"quarterly\s+(?:consolidated\s+|condensed\s+)*"
    r"(?:statements?\s+of\s+operations|results\s+of\s+operations)"
    r"(?:\s*\([^()]{0,80}\))*\s*$", re.I)
_QUARTER_FIELDS = ("revenue", "cost_of_revenue", "gross_profit", "research_and_development",
                   "selling_general_admin", "operating_income", "pretax_income",
                   "income_tax_expense", "net_income", "net_income_parent")
_QUARTER_CHECKED = ("revenue", "net_income")
_QUARTER_TOLERANCE = 0.005
#: A header column that is not a single quarter.
_NOT_A_QUARTER = re.compile(
    r"\b(?:six|nine|twelve|6|9|12)[\s-]+months?|\byears?\s+ended|\bfiscal\s+years?", re.I)
#: A line of ratios: its cells are percentages, not amounts, and "Gross
#: margin" would otherwise be read as gross profit.
_RATIO_LINE = re.compile(r"margin|percent|%", re.I)


def _quarterly(table: dict) -> tuple[dict[date, dict[str, float]], float] | None:
    """{quarter_end: {field: value}} and the unit the table is stated in, from a
    table titled as the quarterly statement of operations whose header is a row
    of "Three Months Ended" dates; None for any other table. A header that also
    holds year or nine-month columns is not read: their dates are not
    quarters."""
    if not _QUARTERLY_TITLE.search(table["before"].strip()[-300:]):
        return None
    rows = table["rows"]
    first = next((i for i, r in enumerate(rows) if r and _clean_cell(r[0]) and _values(r)), None)
    if first is None:
        return None
    header = [[_clean_cell(c) for c in r] for r in rows[:first]]
    if not any(re.search(r"three\s+months\s+ended", c, re.I) for r in header for c in r):
        return None
    if any(_NOT_A_QUARTER.search(c) for r in header for c in r):
        return None
    ends = [d for r in header for c in r for m in _INSTANT.finditer(c)
            if m.group("y1") or m.group("y2") if (d := _date(m))]
    if len(ends) < 2 or len(set(ends)) != len(ends):
        return None
    mult = scale(table["before"][-400:] + " " + " ".join(c for r in header for c in r))
    out: dict[date, dict[str, float]] = {e: {} for e in ends}
    for r in rows[first:]:
        label = _clean(_clean_cell(r[0])) if r else ""
        if not label or _RATIO_LINE.search(label) or any("%" in c for c in r[1:]):
            continue
        vals = _values(r)
        if len(vals) != len(ends):
            continue
        for f, pat in _COMPILED["income"]:
            if f in _QUARTER_FIELDS and pat.search(label):
                for e, v in zip(ends, vals, strict=True):
                    out[e].setdefault(f, v * mult)
                break
    return (out, mult) if any(out.values()) else None


def _quarter_disagreement(quarters: dict[date, dict[str, float]], mult: float,
                          found: list[Fact]) -> str | None:
    """Why the table cannot be trusted, or None. Each year and year-to-date
    period the F-pages give is the sum of the quarters inside it; a period
    whose quarters are not all in the table is not checked. The tolerance is
    half a percent, or the rounding of the table's own unit, whichever is
    larger: a sum of rounded quarters is a few units off a rounded year.

    A quarter belongs to a period when it ends within the period's length
    (less three weeks) before the period's end, by days, so a 52/53-week year
    whose quarters end on a Saturday is matched as well as a calendar one.
    Only the first statement to give a figure is checked, as `periods` reads
    it: an acquiree's statements come after the registrant's."""
    first: dict[tuple[date, int, str], Fact] = {}
    for x in sorted(found, key=lambda x: x.statement):
        first.setdefault((x.end, x.months, x.field), x)
    for x in sorted(first.values(), key=lambda x: (x.end, x.months, x.field)):
        if x.months < 6 or x.months % 3 or x.field not in _QUARTER_CHECKED:
            continue
        reach = x.months * 30.4 - 21
        parts = [q for q in quarters if 0 <= (x.end - q).days < reach]
        if len(parts) != x.months // 3 or any(x.field not in quarters[q] for q in parts):
            continue
        total = sum(quarters[q][x.field] for q in parts)
        if abs(total - x.value) > max(_QUARTER_TOLERANCE * abs(x.value), mult * len(parts)):
            return (f"{x.field} for the {x.months} months to {x.end} is {x.value:,.0f} in the "
                    f"statements but its quarters sum to {total:,.0f}")
    return None


def quarterly_results(doc: str, found: list[Fact]) -> dict[date, dict[str, float]]:
    """The single quarters of the prospectus's quarterly results table, or {}
    when there is none or its sums disagree with the F-pages (`found`). The
    first table that holds up is the one used.

    Net income is the parent's share when the table gives that line and its
    quarters sum to the F-pages' net income (financials_std's definition,
    which `validate` keeps for the F-pages); otherwise the consolidated line."""
    import logging

    log = logging.getLogger(__name__)
    for t in tables(doc):
        got = _quarterly(t)
        if got is None:
            continue
        quarters, mult = got
        # Each reading is the quarters with one net income line under that name.
        plain = {e: {k: v for k, v in q.items() if k != "net_income_parent"}
                 for e, q in quarters.items()}
        readings = [plain]
        if any("net_income_parent" in q for q in quarters.values()):
            readings.insert(0, {e: {**{k: v for k, v in q.items() if k != "net_income_parent"},
                                    **({"net_income": q["net_income_parent"]}
                                       if "net_income_parent" in q else {})}
                                for e, q in quarters.items()})
        why = None if any("revenue" in q for q in quarters.values()) else "no revenue line"
        for reading in readings if why is None else []:
            why = _quarter_disagreement(reading, mult, found)
            if why is None:
                return reading
        log.warning("prospectus-financials: quarterly results table dropped: %s", why)
    return {}


# ── year to date from the 10-Qs ──────────────────────────────────────────────

#: Flows a trailing year is formed for (src/api/ttm.py's).
FLOWS = ("revenue", "gross_profit", "cost_of_revenue", "operating_income", "net_income",
         "pretax_income", "income_tax_expense", "interest_expense", "operating_cash_flow",
         "capex", "sbc", "depreciation_amortization", "dividends_paid", "buybacks")

def ytd_flows(companyfacts: dict, gaap_map: list[dict], since: date) -> list[dict]:
    """Six- and nine-month flows the 10-Qs filed after `since` report, which
    financials_std cannot turn into quarters without the first quarter, which
    the company never filed in XBRL. SpaceX's June 10-Q gives operating cash
    flow and capex only for the six months. Rows: {end, months, field, value,
    filed}, the latest filing of each."""
    gaap = (companyfacts.get("facts") or {}).get("us-gaap") or {}
    best: dict[tuple[date, int, str], dict] = {}
    for spec in gaap_map:
        f = spec["field"]
        if f not in FLOWS:
            continue
        # A `net_floor` tag is no figure of its own (normalize._net_interest_over_the_debt_note).
        for tag in [t for t in spec.get("tags") or [] if t != spec.get("net_floor")]:
            units = (gaap.get(tag) or {}).get("units") or {}
            pts = units.get("USD") or []
            hits = []
            for p in pts:
                if not p.get("start") or p.get("form") not in ("10-Q", "10-Q/A"):
                    continue
                s, e = date.fromisoformat(p["start"]), date.fromisoformat(p["end"])
                days = (e - s).days
                months = 6 if 170 <= days <= 190 else 9 if 260 <= days <= 285 else None
                filed = date.fromisoformat(p["filed"])
                if months is None or filed < since:
                    continue
                v = abs(p["val"]) if spec.get("sign") == "abs" else p["val"]
                hits.append(((e, months, f), {"end": e, "months": months, "field": f,
                                              "value": float(v), "filed": filed}))
            if hits:
                for k, row in hits:
                    if k not in best or row["filed"] >= best[k]["filed"]:
                        best[k] = row
                break                   # first tag present wins, as in normalize
    return list(best.values())


#: "<classes> common stock to be outstanding after this offering[ and ...] N shares".
_AFTER_OFFERING = re.compile(
    r"((?:class\s+[a-z]\b[,\s]*(?:and\s+)?)*)common\s+stock\s+(?:to\s+be\s+|that\s+will\s+be\s+)?"
    r"outstanding\s+(?:immediately\s+)?after\s+(?:this|the)\s+offering([^0-9]{0,120}?)"
    r"([\d,]{1,20})\s+shares?\b", re.I)
#: Words between the label and the number that make it some other count: the
#: pre-offering base a summary is "based on", what it "excludes".
_NOT_THE_COUNT = re.compile(r"\b(based|exclud|includ|reflect|assum|held|issuable|reserved)", re.I)
#: "Class A common stock: 63,653,980 shares" listed under a generic label.
_CLASS_ITEM = re.compile(r"[\s:;,.-]*class\s+([a-z])\s+common\s+stock\s*:?\s*([\d,]{1,20})\s+shares?\b",
                         re.I)


#: "(or 13,366,642,276 shares if the underwriters exercise their option ...)"
#: right after a count: the count once the option is exercised in full.
_WITH_OPTION = re.compile(r"\s*\(\s*or\s+([\d,]{1,20})\s+shares?\b[^)]{0,200}?underwriter", re.I)


def _offering_counts(doc: str) -> tuple[float | None, float | None]:
    """(shares after the offering, the same once the underwriters' option is
    exercised in full) from the prospectus summary; the second None when the
    summary gives no such alternative."""
    text = _plain(doc)
    by_class: dict[str, tuple[float, float | None]] = {}
    total: tuple[float, float | None] | None = None

    def alt(pos: int) -> float | None:
        w = _WITH_OPTION.match(text, pos)
        return float(w.group(1).replace(",", "")) if w else None

    for m in _AFTER_OFFERING.finditer(text):
        between = m.group(2)
        classes = re.findall(r"class\s+([a-z])\b", m.group(1), re.I)
        if _NOT_THE_COUNT.search(between):
            continue
        if not classes and re.search(r"class\s+[a-z]\b", between, re.I):
            # A generic label over a list of classes: read the list.
            items, pos = {}, m.start(2)
            while (it := _CLASS_ITEM.match(text, pos)) is not None:
                pos = it.end()
                items[it.group(1).upper()] = (float(it.group(2).replace(",", "")), alt(pos))
                # "(or 66,153,980 shares if the underwriters ...)" before the next class.
                if (paren := re.match(r"\s*\([^)]{0,300}\)", text[pos:])) is not None:
                    pos += paren.end()
            for k, v in items.items():
                by_class.setdefault(k, v)
            continue
        n = float(m.group(3).replace(",", "") or 0)
        if len(classes) >= 2:
            if total is None or n > total[0]:
                total = (n, alt(m.end()))
        else:
            by_class.setdefault(classes[0].upper() if classes else "", (n, alt(m.end())))
    if total and total[0]:
        return total
    if not by_class or not sum(n for n, _ in by_class.values()):
        return None, None
    with_option = [w for _, w in by_class.values() if w is not None]
    return (sum(n for n, _ in by_class.values()),
            sum(w if w is not None else n for n, w in by_class.values()) if with_option else None)


def shares_after_offering(doc: str) -> float | None:
    """The shares in issue once the offering closes, from the prospectus
    summary, before the underwriters' option. A company with no 10-Q has no
    cover page to give its share count; this is it. Several classes: the line
    naming them all when there is one, else the classes added up. None when
    the summary does not say plainly."""
    return _offering_counts(doc)[0]


def option_room(doc: str) -> float | None:
    """The shares a full exercise of the underwriters' option adds, by the
    prospectus summary's own "(or N shares if the underwriters exercise their
    option)": Anthropic's 147,000,000. An option the selling stockholders sell
    adds none, and the summary gives no alternative for it. None when the
    summary gives none."""
    count, with_option = _offering_counts(doc)
    return with_option - count if count is not None and with_option is not None else None


#: A capitalization table's line for one class of common stock, which states
#: its share counts: "Class A common stock, par value $0.00001 per share: ...".
_CLASS_ROW = re.compile(r"^(?:class\s+([a-z])\s+)?common\s+stock\b", re.I)
#: Any line naming common stock before its first comma, colon or semicolon,
#: and stating a par value: "Class B convertible common stock, $0.0001 par
#: value; ...", "Non-voting common stock, ...".
_ANY_COMMON_ROW = re.compile(r"^[^,:;]{0,80}\bcommon\s+stock\b", re.I)
#: "7,583,103,996 shares issued and outstanding", "4,789,697,318 shares
#: outstanding", "1 share issued and outstanding", "no shares authorized,
#: issued and outstanding".
_OUTSTANDING = re.compile(
    r"\b(\d[\d,]*|no|one)\s+(?:shares?\s+)?(?:authori[sz]ed,?\s+)?(?:issued,?\s+and\s+)?"
    r"outstanding\b", re.I)


def accounting_shares(doc: str) -> float | None:
    """The shares outstanding for accounting once the offering closes: the
    capitalization table's "as adjusted" count of each class, added up. Where
    a class gives both, the outstanding count, not the issued one: Anthropic
    issued 846.8M Class N shares to its own subsidiary, which count as legally
    outstanding on the cover but not in its accounts, as treasury stock would
    not. None when a common-stock line in the table cannot be read, or is of
    a class this does not know, since a total short of a class is worse than
    the cover's."""
    for t in tables(doc):
        counts: dict[str, float] = {}
        for row in t["rows"]:
            label = _clean_cell(row[0]) if row else ""
            if not re.search(r"par\s+value|authori[sz]ed", label, re.I):
                continue
            m = _CLASS_ROW.match(label)
            if m is None:
                if _ANY_COMMON_ROW.match(label):
                    counts = {}             # a common-stock class not read: no total
                    break
                continue
            # The last clause that says "as adjusted" and holds a count: "...;
            # N shares authorized, actual, pro forma and pro forma as adjusted;
            # ...; M shares issued and outstanding, pro forma as adjusted".
            hits = next((h for c in reversed(label.split(";"))
                         if re.search(r"\bas\s+adjusted\b", c, re.I)
                         and (h := _OUTSTANDING.findall(c))), None)
            if not hits:
                counts = {}
                break
            # "X, Y and Z shares ... actual, pro forma and as adjusted, respectively": the last.
            n = hits[-1].lower()
            value = 0.0 if n == "no" else 1.0 if n == "one" else float(n.replace(",", ""))
            counts.setdefault((m.group(1) or "").upper(), value)
        if counts:
            return sum(counts.values())
    return None


#: The cover's offering: "50,000,000 shares of common stock", "34,213,618
#: shares of our Class A common stock".
_OFFERED = re.compile(
    r"\b(\d{1,3}(?:,\d{3})+)\s+shares\s+of\s+(?:our\s+)?(?:class\s+[a-z]\s+)?common\b", re.I)
#: How far into the document the cover page runs.
_COVER_CHARS = 6000


def shares_offered(doc: str) -> float | None:
    """The shares the prospectus offers: the first count its cover names, or
    None when it names none."""
    m = _OFFERED.search(_plain(doc)[:_COVER_CHARS])
    return float(m.group(1).replace(",", "")) if m else None


def share_count(doc: str) -> tuple[float, str] | None:
    """The share count once the offering closes and the `source` that names
    its basis: the capitalization table's accounting count when it reads, or
    the cover's legal total. A count above the legal total, or at half of it
    or less, is a misread table, not shares held in the group."""
    import logging

    log = logging.getLogger(__name__)
    cover = shares_after_offering(doc)
    acct = accounting_shares(doc)
    offered = shares_offered(doc)
    if acct and offered and acct * 10 < offered <= acct * 1000:
        # Fewer shares in issue after the offering than a tenth of those it
        # sells: the table's "in thousands" covers its counts too (CSQR:
        # 155,021 against 50,000,000 offered).
        log.info("prospectus-financials: capitalization count %s against %s offered, "
                 "read in thousands", f"{acct:,.0f}", f"{offered:,.0f}")
        acct *= 1000
    if acct and (cover is None or 0.5 * cover <= acct <= cover):
        log.info("prospectus-financials: shares from the capitalization table, %s (cover %s)",
                 f"{acct:,.0f}", f"{cover:,.0f}" if cover else "none")
        return acct, "424B4 capitalization"
    if acct:
        log.warning("prospectus-financials: capitalization count %s against the cover's %s, "
                    "the cover is used", f"{acct:,.0f}", f"{cover:,.0f}")
    return (cover, "424B4") if cover else None


def _plain(doc: str) -> str:
    import html as _html

    return re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", doc))).strip()


#: An exercise that happened: "exercised", "exercise in full", "full exercise",
#: "partial exercise", "exercise in part".
_EXERCISED = re.compile(
    r"\bexercised\b|\bexercise\s+in\s+(?:full|part)\b|\b(?:full|partial)\s+exercise\b", re.I)
#: A sentence about an option that may yet be exercised, or never was. "May"
#: followed by a day is the month.
_NOT_EXERCISED = re.compile(
    r"\b(?:grant\w*|may(?!\s+\d)|might|if|would|unless|not|expire\w*|exercisable)\b"
    r"|\bto\s+exercise\b|\bhave\s+\d+\s+days\b", re.I)
_FULL_EXERCISE = re.compile(
    r"exercis\w*\s+in\s+full|in\s+full\s+by\s+the\s+underwriters|full\s+exercise"
    r"|exercised\s+(?:their|its|the)\s+option[^.]{0,80}?\s+in\s+full", re.I)
_SHARES_N = r"(\d{1,3}(?:,\d{3})+)\s+(?:additional\s+)?shares\b"
#: "option to purchase from the Company an additional 147,000,000 shares".
_OPTION_THEN_N = re.compile(r"\boption\b[^.]{0,200}?\b" + _SHARES_N, re.I)
#: "1,500,000 shares issued pursuant to the exercise in full", "600,000 shares
#: sold pursuant to the partial exercise", "1,500,000 shares pursuant to the
#: underwriters' exercise": a count tied to the exercise itself.
_N_BY_EXERCISE = re.compile(
    _SHARES_N + r"(?:\s+(?:sold|issued|purchased))?\s+"
    r"(?:pursuant\s+to|upon|from|in\s+connection\s+with|as\s+a\s+result\s+of)\s+(?:the\s+)?(?:underwriters?[’']?s?\s+)?(?:full\s+|partial\s+)?exercise",
    re.I)
_SELLING = re.compile(r"\bselling\s+(?:stock|share)holders?\b", re.I)
_FROM_COMPANY = r"(?:from|by)\s+(?:the\s+company|us)\b(?!\s+and\s+(?:the\s+|certain\s+)?selling)"
#: "147,000,000 shares from the Company": the company's part of a mixed option.
_COMPANY_PART = re.compile(r"(\d{1,3}(?:,\d{3})+)\s+(?:additional\s+)?shares\s+"
                           r"(?:of\s+[\w\s]{0,30}?stock\s+)?(?:were\s+)?(?:sold\s+|issued\s+|purchased\s+)?"
                           + _FROM_COMPANY, re.I)


class Exercise(NamedTuple):
    """An exercise of the underwriters' option an 8-K reports. `shares` is
    None when it gives no count; `by` is who sold the shares: "company",
    "selling" (stockholders, so no new shares), or "mixed" when both and the
    company's part is not stated."""
    shares: float | None
    full: bool
    by: str


def underwriters_option(doc: str) -> Exercise | None:
    """The exercise of the underwriters' option the 8-K that reports the
    offering closed gives: Anthropic's "includes the exercise in full by the
    underwriters of their option to purchase from the Company an additional
    147,000,000 shares". None when it reports none: an option granted, still
    exercisable, or not exercised is no shares. The count is the one after
    "option" or the one tied to the exercise, never the offering's."""
    for s in re.split(r"(?<=[.!?])\s+(?=[A-Z“\"(])", _plain(doc)):
        if not re.search(r"underwriter", s, re.I) or not re.search(r"\boption\b", s, re.I):
            continue
        full = bool(_FULL_EXERCISE.search(s))
        if not _EXERCISED.search(s) or _NOT_EXERCISED.search(s) \
                or (re.search(r"\bup\s+to\b", s, re.I) and not full):
            continue
        m = _OPTION_THEN_N.search(s) or _N_BY_EXERCISE.search(s)
        shares = float(m.group(1).replace(",", "")) if m else None
        # Who sold is read from the exercise on: the offering before it may
        # name the selling stockholders of the base shares.
        at = _EXERCISED.search(s).start()
        scope = s[min(m.start(), at) if m else at:]
        by = "company"
        if _SELLING.search(scope):
            part = _COMPANY_PART.search(scope)
            if part is not None:
                shares = float(part.group(1).replace(",", ""))
            elif re.search(r"(?:from|by)\s+(?:the\s+company|us)\b", scope, re.I):
                by = "mixed"
            else:
                by = "selling"
        return Exercise(shares, full, by)
    return None


def option_shares(doc: str, closing_8ks: Sequence[str]) -> tuple[float, bool] | None:
    """(new shares, in full) from the underwriters' option, by the 8-Ks that
    report its exercise, checked against the prospectus's own room for it
    (`option_room`). Only shares the company sold count: those the selling
    stockholders sold were in issue already. A full exercise is the room; part
    exercises add up, and reaching the room makes them full. None, logged,
    when nothing is exercised, the company's part of a mixed option is not
    stated, or the counts disagree with the room."""
    import logging

    log = logging.getLogger(__name__)
    room = option_room(doc)
    company = []
    for e in (underwriters_option(t) for t in closing_8ks):
        if e is None:
            continue
        if e.by != "company":
            log.info("prospectus-financials: option exercise by %s not counted (%s shares)",
                     "the selling stockholders" if e.by == "selling" else "a mix, the company's "
                     "part not stated,", f"{e.shares:,.0f}" if e.shares else "?")
            continue
        company.append(e)
    if not company:
        return None
    if any(e.full for e in company):
        stated = {e.shares for e in company if e.full and e.shares is not None}
        if room is not None and (not stated or stated == {room}):
            return room, True
        if room is None and len(stated) == 1:
            return stated.pop(), True
        log.warning("prospectus-financials: full option exercise of %s shares against a room "
                    "of %s, not counted", sorted(stated), room)
        return None
    if any(e.shares is None for e in company):
        log.warning("prospectus-financials: a part exercise with no count, not counted")
        return None
    total = sum(e.shares for e in company if e.shares is not None)
    if room is not None and total > room:
        log.warning("prospectus-financials: option exercises of %s shares beyond a room of %s, "
                    "not counted", f"{total:,.0f}", f"{room:,.0f}")
        return None
    return total, room is not None and total == room


#: "If the underwriters' option ... were exercised in full, <items> would be
#: <values>, respectively".
_IF_FULL = re.compile(
    r"if\s+the\s+underwriters[’']?\s+option\b[^.]{0,200}?\bexercised\s+in\s+full,\s*"
    r"(?P<items>[^.]{0,800}?)\s+would\s+(?:have\s+)?be(?:en)?\s+(?P<vals>.{0,600}?)"
    r",?\s+respectively", re.I)
_AMOUNT = re.compile(r"\$\s*(\()?\s*(\d[\d,]*(?:\.\d+)?)\s*\)?\s*(billion|million|thousand)?"
                     r"|(\d[\d,]*)\s+shares\b", re.I)
_CASH_AND_INVESTMENTS_PAT = (r"cash,?\s+cash\s+equivalents,?\s+and\s+"
                             r"(?:short[\s-]term\s+investments|marketable\s+securities)")
_OPTION_ITEMS = (("_combined", _CASH_AND_INVESTMENTS_PAT),
                 ("cash_and_equivalents", r"cash\s+and\s+cash\s+equivalents"),
                 ("total_assets", r"total\s+assets"),
                 ("stockholders_equity",
                  r"total\s+(?:stockholders|shareholders)[’']?\s+equity(?:\s+\(deficit\))?"))


def _option_figures(doc: str) -> dict[str, float]:
    """The prospectus's own figures for a full exercise of the underwriters'
    option, by the name it gives each: "pro forma as adjusted cash, cash
    equivalents, and short-term investments; ...; total stockholders' equity
    (deficit); ... would be $244.6 billion, ..., $141.1 billion, ...". Items
    and values are paired by position only once the counts agree; items not
    mapped (paid-in capital, capitalization, shares) are left out."""
    out: dict[str, float] = {}
    for m in _IF_FULL.finditer(_plain(doc)):
        parts = _option_items(m.group("items"))
        values = [_option_amount(v) for v in _AMOUNT.finditer(m.group("vals"))]
        if len(values) != len(parts):
            continue
        for part, value in zip(parts, values, strict=True):
            name = re.sub(r"^\s*(?:and\s+)?(?:(?:pro\s+forma\s+)?as\s+adjusted\s+|pro\s+forma\s+)?",
                          "", part)
            name = re.sub(r"\s+as\s+of\s+.*$", "", name).strip()
            for name_of, pat in _OPTION_ITEMS:
                if value is not None and re.fullmatch(pat, name, re.I):
                    out.setdefault(name_of, value)
                    break
    return out


def _option_items(items: str) -> list[str]:
    """The item names of an "if exercised in full" sentence, in order. Split
    on semicolons when it uses them; otherwise on commas and "and", keeping
    whole the cash lines whose names hold both."""
    if ";" in items:
        return items.split(";")
    keep: list[str] = []

    def hold(x: re.Match) -> str:
        keep.append(x.group(0))
        return f"\x00{len(keep) - 1}\x00"

    held = re.sub(rf"{_CASH_AND_INVESTMENTS_PAT}|cash\s+and\s+cash\s+equivalents", hold, items,
                  flags=re.I)
    return [re.sub(r"\x00(\d+)\x00", lambda x: keep[int(x.group(1))], p)
            for p in re.split(r",\s*(?:and\s+)?|\s+and\s+", held)]


def _option_amount(v: re.Match) -> float | None:
    """A dollar amount of the sentence in dollars; None for a share count or
    an amount whose units it does not state."""
    if v.group(4):
        return None
    mult = {"billion": 1e9, "million": 1e6, "thousand": 1e3}.get((v.group(3) or "").lower())
    if mult is None:
        return None
    amount = float(v.group(2).replace(",", ""))
    # Whole dollars: $244.6 billion is not 244,599,999,999.99997.
    return float(round((-amount if v.group(1) else amount) * mult))


def as_adjusted_with_option(doc: str, base: dict[str, float]) -> dict[str, float] | None:
    """The as-adjusted balance (`base`, from `as_adjusted`) once the
    underwriters' option is exercised in full, from the figures the prospectus
    gives for that case. The proceeds are cash: the investments stay as they
    were, total assets rise by the cash, liabilities and debt do not move.
    None when the prospectus gives no cash figure for a full exercise."""
    given = _option_figures(doc)
    cash, inv = base.get("cash_and_equivalents"), base.get("short_term_investments")
    if cash is None:
        return None
    if "_combined" in given and inv is not None:
        new_cash = given["_combined"] - inv
    elif "cash_and_equivalents" in given:
        new_cash = given["cash_and_equivalents"]
    else:
        return None
    delta = new_cash - cash
    if delta < 0:                       # an option adds cash; less is a misread
        return None
    out = dict(base, cash_and_equivalents=new_cash)
    if "total_assets" in given:
        out["total_assets"] = given["total_assets"]
    elif "total_assets" in base:
        out["total_assets"] = base["total_assets"] + delta
    if "stockholders_equity" in given:
        out["stockholders_equity"] = given["stockholders_equity"]
    elif "stockholders_equity" in base:
        out["stockholders_equity"] = base["stockholders_equity"] + delta
    return out


#: "Cash, cash equivalents, and short-term investments": one line for two fields.
_CASH_AND_INVESTMENTS = re.compile(rf"^{_CASH_AND_INVESTMENTS_PAT}$", re.I)


def _units(items: list[tuple[str, float, float]], last: dict[str, float], stated: float | None) -> float | None:
    """The multiplier an as-adjusted table is in, checked against its own
    "Actual" column, which is the latest statement balance: a summary table
    titled without units was read a thousandfold small. The stated units when
    nothing overlaps; None when nothing says, or the overlap disagrees."""
    pairs = []
    for field, actual, _ in items:
        if field == "_combined":
            cash, inv = last.get("cash_and_equivalents"), last.get("short_term_investments")
            ref = cash + inv if cash is not None and inv is not None else None
        else:
            ref = last.get(field)
        if ref and actual:
            pairs.append((actual, ref))
    if not pairs:
        return stated
    for k in (stated or 1.0, 1.0, 1e3, 1e6, 1e9):
        if sum(abs(a * k - r) <= 0.02 * abs(r) for a, r in pairs) * 2 >= len(pairs) + 1 or \
                (len(pairs) == 1 and abs(pairs[0][0] * k - pairs[0][1]) <= 0.02 * abs(pairs[0][1])):
            return k
    return None


def as_adjusted(doc: str, last: dict[str, float]) -> dict[str, float]:
    """The balance sheet once the offering closes: the "as adjusted" column of
    the prospectus's capitalization and balance-sheet summary tables. The
    statements stop at the quarter before the IPO, with the notes and
    preferred that convert at listing and none of the proceeds: Anthropic's
    September balance had -$149.9B of equity, $130.5B of notes and $131.8B of
    cash and investments, and after the offering $128.9B, $109.7B and $232.4B.

    `last` is the latest statement balance. It checks each table's units, and
    splits a combined cash-and-investments line: the proceeds go to cash, the
    investments stay as they were. Empty when no table has the column."""
    out: dict[str, float] = {}
    combined = None
    for t in tables(doc):
        head = [[_clean_cell(c) for c in r] for r in t["rows"][:3]]
        flat = [c for r in head for c in r]
        col_text = [re.sub(r"\s+", "", c).lower() for c in flat]
        if not any("asadjusted" in c for c in col_text) or not any(c == "actual" for c in col_text):
            continue
        items: list[tuple[str, float, float]] = []
        for row in t["rows"]:
            if not row or not row[0].strip():
                continue
            vals = _values(row)
            if len(vals) < 2:
                continue
            label = _clean(row[0])
            if _CASH_AND_INVESTMENTS.match(label):
                items.append(("_combined", vals[0], vals[-1]))   # the as-adjusted column is the last
                continue
            for field, pat in _COMPILED["balance"]:
                if pat.search(label):
                    items.append((field, vals[0], vals[-1]))
                    break
        text = t["before"][-300:] + " " + " ".join(flat)
        stated = scale(text)
        k = _units(items, last, stated if (stated != 1.0 or re.search(r"in\s+dollars", text, re.I)) else None)
        if k is None:
            continue
        for field, actual, adjusted in items:
            if field == "_combined":
                combined = combined or (actual * k, adjusted * k)
            elif field not in out:
                out[field] = adjusted * k
    if combined is not None and "cash_and_equivalents" not in out:
        actual, adjusted = combined
        cash, inv = last.get("cash_and_equivalents"), last.get("short_term_investments")
        if cash is not None and inv is not None and abs(cash + inv - actual) <= 0.005 * abs(actual):
            out["cash_and_equivalents"] = cash + adjusted - actual
            out["short_term_investments"] = inv
        elif inv is None:
            out["cash_and_equivalents"] = adjusted
    return out


#: A prospectus period's length → the period_type financials_std and the
#: trailing-year reader know it by.
def period_type(months: int) -> str:
    return {12: "annual", 3: "quarterly", 0: "instant"}.get(months, f"ytd{months}")


def rows_for(symbol: str, cik: int, listing: dict, doc: str, filed: dict,
             ytd: list[dict], closing_8ks: Sequence[str] = ()) -> list[dict]:
    """The table's rows for one company: its prospectus's validated statements,
    then its 10-Qs' year-to-date flows. `closing_8ks` are the 8-Ks after the
    IPO that report the underwriters' option exercised, once there are any:
    the shares the company sold under it are added to the count
    (`option_shares`), and a full exercise takes the prospectus's balance for
    that case. Until then the rows are the prospectus's base case."""
    import logging

    log = logging.getLogger(__name__)
    option = option_shares(doc, closing_8ks) if closing_8ks else None
    out = []
    found = validate(facts(doc), filed)
    for x in found:
        out.append({"symbol": symbol, "cik": cik, "accession": listing["accession"],
                    "ipo_date": listing["ipo_date"], "source": "424B4",
                    "period_end": x.end, "months": x.months, "period_type": period_type(x.months),
                    "field": x.field, "value": x.value,
                    "filed": listing["ipo_date"], "first_filed": listing["ipo_date"]})
    # The balance once the offering closes, dated the IPO: after the last
    # statement balance, so it is the one a trailing read takes.
    instants = [x for x in found if x.months == 0]
    latest = max((x.end for x in instants), default=None)
    if latest is None or latest < listing["ipo_date"]:
        last = {x.field: x.value for x in instants if x.end == latest}
        adjusted, source = as_adjusted(doc, last), "424B4 as adjusted"
        if adjusted and option is not None:
            full = as_adjusted_with_option(doc, adjusted) if option[1] else None
            if full is not None:
                adjusted, source = full, "424B4 as adjusted + 8-K option"
            else:
                # The prospectus gives a balance only for a full exercise.
                how = ("exercised in full but no balance for it" if option[1]
                       else "exercised in part")
                log.info("prospectus-financials: %s option of %s shares %s; the base as-adjusted "
                         "balance is kept", symbol, f"{option[0]:,.0f}", how)
        for field, value in adjusted.items():
            out.append({"symbol": symbol, "cik": cik, "accession": listing["accession"],
                        "ipo_date": listing["ipo_date"], "source": source,
                        "period_end": listing["ipo_date"], "months": 0, "period_type": "instant",
                        "field": field, "value": value,
                        "filed": listing["ipo_date"], "first_filed": listing["ipo_date"]})
    counted = share_count(doc)
    if counted:
        shares, source = counted
        if option is not None:
            shares, source = shares + option[0], source + " + 8-K option"
        log.info("prospectus-financials: %s shares_outstanding %s from %s",
                 symbol, f"{shares:,.0f}", source)
        out.append({"symbol": symbol, "cik": cik, "accession": listing["accession"],
                    "ipo_date": listing["ipo_date"], "source": source,
                    "period_end": listing["ipo_date"], "months": 0, "period_type": "instant",
                    "field": "shares_outstanding", "value": shares,
                    "filed": listing["ipo_date"], "first_filed": listing["ipo_date"]})
    # The quarters the F-pages do not give. An F-page's own 3-month value wins.
    have = {(x.end, x.field) for x in found if x.months == 3}
    for end, vals in sorted(quarterly_results(doc, found).items()):
        for field, value in vals.items():
            if (end, field) in have:
                continue
            out.append({"symbol": symbol, "cik": cik, "accession": listing["accession"],
                        "ipo_date": listing["ipo_date"], "source": "424B4 quarterly",
                        "period_end": end, "months": 3, "period_type": period_type(3),
                        "field": field, "value": value,
                        "filed": listing["ipo_date"], "first_filed": listing["ipo_date"]})
    seen = {(r["period_end"], r["months"], r["field"]) for r in out}
    for y in ytd:
        if (y["end"], y["months"], y["field"]) in seen:
            continue
        out.append({"symbol": symbol, "cik": cik, "accession": listing["accession"],
                    "ipo_date": listing["ipo_date"], "source": "10-Q",
                    "period_end": y["end"], "months": y["months"], "period_type": period_type(y["months"]),
                    "field": y["field"], "value": y["value"],
                    "filed": y["filed"], "first_filed": y["filed"]})
    return out


# ── into financials_std ──────────────────────────────────────────────────────
#
# Every reader but /v1/fundamentals reads financials_std: compute:metrics,
# ratings, /v1/statements, /v1/ratios, /v1/explain and the API's fair value.
# Until its first 10-K a new listing had none of them, so its prospectus's
# periods are copied there too. They only fill: a figure the company's own
# filings carry is never bridged, and once its 10-K files a period, the later
# `filed` wins every `argMax(value, filed)` read.

#: financials_std's `tag` for a bridged row: `prospectus:<accession>`, with
#: `:quarterly` for a quarter from the quarterly results table.
BRIDGE_TAG = "prospectus:"
BRIDGE_MAP_VERSION = "prospectus"


def _effective_month(d: date) -> int:
    """The month a period ending on `d` closes: a 52/53-week year or quarter
    can end in the first days of the next month (4 October for September)."""
    return (d - timedelta(days=7)).month


def _fiscal(end: date, fye_month: int) -> tuple[int, int]:
    """(fiscal year, quarter) of a period ending `end` in a year that closes in
    `fye_month`; the year is named for the calendar year it ends in, as the
    filers' own DocumentFiscalYearFocus mostly is."""
    eff = end - timedelta(days=7)
    y = eff.year if eff.month <= fye_month else eff.year + 1
    months = (y - eff.year) * 12 + fye_month - eff.month
    return y, 4 - months // 3


def _fye_month(rows: list[dict], profile: str | None) -> int:
    """The month the company's fiscal year closes: its prospectus's own latest
    year, else its company profile's `fiscal_year_end` ("MMDD"), else December.
    The prospectus first, because EDGAR's profile is wrong for some filers
    (company_guidance.fiscal_year_ends)."""
    years = [r["period_end"] for r in rows if r["months"] == 12 and _bridged_source(r)]
    if years:
        return _effective_month(max(years))
    if profile and len(profile) == 4 and profile.isdigit():
        try:
            return _effective_month(date(2000, int(profile[:2]), int(profile[2:])))
        except ValueError:
            pass
    return 12


def _bridged_source(r: dict) -> bool:
    """A row from the prospectus's own statements: its F-pages, its quarterly
    results table, or its share count. Not the as-adjusted balance (pro forma
    for the offering, no period) nor a 10-Q's year to date."""
    s = r["source"]
    return s.startswith("424B4") and "as adjusted" not in s


def bridge_rows(rows: list[dict], filed: set[tuple] | frozenset = frozenset(),
                fye: dict[str, str] | None = None,
                statements: dict[str, str] | None = None) -> list[dict]:
    """financials_std rows for the prospectus rows `rows` (`rows_for`'s):
    each year and quarter's flows, each balance sheet (annual at the fiscal
    year end, else quarterly), and the share count as a cover row at the
    listing, where `cover_shares` and market value read it.

    `filed` holds the (symbol, statement, period_end, period_type, field) the
    company's own filings already carry, which are left alone. `fye` is each
    symbol's company-profile fiscal year end ("MMDD"), used where the
    prospectus has no year of its own. `statements` maps a field to its
    statement (gaap_map's); a field it lacks is not bridged.

    Six- and nine-month flows are not bridged: financials_std holds quarters
    and years only. A fourth quarter could be had as the year less nine
    months, but the quarterly results table already gives it where it is
    published, and `normalize._ytd_to_quarters` needs each period's start,
    which a prospectus column does not give."""
    if statements is None:
        from src.transform.normalize import load_map

        statements = {f["field"]: f.get("statement", "income") for f in load_map()}
    fye = fye or {}
    # A balance the filings carry is filled whatever its period_type: a
    # 10-Q's comparative year-end balance is labelled quarterly where the
    # bridge would write it annual.
    balances = {(k[0], k[2], k[4]) for k in filed if k[1] == "balance"}
    by_symbol: dict[str, list[dict]] = {}
    for r in rows:
        if _bridged_source(r):
            by_symbol.setdefault(r["symbol"], []).append(r)
    out = []
    for symbol, rs in by_symbol.items():
        month = _fye_month(rs, fye.get(symbol))
        for r in rs:
            stmt = statements.get(r["field"])
            if stmt is None:
                continue
            fy, q = _fiscal(r["period_end"], month)
            tag = BRIDGE_TAG + r["accession"]
            if r["field"] == "shares_outstanding":
                if stmt != "dei" or r["months"] != 0:
                    continue
                # A cover row of its own date, as a 10-Q's cover count before
                # it is moved onto a period: `cover_shares` reads every
                # period_type, and no statement shows a period that holds
                # only a cover count.
                ptype, fp = "quarterly", f"Q{q}"
            elif r["months"] == 0:
                if stmt != "balance":
                    continue
                # The year end itself, not any date in the fourth quarter.
                at_year_end = q == 4 and _effective_month(r["period_end"]) == month
                ptype, fp = ("annual", "FY") if at_year_end else ("quarterly", f"Q{q}")
                if (symbol, r["period_end"], r["field"]) in balances:
                    continue
            elif r["months"] in (3, 12):
                if stmt not in ("income", "cashflow"):
                    continue
                ptype = "annual" if r["months"] == 12 else "quarterly"
                fp = "FY" if ptype == "annual" else f"Q{q}"
                if r["source"] == "424B4 quarterly":
                    tag += ":quarterly"
            else:
                continue
            if (symbol, stmt, r["period_end"], ptype, r["field"]) in filed:
                continue
            out.append({"symbol": symbol, "cik": r["cik"], "statement": stmt,
                        "period_end": r["period_end"], "period_type": ptype, "fy": fy, "fp": fp,
                        "field": r["field"], "value": r["value"],
                        "filed": r["ipo_date"], "first_filed": r["ipo_date"],
                        "map_version": BRIDGE_MAP_VERSION, "tag": tag})
    return out


# ── build ────────────────────────────────────────────────────────────────────

#: A prospectus is read for listings this recent: the year fair value uses it,
#: and a little before, so a weekly run never misses one.
FETCH_WINDOW_DAYS = 400


def _filed_overlaps(ch, symbol: str) -> dict[tuple[date, int, str], float]:
    """(period_end, months, field) -> the XBRL value, months 0 for an instant.
    The bridge's own rows are not filings: checked against them, the
    prospectus would agree with itself."""
    out: dict[tuple[date, int, str], float] = {}
    for pe, pt, f, st, v in ch.query(
            "SELECT period_end, period_type, field, any(statement), argMax(value, filed) "
            "FROM financials_std FINAL WHERE symbol = %(s)s AND NOT startsWith(tag, %(t)s) "
            "GROUP BY period_end, period_type, field",
            parameters={"s": symbol, "t": BRIDGE_TAG}).result_rows:
        if st == "balance":
            out.setdefault((pe, 0, f), v)
        else:
            out[(pe, 12 if pt == "annual" else 3, f)] = v
    return out


def _prospectus(root: str, cik: int, accession: str, doc: str | None,
                index_url: str | None = None) -> str:
    """A filing's main document, from the bronze cache or EDGAR: the
    prospectus, or with `doc` None the document an 8-K's index page names
    (`index_url`). An index naming no 8-K document is kept as an empty one,
    so it is not asked again; a fetch that fails is not kept."""
    import gzip
    from pathlib import Path

    from src.ingest import sec

    path = Path(root) / "bronze" / "sec" / "prospectus" / f"{cik}_{accession}.htm.gz"
    if path.exists():
        return gzip.decompress(path.read_bytes()).decode("utf-8", errors="replace")
    if doc is not None:
        html = sec.get_text(sec.doc_url(str(cik), accession, doc))
    else:
        url = sec.main_document(index_url) if index_url else None
        html = sec.get_text(url) if url else ""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(html.encode("utf-8")))
    return html


#: The 8-Ks that report the underwriters' option are filed within this many
#: days of the listing: the option runs 30 days from the prospectus, and its
#: 8-K follows within four business days.
CLOSING_8K_DAYS = 35


def closing_8k_events(ch, listings: Sequence[tuple[int, date]]) -> dict[int, list[tuple]]:
    """cik -> [(accession, filed, index url)] oldest first: the 8-Ks
    (eightk_events) each listing's company filed since the earliest IPO
    among them, in one query for the whole run."""
    if not listings:
        return {}
    out: dict[int, list[tuple]] = {}
    for cik, accession, filed, url in ch.query(
            "SELECT cik, accession, min(filed), any(url) FROM eightk_events FINAL "
            "WHERE cik IN %(c)s AND filed >= %(a)s GROUP BY cik, accession",
            parameters={"c": [c for c, _ in listings],
                        "a": min(d for _, d in listings)}).result_rows:
        out.setdefault(int(cik), []).append((accession, filed, url))
    for events in out.values():
        events.sort(key=lambda e: (e[1], e[0]))
    return out


def _closing_8ks(root: str, cik: int, ipo_date: date, events: Sequence[tuple]) -> list[str]:
    """The 8-Ks among `events` (`closing_8k_events`) filed within
    CLOSING_8K_DAYS of the IPO that report an exercise of the underwriters'
    option, oldest first. Each is fetched once and kept in bronze beside the
    prospectus, so the daily build reads them from disk; one that cannot be
    fetched is skipped this run and asked again the next."""
    import logging
    from datetime import timedelta

    log = logging.getLogger(__name__)
    out = []
    until = ipo_date + timedelta(days=CLOSING_8K_DAYS)
    for accession, filed, url in events:
        if not ipo_date <= filed <= until:
            continue
        try:
            html = _prospectus(root, cik, accession, None, index_url=url)
        except Exception:  # noqa: BLE001 - one 8-K must not hide the next
            log.warning("prospectus-financials: 8-K %s not fetched", accession, exc_info=True)
            continue
        if html and underwriters_option(html) is not None:
            out.append(html)
    return out


#: A bridged row as compared between runs.
_BRIDGE_COLUMNS = ("statement", "period_end", "period_type", "field", "cik", "fy", "fp", "value",
                   "filed", "first_filed", "map_version", "tag")
#: The key a bridged row is replaced under (financials_std's ORDER BY, less the symbol).
_BRIDGE_KEY = ("statement", "period_end", "period_type", "field", "filed")


def _bridge_state(ch, symbols: Sequence[str]) -> tuple[set[tuple], dict[str, set[tuple]]]:
    """({(symbol, statement, period_end, period_type, field)} the company's
    own filings carry, {symbol: its bridged rows as `_BRIDGE_COLUMNS`})."""
    filed: set[tuple] = set()
    bridged: dict[str, set[tuple]] = {}
    cols = ", ".join(_BRIDGE_COLUMNS)
    for symbol, *row in ch.query(
            f"SELECT symbol, {cols} FROM financials_std FINAL WHERE symbol IN %(s)s",
            parameters={"s": list(symbols)}).result_rows:
        r = dict(zip(_BRIDGE_COLUMNS, row, strict=True))
        if r["tag"].startswith(BRIDGE_TAG):
            bridged.setdefault(symbol, set()).add(tuple(row))
        else:
            filed.add((symbol, r["statement"], r["period_end"], r["period_type"], r["field"]))
    return filed, bridged


def _profile_year_ends(ch, symbols: Sequence[str]) -> dict[str, str]:
    """{symbol: fiscal_year_end "MMDD"} from company_profiles."""
    return {s: f for s, f in ch.query(
        "SELECT symbol, argMax(fiscal_year_end, ingested_at) FROM company_profiles "
        "WHERE symbol IN %(s)s GROUP BY symbol", parameters={"s": list(symbols)}).result_rows if f}


def _sql_literal(v) -> str:
    if isinstance(v, date):
        return f"toDate('{v.isoformat()}')"
    return "'" + str(v).replace("\\", "\\\\").replace("'", "\\'") + "'"


def stale_bridge_sql(symbol: str, keep: list[dict]) -> str:
    """The lightweight DELETE of `symbol`'s bridged rows other than `keep`'s
    keys: a figure the bridge no longer gives (its 10-K has filed it, or the
    prospectus reads differently now) must not linger. Only the bridge's own
    rows, by tag."""
    where = (f"symbol = {_sql_literal(symbol)} AND startsWith(tag, {_sql_literal(BRIDGE_TAG)})")
    if keep:
        keys = sorted({tuple(r[k] for k in _BRIDGE_KEY) for r in keep})
        tuples = ", ".join("(" + ", ".join(_sql_literal(v) for v in k) + ")" for k in keys)
        where += f" AND ({', '.join(_BRIDGE_KEY)}) NOT IN ({tuples})"
    return f"DELETE FROM financials_std WHERE {where}"


def bridge_listings(read: Sequence[tuple[str, date, int]], as_of: str) -> list[str]:
    """The symbols to bridge among the listings `build` read, as (symbol,
    ipo_date, rows it gave): those that gave rows, listed within
    FETCH_WINDOW_DAYS of `as_of`.

    The window is the daily run's, whatever `since` is: a backfill for the
    backtest reads every IPO since 2015, and bridged, each would gain the
    prospectus periods its XBRL lacks in the table everything reads, rows no
    daily run reads again to replace or remove. A listing that gave no rows
    tonight (a parse that broke) keeps what it had, as its
    prospectus_financials rows do."""
    since = date.fromisoformat(as_of) - timedelta(days=FETCH_WINDOW_DAYS)
    return [s for s, ipo_date, n in read if n > 0 and ipo_date >= since]


def bridge(ch, root: str, rows: list[dict], symbols: Sequence[str]) -> int:
    """Bridge `rows` (this run's prospectus rows) into financials_std for
    `symbols`, the listings this run read; returns the rows written.

    A company whose bridged rows are as they stand is not written again, so
    its metrics are not recomputed each night for nothing. One that changed
    is written whole: its silver part (`dt=prospectus-<symbol>`, one file,
    replaced) holds exactly what it should have, so a rebuild from silver
    brings back no row a later run removed. In ClickHouse the rewritten rows
    replace their earlier versions under the same key (ReplacingMergeTree on
    ingested_at), and rows under a key no longer given are deleted."""
    import logging
    from pathlib import Path

    import polars as pl

    from src.load import clickhouse

    log = logging.getLogger(__name__)
    if not symbols:
        return 0
    filed, bridged = _bridge_state(ch, symbols)
    out = bridge_rows([r for r in rows if r["symbol"] in set(symbols)], filed,
                      _profile_year_ends(ch, symbols))
    by_symbol: dict[str, list[dict]] = {}
    for r in out:
        by_symbol.setdefault(r["symbol"], []).append(r)
    written = 0
    for symbol in sorted(set(symbols)):
        new = by_symbol.get(symbol, [])
        if {tuple(r[k] for k in _BRIDGE_COLUMNS) for r in new} == bridged.get(symbol, set()):
            continue
        part = f"prospectus-{symbol}"
        path = Path(root) / "silver" / "financials_std" / f"dt={part}" / "data.parquet"
        if new:
            path.parent.mkdir(parents=True, exist_ok=True)
            pl.DataFrame(new, schema={
                "symbol": pl.Utf8, "cik": pl.Int64, "statement": pl.Utf8, "period_end": pl.Date,
                "period_type": pl.Utf8, "fy": pl.Int64, "fp": pl.Utf8, "field": pl.Utf8,
                "value": pl.Float64, "filed": pl.Date, "first_filed": pl.Date,
                "map_version": pl.Utf8, "tag": pl.Utf8}).write_parquet(path)
            written += clickhouse.load(ch, "financials_std", part, data_dir=root, files=[path])
        else:
            for p in (path, Path(clickhouse.loaded_marker(str(path)))):
                p.unlink(missing_ok=True)
        ch.command(stale_bridge_sql(symbol, new))
        log.info("prospectus-financials: %s bridged into financials_std: %d rows", symbol, len(new))
    return written


def build(ch, as_of: str, data_dir: str | None = None, since: str | None = None) -> int:  # pragma: no cover
    """Read the prospectus of every listing since `since` (default: the last
    FETCH_WINDOW_DAYS) and load `prospectus_financials`. A backfill passes an
    early `since` so the backtest sees past IPOs as they were."""
    import logging
    import os
    from datetime import timedelta
    from pathlib import Path

    import polars as pl

    from src.load import clickhouse
    from src.transform.normalize import _fetch, load_map

    log = logging.getLogger(__name__)
    started = ch.query("SELECT now()").result_rows[0][0]
    root = data_dir or os.environ.get("DATA_DIR", "./data")
    start = date.fromisoformat(since) if since else date.fromisoformat(as_of) - timedelta(days=FETCH_WINDOW_DAYS)
    listings = ch.query("SELECT symbol, cik, argMax(ipo_date, as_of), argMax(accession, as_of), "
                        "argMax(primary_doc, as_of) FROM listings GROUP BY symbol, cik "
                        "HAVING argMax(ipo_date, as_of) >= %(d)s", parameters={"d": start}).result_rows
    gmap = load_map()
    try:
        eightks = closing_8k_events(ch, [(int(cik), d) for _, cik, d, _, _ in listings])
    except Exception:  # noqa: BLE001 - the prospectuses' base case still stands
        eightks = {}
        log.warning("prospectus-financials: eightk_events not read", exc_info=True)
    rows: list[dict] = []
    read: list[tuple[str, date, int]] = []
    failed = 0
    for symbol, cik, ipo_date, accession, doc in listings:
        listing = {"ipo_date": ipo_date, "accession": accession}
        try:
            html = _prospectus(root, int(cik), accession, doc)
            cf = _fetch(str(cik))
        except Exception:  # noqa: BLE001 - one company must not stop the run
            failed += 1
            log.warning("prospectus-financials: %s (%s) not fetched", symbol, accession, exc_info=True)
            continue
        closing = _closing_8ks(root, int(cik), ipo_date, eightks.get(int(cik), []))
        got = rows_for(symbol, int(cik), listing, html, _filed_overlaps(ch, symbol),
                       ytd_flows(cf, gmap, ipo_date), closing_8ks=closing)
        rows += got
        read.append((symbol, ipo_date, len(got)))
    log.info("prospectus-financials: %d listings, %d rows, %d not fetched", len(listings), len(rows), failed)
    for r in rows:
        r["as_of"] = date.fromisoformat(as_of)
    out = Path(root) / "silver" / "prospectus_financials" / f"dt={as_of}" / "data.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(rows, schema={
        "symbol": pl.Utf8, "cik": pl.Int64, "accession": pl.Utf8, "ipo_date": pl.Date,
        "source": pl.Utf8, "period_end": pl.Date, "months": pl.Int64, "period_type": pl.Utf8,
        "field": pl.Utf8, "value": pl.Float64, "filed": pl.Date, "first_filed": pl.Date,
        "as_of": pl.Date}).write_parquet(out)
    n = clickhouse.load(ch, "prospectus_financials", as_of) if rows else 0
    # Only the listings rebuilt: a daily run must not delete the backfill.
    clickhouse.replace_older(ch, "prospectus_financials", started, n,
                             sorted({r["symbol"] for r in rows}))
    # Last, so the scheduler needs no job of its own: the recent listings read
    # this run (`bridge_listings`), not those whose prospectus could not be
    # fetched, which keep what they had.
    bridged = bridge(ch, root, rows, bridge_listings(read, as_of))
    log.info("prospectus-financials: %d rows bridged into financials_std", bridged)
    return n
