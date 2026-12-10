"""A foreign filer's full quarterly statements from its 6-K, read with the
labels its own 20-F taught.

`sixk_results` proves five income lines, and only for a year whose four
quarters sum to the 20-F. A 20-F that restates the year after the release
leaves nothing: Nebius's audited 2025 net income is $82.5M where its release
printed $101.7M, so the year never proved, and every later quarter, whose
year-ago anchor was that year's, never proved either. Its quarters showed
revenue and nothing else: no net income, no balance sheet, no cash flow, though
each 6-K carries all three.

Nothing here is taken on the strength of a label either. Three things are
proven before a figure is read:

1. **What a row is.** A row's label means a field only where the row, in a
   column matching at least two other fields of the same 20-F year, prints that
   field's audited figure — in two different years, or, for an income or
   cash-flow line, once with four significant digits (a restated year matches
   nothing, so one year may be all there is). Labels are the company's own
   ("Property and equipment, net", "Net income / (loss)"), learned from any of
   its documents, restated year-ago columns included; a label that ever
   matches two fields means neither. Per-share figures and weighted share
   counts, which no 6-K prints for a 20-F year, are proven instead by
   arithmetic: basic EPS times basic shares is the quarter's net income.
2. **Which column, at which scale.** An income statement's quarter column is
   the one where revenue equals the quarter `sixk_results` proved. A balance
   sheet's prior column must match the 20-F's year end on three fields, and
   its quarter column must name the quarter. A cash-flow statement's
   year-to-date column is the one its header names as year to date, at the
   scale the document's other statements proved.
3. **One answer.** The release and the interim statements of one quarter, and
   every row a field was learned under, must agree, or the field is left out.

Quarters are as first released, from the 6-K reporting them; a quarter its own
release cannot anchor, because the company has since restated it, comes from
the latest release's year-ago column and is dated by that release. A 20-F
year's fourth quarter is the year less its first nine months, with
`normalize`'s guards, as for a 10-K filer; a balance at the year end is the
20-F's. Every row is tagged `6-K:...`, so none passes for a filing's XBRL
quarter. A (quarter, field) already on file — XBRL, or `sixk_results` — is
left alone.
"""
from __future__ import annotations

import bisect
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta
from functools import lru_cache
from typing import NamedTuple

from src.ingest import sixk_results as sk
from src.ingest.earnings_release import SCALES, _label
from src.ingest.flash_results import names_period

#: A column must match this many fields of one 20-F year to teach labels.
MIN_FIELDS = 3
_DASHES = {"—", "–", "-"}
_ZW = "​"
#: Labels that mean nothing without the heading above them.
_GENERIC = {"basic", "diluted"}
_YTD = re.compile(r"\b(six|nine|twelve|6|9|12)\s+months\b|\byears?\s+ended\b|\bfull\s+year\b", re.I)


@lru_cache(maxsize=1)
def kinds() -> dict[str, tuple[str, str]]:
    """(statement, unit) per registry field, from the XBRL map: the fields a
    6-K may fill are the fields a filing fills."""
    from src.transform.normalize import load_map

    return {f["field"]: (f.get("statement", "income"), f.get("unit", "currency"))
            for f in load_map() if f.get("statement") in ("income", "balance", "cashflow")}


@lru_cache(maxsize=1)
def _non_negative() -> frozenset[str]:
    from src.transform.normalize import _NON_NEGATIVE

    return _NON_NEGATIVE


@dataclass
class Doc:
    accession: str
    filed: date
    tables: list


@dataclass(frozen=True)
class Learned:
    field: str
    #: -1 where the line is printed as an outflow (capex) the registry holds positive.
    sign: int
    #: The line's own scale where it is not the statement's: 1.0 for a
    #: per-share figure, the printed unit of a share count. None for money,
    #: which is at the scale its table proves.
    scale: float | None


class Fact(NamedTuple):
    value: float
    tag: str
    filed: date


@dataclass
class Reading:
    flows: dict[str, float] = field(default_factory=dict)
    ytd: dict[str, float] = field(default_factory=dict)
    balance: dict[str, float] = field(default_factory=dict)
    #: Per part, the fields this document printed two values for: it cannot
    #: say which is the quarter's, so no other document of the quarter can.
    disputed: dict[str, set[str]] = field(default_factory=dict)
    #: The scale the document's cash-flow statement was read at, where one was.
    scale: float | None = None


@dataclass(frozen=True)
class _Row:
    key: str
    vals: dict[int, float]
    #: The printed precision per column: 0.1 for "3,678.1". A printed figure is
    #: the filed one to half its last digit, and no closer.
    units: dict[int, float]


_DECIMALS = re.compile(r"\d[\d,]*(?:\.(\d+))?")


def _value(cell: str) -> tuple[float, float] | None:
    """(figure, the unit of its last digit), a dash being zero."""
    c = cell.replace(_ZW, "").strip()
    if c in _DASHES:
        return 0.0, 1.0
    v = sk.number(c)
    if v is None:
        return None
    m = _DECIMALS.search(c)
    return v, 10.0 ** -len(m.group(1) or "") if m else 1.0


#: Wording a company varies from one release to the next around the same line:
#: "Net cash provided by / (used in) investing activities" is "Net cash used in
#: investing activities" a quarter later, "Income tax expense / (benefit)" is
#: "Income tax expense", "Property and equipment, net" was "Property and
#: equipment". Parenthesised alternates, the direction words and a trailing
#: ", net" go.
_ALTERNATE = re.compile(r"\s*/?\s*\([^)]*\)")
_FILLER = re.compile(r"\b(provided|by|used|in)\b|/")
_NET = re.compile(r",\s*net$")


#: Typographic apostrophes: "Total shareholders’ equity" in one release is
#: "Total shareholders' equity" in the next (Nebius, 2025 and 2026).
_APOSTROPHES = str.maketrans({"’": "'", "‘": "'", "ʼ": "'"})


def _key(label: str) -> str:
    label = label.translate(_APOSTROPHES)
    return _NET.sub("", re.sub(r"\s+", " ", _FILLER.sub(" ", _ALTERNATE.sub(" ", label))).strip())


def rows_of(t: list[list[str]]) -> list[_Row]:
    """Rows with figures, keyed by label, or by the heading above and the label
    where a label repeats in the table or is a bare "Basic" or "Diluted"."""
    clean = [[c.replace(_ZW, " ").strip() for c in r] for r in t]
    labels = [_key(_label(r)) for r in clean]
    counts = Counter(labels)
    out, heading = [], ""
    for r, lb in zip(clean, labels):
        if any(c.endswith("%") for c in r[1:]):
            continue  # a ratio row ("as a percentage of revenues"), not a line
        parsed = {j: pv for j, c in enumerate(r) if j > 0 and (pv := _value(c)) is not None}
        if not parsed:
            heading = lb or heading
            continue
        if lb:
            out.append(_Row(lb if counts[lb] == 1 and lb not in _GENERIC else f"{heading}|{lb}",
                            {j: v for j, (v, _) in parsed.items()}, {j: u for j, (_, u) in parsed.items()}))
    return out


def _headers(t: list[list[str]]) -> list[str]:
    return sk._column_headers([[c.replace(_ZW, " ") for c in r] for r in t])


def _tol(unit: float, scale: float) -> float:
    """Half the printed figure's last digit, at `scale`, and a hair."""
    return 0.51 * unit * scale + 1e-9


def _digits(v: float, unit: float) -> float:
    """How many units of its last digit a printed figure is: 6,414 for "641.4"."""
    return abs(v) / unit


def _significant(v: float, unit: float) -> bool:
    """At least two significant digits: "4" (a note reference) or "0.1" is too
    short a figure to identify anything."""
    return _digits(v, unit) >= 10


def _scales(fld: str) -> tuple[float, ...]:
    return (1.0,) if kinds().get(fld, ("", ""))[1] == "per_share" else SCALES


# ------------------------------------------------------------------ learning


#: Figures that teach: at least three significant digits ("4.5" equals some
#: 20-F figure by chance over a company's few dozen documents) ...
_TEACHES = 100
#: ... and, for a label seen in one 20-F year only, four.
_TEACHES_ALONE = 1000


def learn(docs_tables: list[list], annual: dict[str, dict[date, float]]) -> dict[str, Learned]:
    """{label: Learned} from every column, in every document, that prints at
    least `MIN_FIELDS` fields of one 20-F year as filed."""
    known = {f: by for f, by in annual.items() if f in kinds()}
    years = sorted({y for by in known.values() for y in by})
    # Per year, the filed figures sorted for bisection.
    index = {y: sorted((v, f) for f, by in known.items() if (v := by.get(y))) for y in years}
    # Per label, what every column it matched in agrees it is: a label that
    # matched debt_noncurrent and debt_total in a year they were equal, and
    # debt_noncurrent alone in another, is debt_noncurrent.
    seen: dict[str, set[Learned]] = {}
    in_years: dict[str, set[date]] = {}
    longest: dict[str, float] = {}
    for tables in docs_tables:
        for t in tables:
            rows = rows_of(t)
            if len(rows) < MIN_FIELDS:
                continue
            for j in {j for r in rows for j in r.vals}:
                for y in years:
                    for key, hits, digits in _column_matches(rows, j, index[y]):
                        seen[key] = seen[key] & hits if key in seen else hits
                        in_years.setdefault(key, set()).add(y)
                        longest[key] = max(longest.get(key, 0.0), digits)
    out = {}
    for k, h in seen.items():
        h = _basic_or_diluted(k, h)
        if len(h) != 1:
            continue
        # A coincidence repeats with its figure (every 2026 release prints the
        # same year end), so it is years that corroborate, not documents. A
        # balance is printed for two year ends in every year-end release; a
        # flow whose later year was restated has one year, and must be long.
        # So must a balance line new that year: Nebius's convertible notes,
        # first issued in 2025, have one year end, and the year before has no
        # such figure. A line the year before also had is held to two years:
        # one year end alone taught Canadian Solar's "Green bonds and
        # convertible notes" as all its long-term debt.
        f = h[0].field
        if kinds()[f][0] == "balance":
            (y,) = in_years[k] if len(in_years[k]) == 1 else (None,)
            # The year end a year before; a first year on file has none to say
            # the line is new.
            before = [p for p in years if y is not None and 350 <= (y - p).days <= 380]
            new_line = bool(before) and not any(known.get(f, {}).get(p) for p in before)
            alone_ok = new_line and longest[k] >= _TEACHES_ALONE
        else:
            alone_ok = longest[k] >= _TEACHES_ALONE
        if len(in_years[k]) >= 2 or alone_ok:
            out[k] = h[0]
    return out


def _basic_or_diluted(key: str, hits: set[Learned]) -> list[Learned]:
    """A loss-maker's basic and diluted figures are one number (Nebius: -2.28
    and -2.28), so its per-share rows match both fields in every year. The
    figure proved the row a per-share (or share-count) line; the row's own
    word says which."""
    fields = {h.field for h in hits}
    for pair in ({"eps_basic", "eps_diluted"}, {"shares_basic", "shares_diluted"}):
        if fields == pair:
            word = key.rsplit("|", 1)[-1]
            pick = [h for h in hits if h.field.endswith("_diluted" if "diluted" in word else "_basic")]
            return pick if ("diluted" in word) != ("basic" in word) else []
    return list(hits)


def _column_matches(rows: list[_Row], j: int, filed: list[tuple[float, str]]):
    """(key, {Learned}, digits) per row of column `j` that prints a filed
    figure, when the column prints at least `MIN_FIELDS` distinct fields at
    one scale."""
    if not filed:
        return []
    values = [v for v, _ in filed]
    hits: list[tuple[_Row, str, int, float]] = []
    for r in rows:
        v = r.vals.get(j)
        if not v or _digits(v, r.units[j]) < _TEACHES:
            continue
        for s in SCALES:
            tol = _tol(r.units[j], s)
            for sign in (1, -1):
                x = sign * v * s
                i = bisect.bisect_left(values, x - tol)
                while i < len(values) and values[i] <= x + tol:
                    f = filed[i][1]
                    # Only a cash flow is printed with the registry's sign
                    # flipped (capex as an outflow); anything else matching
                    # only once negated is a coincidence.
                    if s in _scales(f) and (sign > 0 or kinds()[f][0] == "cashflow"):
                        hits.append((r, f, sign, s))
                    i += 1
    # The statement's scale: the one most of its currency lines match at.
    money = Counter(s for _, f, _, s in hits if kinds()[f][1] == "currency")
    if not money:
        return []
    scale = money.most_common(1)[0][0]
    hits = [h for h in hits if kinds()[h[1]][1] != "currency" or h[3] == scale]
    # Two lines printing one field's figure, and differing elsewhere, are two
    # lines that happen to agree here: neither is the field. Lines equal in
    # every column (total assets, total liabilities and equity) are one line.
    rows_for: dict[str, list[_Row]] = {}
    for r, f, _, _ in hits:
        rows_for.setdefault(f, []).append(r)
    hits = [h for h in hits if all(x.vals == rows_for[h[1]][0].vals for x in rows_for[h[1]])]
    if len({f for _, f, _, _ in hits}) < MIN_FIELDS:
        return []
    by_key: dict[str, set[Learned]] = {}
    digits: dict[str, float] = {}
    for r, f, sign, s in hits:
        # Money is read at the scale its table proves; a per-share figure or a
        # share count keeps the scale it is printed at, whatever the money's.
        by_key.setdefault(r.key, set()).add(Learned(f, sign, None if kinds()[f][1] == "currency" else s))
        digits[r.key] = _digits(r.vals[j], r.units[j])
    return [(k, h, digits[k]) for k, h in by_key.items()]


# ------------------------------------------------------------------- reading


def _at(lb: Learned, v: float, s: float) -> float:
    return round(lb.sign * v * (s if lb.scale is None else lb.scale), 4)


def read(tables: list, q: date, known_q: dict[str, float], prior: dict[str, float],
         labels: dict[str, Learned], first_quarter: bool = False,
         cash_scale: float | None = None) -> Reading:
    """The quarter `q` from one document's statements. `known_q` holds what is
    already proven for `q` (revenue), `prior` the 20-F's figures at the year
    end before it; `first_quarter` whether `q` opens its fiscal year, where a
    three-month cash-flow column is the year to date. `cash_scale` is the
    scale the document's own quarter proved, where `q` is a year-ago column:
    a table prints every column at one scale."""
    res = Reading()
    flows: dict[str, set[float]] = {}
    balance: dict[str, set[float]] = {}
    ytd: dict[str, set[float]] = {}
    doc_scales: set[float] = set()
    balance_scales: set[float] = set()
    cash_tables = []
    income_columns: list[tuple[list[_Row], int]] = []
    balance_columns: list[tuple[list[_Row], int, float, int]] = []
    for t in tables:
        every = rows_of(t)
        rows = [r for r in every if r.key in labels]
        if not rows:
            continue
        stmts = {kinds()[labels[r.key].field][0] for r in rows}
        if "income" in stmts and (hit := _income_column(rows, known_q, labels)):
            j, s = hit
            doc_scales.add(s)
            income_columns.append((every, j))
            for r in rows:
                lb = labels[r.key]
                if kinds()[lb.field][0] == "income" and j in r.vals:
                    flows.setdefault(lb.field, set()).add(_at(lb, r.vals[j], s))
        if "balance" in stmts and (hit := _balance_columns(t, rows, q, prior, labels)):
            c, s, p = hit
            doc_scales.add(s)
            balance_scales.add(s)
            balance_columns.append((every, c, s, p))
            for r in rows:
                lb = labels[r.key]
                if kinds()[lb.field][0] == "balance" and c in r.vals:
                    balance.setdefault(lb.field, set()).add(_at(lb, r.vals[c], s))
        if "cashflow" in stmts:
            cash_tables.append((t, rows))
    # The cash-flow statement is printed at the balance sheet's scale: both are
    # full statements, where a release's summary table may be in millions.
    # Bitdeer's 2024 third quarter was on file rounded to millions ($62.0M),
    # which only the summary matched, so its nine months' cash flows, printed
    # in thousands, read 1000 times over: a fourth-quarter financing cash flow
    # of -$320.6 billion. A year-ago column takes the scale its document's
    # own quarter read (`cash_scale`): a table prints every column at one.
    if cash_scale is not None:
        s = cash_scale
    elif len(balance_scales) == 1:
        s = next(iter(balance_scales))
    elif len(doc_scales) == 1:
        s = next(iter(doc_scales))
    else:
        s = None
    res.scale = s
    if s is not None:
        for t, rows in cash_tables:
            c = _ytd_column(t, rows, q, labels, first_quarter)
            # A cash-flow statement, not a statement of equity or a note that
            # also has a "Share-based compensation" row under the same header.
            if c is None or len({labels[r.key].field for r in rows
                                 if c in r.vals and kinds()[labels[r.key].field][0] == "cashflow"}) < MIN_FIELDS:
                continue
            for r in rows:
                lb = labels[r.key]
                if kinds()[lb.field][0] == "cashflow" and c in r.vals:
                    ytd.setdefault(lb.field, set()).add(_at(lb, r.vals[c], s))
    ni = flows.get("net_income", set())
    ni_q = next(iter(ni)) if len(ni) == 1 else known_q.get("net_income")
    if ni_q:
        for every, j in income_columns:
            for f, v in _per_share(every, j, ni_q).items():
                flows.setdefault(f, set()).add(v)
    if "stockholders_equity" not in balance:
        for v in _equity(balance_columns, balance, prior):
            balance.setdefault("stockholders_equity", set()).add(v)
    for part, got in (("flows", flows), ("balance", balance), ("ytd", ytd)):
        setattr(res, part, {f: next(iter(v)) for f, v in got.items() if len(v) == 1})
        res.disputed[part] = {f for f, v in got.items() if len(v) > 1}
    return res


def _income_column(rows, known_q, labels) -> tuple[int, float] | None:
    """(column, scale) where a proven figure of the quarter sits; one answer,
    or columns that print the same figures (a first quarter's three months and
    year to date)."""
    found = set()
    for r in rows:
        lb = labels[r.key]
        ref = known_q.get(lb.field)
        if ref is None or kinds()[lb.field] != ("income", "currency"):
            continue
        for j, v in r.vals.items():
            for s in SCALES:
                # The figure on file may be a release's, rounded coarser than
                # the statement prints it: ASML's June 2026 sales are on file
                # as the release's €9,326 million, and its statements print
                # €9,326.5 million. A whole number at the scale is allowed
                # its own half unit.
                whole = abs(ref / s - round(ref / s)) < 1e-4
                tol = max(_tol(r.units[j], s), _tol(1.0, s) if whole else 0.0)
                if _significant(v, r.units[j]) and abs(lb.sign * v * s - ref) <= tol:
                    found.add((j, s))
    if len({s for _, s in found}) != 1:
        return None
    cols = sorted(j for j, _ in found)
    if any(r.vals.get(cols[0]) != r.vals.get(c) for r in rows for c in cols[1:]):
        return None
    return cols[0], next(iter(found))[1]


_BASIC = re.compile(r"\bbasic\b")
_DILUTED = re.compile(r"\bdiluted\b")
#: A figure per American depositary share, or a count of them, is not per share.
_ADS = re.compile(r"\bads\b|\badss\b|\badr|depositary")


def _per_share(rows: list[_Row], j: int, ni: float) -> dict[str, float]:
    """EPS and weighted shares of the proven income column `j`, by arithmetic:
    no 6-K prints a column of a 20-F year's per-share figures to learn them
    from (Nebius's year-end release has none). A "basic" figure times a
    "basic" count is the quarter's net income, to the figure's last digit; the
    "diluted" lines are the same lines' counterparts, with more shares and no
    larger a figure (convertible interest added back makes diluted EPS times
    shares no proof). A row labelled "basic and diluted" is both. One pair
    only, or nothing."""
    rows = [r for r in rows if j in r.vals and not _ADS.search(r.key)]
    by_key = {r.key: r for r in rows}
    basic = [r for r in rows if _BASIC.search(r.key)]
    found = set()
    for e in basic:
        ev, eu = e.vals[j], e.units[j]
        if not ev or eu >= 1 or not _significant(ev, eu):
            continue  # a per-share figure is printed with decimals
        for sh in basic:
            if sh is e or sh.vals[j] <= 0:
                continue
            for sc in SCALES:
                n = sh.vals[j] * sc
                slack = _tol(eu, n) + _tol(sh.units[j] * sc, abs(ev)) + 0.001 * abs(ni)
                if n < 1000 or abs(ev * n - ni) > slack:
                    continue
                found.add((e.key, sh.key, ev, round(n, 4), sc))
    if len({(ev, n) for _, _, ev, n, _ in found}) != 1:
        return {}
    _, _, ev, n, _ = next(iter(found))
    out = {"eps_basic": round(ev, 4), "shares_basic": n}

    def counterpart(key: str) -> _Row | None:
        if _DILUTED.search(key):
            return by_key[key]
        return by_key.get(_BASIC.sub("diluted", key))

    diluted = set()
    for ek, sk_, _, _, sc in found:
        de, ds = counterpart(ek), counterpart(sk_)
        if de is None or ds is None:
            diluted.add(None)
            continue
        dv, dn = de.vals[j], round(ds.vals[j] * sc, 4)
        # More shares, never fewer; a figure no further from zero than basic's,
        # and on the same side of it.
        ok = (n - _tol(ds.units[j], sc) <= dn <= 2 * n and abs(dv) <= abs(ev) + by_key[ek].units[j]
              and dv * ev >= 0)
        diluted.add((round(dv, 4), dn) if ok else None)
    if len(diluted) == 1 and (d := diluted.pop()) is not None:
        out.update(eps_diluted=d[0], shares_diluted=d[1])
    return out


_MONTH_DAY_YEAR = re.compile(
    r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2}),?\s*(20\d\d)\b", re.I)
_MONTH_NO = {m: i + 1 for i, m in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"))}
#: How far a printed quarter end may sit from the month end it is filed as.
NEAR_DAYS = 7


def names_quarter(header: str, q: date) -> bool:
    """Whether a column header names the quarter ending `q`: by its own date,
    or by a date within a week of it. ASML closes its quarters on a Sunday
    ("Sep 27, 2026") and files them as September's; read for "Sep 30" alone,
    none of its 6-K balance sheets or cash flows ever matched a column."""
    if names_period(header, q):
        return True
    for m in _MONTH_DAY_YEAR.finditer(header):
        try:
            d = date(int(m.group(3)), _MONTH_NO[m.group(1).lower()], int(m.group(2)))
        except ValueError:
            continue
        if abs((d - q).days) <= NEAR_DAYS:
            return True
    return False


def _balance_columns(t, rows, q: date, prior, labels) -> tuple[int, float] | None:
    """(quarter column, scale) of a balance sheet whose prior column prints
    the 20-F's year end on at least `MIN_FIELDS` fields, and whose one other
    column's header names `q`: a 6-K's filing date says which quarter it
    reports, but a half-year report filed in October does not report
    September."""
    votes: dict[tuple[int, float], dict[str, _Row]] = {}
    for r in rows:
        lb = labels[r.key]
        ref = prior.get(lb.field)
        if not ref or kinds()[lb.field][0] != "balance":
            continue
        for j, v in r.vals.items():
            for s in SCALES:
                if _significant(v, r.units[j]) and abs(lb.sign * v * s - ref) <= _tol(r.units[j], s):
                    votes.setdefault((j, s), {})[lb.field] = r
    good = [(js, by) for js, by in votes.items() if len(by) >= MIN_FIELDS]
    if len(good) != 1:
        return None
    (p, s), by = good[0]
    common = set.intersection(*(set(r.vals) for r in by.values())) - {p}
    if len(common) != 1:
        return None
    c = common.pop()
    heads = _headers(t)
    return (c, s, p) if c < len(heads) and names_quarter(heads[c], q) else None


def _equity(columns, balance: dict[str, set[float]], prior: dict[str, float]) -> set[float]:
    """Shareholders' equity of a balance sheet whose equity line never taught
    a label (Nebius: "Total shareholders' equity" and "Total equity
    attributable to Nebius Group N.V." print one figure at December 2025 and
    differ by $1M at June 2026, so neither is learned). The line is the one
    printing the 20-F's equity at the prior year end and total assets less
    total liabilities at the quarter: equity with no minority to speak of."""
    ta, tl, ref = balance.get("total_assets", set()), balance.get("total_liabilities", set()), \
        prior.get("stockholders_equity")
    if len(ta) != 1 or len(tl) != 1 or not ref:
        return set()
    net = next(iter(ta)) - next(iter(tl))
    out = set()
    for rows, c, s, p in columns:
        for r in rows:
            if c not in r.vals or p not in r.vals or not _significant(r.vals[p], r.units[p]):
                continue
            if (abs(r.vals[p] * s - ref) <= _tol(r.units[p], s)
                    and abs(r.vals[c] * s - net) <= 3 * _tol(r.units[c], s)):
                out.add(round(r.vals[c] * s, 4))
    return out if len(out) == 1 else set()


def _ytd_column(t, rows, q: date, labels, first_quarter: bool) -> int | None:
    """The column whose header names `q` as year to date. A release can print
    the quarter alone ("Three months ended June 30"): read as the half year,
    it would make the quarter the quarter less the first. Only a first
    quarter's three months are its year to date."""
    heads = _headers(t)
    cols = {j for r in rows if kinds()[labels[r.key].field][0] == "cashflow" for j in r.vals}
    named = [j for j in cols if j < len(heads) and names_quarter(heads[j], q)]
    ytd = [j for j in named if _YTD.search(heads[j])]
    if ytd or not first_quarter:
        named = ytd
    return named[0] if len(named) == 1 else None


# ---------------------------------------------------------------- assembling


def _fiscal_year_quarters(q: date, fye: date) -> list[date]:
    _, fy = sk.fiscal_quarter(q, fye)
    return sk.quarter_ends(sk._month_end(fy, fye.month)) or []


def _guarded(f: str, v: float, others: list[float]) -> bool:
    """`normalize`'s guards on an arithmetic quarter: never negative where the
    field cannot be, and revenue within 0.2-2.5x the mean of the others."""
    if f in _non_negative() and v < 0:
        return False
    if f == "revenue":
        mean = sum(others) / len(others) if others else 0.0
        return mean > 0 and 0.2 <= v / mean <= 2.5
    return True


def assemble(flows: dict[date, dict[str, Fact]], ytd: dict[date, dict[str, Fact]],
             balance: dict[date, dict[str, Fact]], annual: dict[str, dict[date, float]],
             existing: dict[tuple[date, str], float], fye: date,
             annual_src: dict[tuple[date, str], tuple[str, date]] | None = None) -> dict[tuple[date, str], Fact]:
    """{(quarter, field): Fact} for every quarter the readings and the 20-F
    give, discrete, that is not already on file. A figure computed from others
    is filed when the last of them was."""
    annual_src = annual_src or {}
    out: dict[tuple[date, str], Fact] = {}

    def disc(q: date, f: str) -> float | None:
        if (q, f) in existing:
            return existing[(q, f)]
        return out[(q, f)].value if (q, f) in out else None

    def year_fact(y_end: date, f: str) -> Fact | None:
        v = annual.get(f, {}).get(y_end)
        if v is None:
            return None
        tag, filed = annual_src.get((y_end, f), ("20-F", y_end))
        return Fact(v, tag, filed)

    def latest(*facts: Fact | None) -> date:
        return max(x.filed for x in facts if x is not None)

    quarter_ends = set(flows) | set(ytd) | set(balance)
    quarter_ends |= {y for by in annual.values() for y in by if y.month == fye.month}
    years = {tuple(_fiscal_year_quarters(q, fye)) for q in quarter_ends}
    for qs in sorted(y for y in years if len(y) == 4):
        y_end = qs[-1]
        for f, (stmt, unit) in kinds().items():
            yearly = year_fact(y_end, f)
            for k, q in enumerate(qs, start=1):
                if (q, f) in existing:
                    continue
                fact = None
                if stmt == "balance":
                    if k == 4 and yearly is not None:
                        fact = Fact(yearly.value, f"6-K:{yearly.tag}", yearly.filed)
                    else:
                        fact = balance.get(q, {}).get(f)
                elif stmt == "income":
                    fact = flows.get(q, {}).get(f)
                    if k == 4 and unit == "currency" and yearly is not None:
                        nine = [disc(p, f) for p in qs[:3]]
                        if all(x is not None for x in nine):
                            v = yearly.value - sum(nine)
                            srcs = [flows.get(p, {}).get(f) for p in qs[:3]]
                            fact = (Fact(v, f"6-K:{yearly.tag}-Q1..Q3", latest(yearly, *srcs))
                                    if _guarded(f, v, nine) else None)
                else:
                    total = yearly if k == 4 and yearly is not None else ytd.get(q, {}).get(f)
                    before = ytd.get(qs[k - 2], {}).get(f) if k > 1 else Fact(0.0, "", date.min)
                    before_v = before.value if before is not None else None
                    if before is None:
                        parts = [disc(p, f) for p in qs[:k - 1]]
                        before_v = sum(parts) if all(x is not None for x in parts) else None
                    if total is not None and before_v is not None:
                        v = total.value - before_v
                        tag = f"6-K:{total.tag}-Q1..Q3" if total is yearly else total.tag
                        if f not in _non_negative() or v >= 0:
                            fact = Fact(v, tag, latest(total, before))
                if fact is not None:
                    out[(q, f)] = Fact(round(fact.value, 4), fact.tag, fact.filed)
    return out


def _read_for(d: Doc, q: date, annual, existing, labels, fye,
              cash_scale: float | None = None) -> Reading:
    fq, fy = sk.fiscal_quarter(q, fye)
    prior_ye = sk._month_end(fy - 1, fye.month)
    known_q = {f: v for (p, f), v in existing.items() if p == q}
    prior = {f: by[prior_ye] for f, by in annual.items() if prior_ye in by}
    return read(d.tables, q, known_q, prior, labels, first_quarter=fq == 1,
                cash_scale=cash_scale)


def prove(docs: list[Doc], annual: dict[str, dict[date, float]],
          existing: dict[tuple[date, str], float], fye: date,
          annual_src: dict[tuple[date, str], tuple[str, date]] | None = None) -> dict[tuple[date, str], Fact]:
    """Every (quarter, field) a company's 6-Ks and 20-F prove, in the release's
    currency, not already in `existing`."""
    labels = learn([d.tables for d in docs], annual)
    if not labels:
        return {}
    own: dict[date, list[tuple[Doc, Reading]]] = {}
    later: dict[date, list[tuple[Doc, Reading]]] = {}
    proven_qs = sorted({p for p, f in existing if f == "revenue"})
    for d in docs:
        q = sk.reported_period(d.filed, fye)
        mine = _read_for(d, q, annual, existing, labels, fye)
        own.setdefault(q, []).append((d, mine))
        # The year-ago column of a later release: where a quarter's own
        # release cannot be anchored because the company has since restated it.
        for p in proven_qs:
            if p < q and 360 <= (q - p).days <= 370:
                later.setdefault(p, []).append(
                    (d, _read_for(d, p, annual, existing, labels, fye, cash_scale=mine.scale)))
    merged: dict[str, dict[date, dict[str, Fact]]] = {"flows": {}, "ytd": {}, "balance": {}}
    for q in set(own) | set(later):
        for part, into in merged.items():
            got = _agreed(own.get(q, []), part, first=True)
            # Where its own documents said nothing, the latest restatement,
            # dated by the release that printed it.
            for f, fact in _agreed(_latest_day(later.get(q, []), part), part, first=False).items():
                if f not in _said(own.get(q, []), part):
                    got[f] = fact
            into[q] = got
    return assemble(merged["flows"], merged["ytd"], merged["balance"], annual, existing, fye, annual_src)


def _said(readings: list[tuple[Doc, Reading]], part: str) -> set[str]:
    return {f for _, r in readings for f in getattr(r, part)}


def _agreed(readings: list[tuple[Doc, Reading]], part: str, first: bool) -> dict[str, Fact]:
    """Per field, the one value its documents agree on, from the earliest of
    them (`first`) or the latest; nothing where they disagree."""
    values: dict[str, dict[float, list[Doc]]] = {}
    disputed: set[str] = set()
    for d, r in readings:
        disputed |= r.disputed.get(part, set())
        for f, v in getattr(r, part).items():
            values.setdefault(f, {}).setdefault(v, []).append(d)
    out = {}
    for f, by in values.items():
        if len(by) != 1 or f in disputed:
            continue
        v, ds = next(iter(by.items()))
        d = min(ds, key=lambda x: x.filed) if first else max(ds, key=lambda x: x.filed)
        out[f] = Fact(v, f"6-K:{d.accession}", d.filed)
    return out


def _latest_day(readings: list[tuple[Doc, Reading]], part: str) -> list[tuple[Doc, Reading]]:
    """Per field, only the readings filed on the latest day that has one: a
    release and its interim statements filed together must agree, an older
    restatement gives way to a newer one."""
    days: dict[str, date] = {}
    for d, r in readings:
        for f in getattr(r, part):
            days[f] = max(days.get(f, date.min), d.filed)
    return [(d, Reading(**{part: {f: v for f, v in getattr(r, part).items() if days[f] == d.filed}}))
            for d, r in readings]


# ---------------------------------------------------------------- network / db


def _rate(fx, ccy: str, q: date, fld: str, year: bool = False) -> float | None:  # pragma: no cover - db
    """USD per unit of `ccy` for `fld` at `q`: closing for a balance, the
    period's average for a flow (the year's for a 20-F figure, as `normalize`
    translated it); 1.0 for a share count."""
    stmt, unit = kinds()[fld]
    if unit == "shares":
        return 1.0
    start = None if stmt == "balance" else (q - timedelta(days=364 if year else 91)).isoformat()
    conv = fx.to_usd(1.0, ccy, q.isoformat(), start)
    return conv[1] if conv and conv[1] else None


def _filed(ch, symbol: str):
    """(annual {field: {end: usd}}, annual sources {(end, field): (tag, filed)},
    quarterly {(end, field): usd})."""
    annual: dict[str, dict[date, float]] = {}
    source: dict[tuple[date, str], tuple[str, date]] = {}
    quarterly: dict[tuple[date, str], float] = {}
    rows = ch.query(
        "SELECT period_type, field, period_end, argMax(value, filed), argMax(tag, filed), max(filed) "
        "FROM financials_std FINAL WHERE symbol = {s:String} AND period_type IN ('annual', 'quarterly') "
        "AND field IN {f:Array(String)} GROUP BY period_type, field, period_end",
        parameters={"s": symbol, "f": list(kinds())}).result_rows
    for ptype, fld, pe, v, tag, filed in rows:
        if ptype == "annual":
            if filed < pe:
                continue  # a year cannot be reported before it ends: a mis-dated fact
            annual.setdefault(fld, {})[pe] = v
            source[(pe, fld)] = (tag, filed)
        else:
            quarterly[(pe, fld)] = v
    return annual, source, quarterly


def company(ch, fx, symbol: str, cik: int, data_dir: str | None = None,
            today: date | None = None):  # pragma: no cover - network
    """({(quarter, field): Fact in USD}, fye) for everything the company's
    6-Ks prove beyond what is on file."""
    today = today or date.today()
    from src.ingest import sixk_images

    raw = sk.results_documents(cik, today - timedelta(days=sk.LOOKBACK_DAYS), data_dir, sixk_images.client())
    annual_usd, annual_src, quarterly_usd = _filed(ch, symbol)
    fyes = sorted({pe for by in annual_usd.values() for pe in by})
    if not raw or not fyes or sk.quarter_ends(fyes[-1]) is None:
        return {}, None
    fye = fyes[-1]
    docs = [Doc(d["accession"], d["filed"], sk.tables_of(d["html"])) for d in raw]
    ccys = [c for c in (sk.currency_of(re.sub(r"<[^>]+>", " ", d["html"])) for d in raw) if c]
    for ccy in sk.currencies(ccys):
        def local(v: float, q: date, f: str, year: bool, ccy: str = ccy) -> float | None:
            r = _rate(fx, ccy, q, f, year)
            return v / r if r else None

        annual = {f: {pe: x for pe, v in by.items() if (x := local(v, pe, f, True)) is not None}
                  for f, by in annual_usd.items() if f in kinds()}
        existing = {k: x for k, v in quarterly_usd.items() if (x := local(v, k[0], k[1], False)) is not None}
        proven = prove(docs, annual, existing, fye, annual_src)
        if not proven:
            continue
        out = {}
        for (q, f), fact in proven.items():
            r = _rate(fx, ccy, q, f)
            if r is not None:
                out[(q, f)] = fact._replace(value=fact.value * r)
        return out, fye
    return {}, None


def rows(proven: dict[tuple[date, str], Fact], symbol: str, cik: int, fye: date) -> list[dict]:
    """financials_std rows: quarterly, in USD, tagged with where each came from."""
    out = []
    for (q, f), fact in sorted(proven.items()):
        fq, fy = sk.fiscal_quarter(q, fye)
        out.append({"cik": cik, "symbol": symbol, "field": f, "statement": kinds()[f][0],
                    "period_end": q.isoformat(), "period_type": "quarterly", "fy": fy, "fp": f"Q{fq}",
                    "filed": fact.filed.isoformat(), "first_filed": fact.filed.isoformat(),
                    "value": float(fact.value), "tag": fact.tag, "tag_rank": 0})
    return out


def ingest(ch, fx, symbol: str, cik: int, data_dir: str, as_of: str) -> int:  # pragma: no cover - network
    """Read a company's 6-K statements, write what is new, load it."""
    from pathlib import Path

    import polars as pl

    from src.load import clickhouse

    proven, fye = company(ch, fx, symbol, cik, data_dir=data_dir)
    if not proven:
        return 0
    out = rows(proven, symbol, cik, fye)
    part = f"{as_of}-sixk-stmts-{cik}"
    d = Path(data_dir) / "silver" / "financials_std" / f"dt={part}"
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"part-{time.time_ns()}.parquet"
    pl.DataFrame(out).write_parquet(path)
    clickhouse.load(ch, "financials_std", part, files=[path])
    return len(out)


if __name__ == "__main__":  # pragma: no cover - operator entry point
    import os
    import sys
    from datetime import UTC, datetime

    from src.cli import _ch_client
    from src.transform.fx import load_from_clickhouse

    ch = _ch_client()
    fx = load_from_clickhouse(ch)
    today = datetime.now(UTC).date().isoformat()
    data_dir = os.environ.get("DATA_DIR", "./data")
    ciks = sk._ciks()
    targets = sys.argv[1:] or [s for (s,) in ch.query(sk.TARGETS_SQL).result_rows]
    total = 0
    for sym in targets:
        if sym not in ciks:
            continue
        try:
            n = ingest(ch, fx, sym, ciks[sym], data_dir, today)
        except Exception as exc:  # noqa: BLE001 - one company is not the run
            print(f"[sixk-stmts] {sym}: {str(exc)[:160]}", flush=True)
            continue
        if n:
            print(f"[sixk-stmts] {sym}: {n} rows", flush=True)
        total += n
    print(f"rows: {total}")
