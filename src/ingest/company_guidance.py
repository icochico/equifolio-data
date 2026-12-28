"""Revenue, EBITDA, free-cash-flow and gross-margin guidance, read from earnings releases.

A company's outlook is filed: it is in the press release furnished under Item
2.02 (or 7.01) of an 8-K, so it is public-domain and resellable, unlike analyst
consensus. It is also the one forward-looking figure a filing carries, and the
input a valuation most wants: Fluence cut its fiscal 2026 revenue outlook from
$3.2-3.6 billion to $2.9-3.1 billion on 5 August 2026, and nothing in the
10-Q history says so.

Releases state it three ways, and each is read:

* prose — "Revenue of approximately $2.9 billion to $3.1 billion";
* point and tolerance — "Revenue is expected to be $108.0 billion, plus or
  minus 2%" (NVIDIA), "$50.0 billion ± $1.0 billion" (Micron);
* a table row under period headers — "Q3 FY27 Guidance | Full Year FY27
  Guidance / Total revenue $1,523.2 - $1,529.2 million $5,991.1 - $6,011.1
  million" (CrowdStrike);

and a growth rate stands in for an amount where that is all a company gives
("net sales are expected to grow 3.0% to 3.75%", Walmart).

Parsing prose is where accuracy goes quietly wrong, so nothing is accepted on
the parse alone:

* the period must resolve to a fiscal quarter or year that ends AFTER the
  filing — a reported figure ("Revenue of $649.8 million, compared to...")
  names a period already over, and so is never mistaken for an outlook;
* an amount must be the right size for its period against the company's last
  filed quarter (`plausible`): a quarter guided at ten times the last one is a
  misread scope or scale;
* an amount without a stated unit ("million", "billion", or a "$ millions"
  table header) is skipped rather than scaled by guesswork;
* every figure keeps the words it was read from, and those words contain the
  printed numbers verbatim.

A range stays a range, as filed. A revision is kept two ways: the prior range
when the release states it ("compared to the prior guidance range of..."), and,
on read, by comparing filings that guided the same period.

CLI:  python -m src.ingest.company_guidance FLNC NVDA CRWD
"""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, timedelta

SILVER_COLUMNS = ("symbol", "cik", "accession", "filed", "metric", "basis", "scope",
                  "fiscal_year", "fiscal_quarter", "period_end", "unit", "low", "high",
                  "prior_low", "prior_high", "evidence", "url", "ingested_at")

# ── Values ───────────────────────────────────────────────────────────────────

_SCALE = {"billion": 1e9, "bn": 1e9, "b": 1e9, "million": 1e6, "mm": 1e6, "m": 1e6,
          "thousand": 1e3}
_UNIT = r"(?:\s*(billion|million|thousand|bn|mm)\b|\s?([bm])\b)?"
#: An amount: "$2.9 billion", "$1,523.2", "($30.0) million" (a parenthesised
#: figure is negative, as in a financial table).
#: The currency an amount is printed in. A foreign filer's 6-K guides in its
#: own: "total net sales between €14.2 billion and €15.2 billion" (ASML). The
#: dollar sign alone is US dollars unless the caller says otherwise (`extract`).
_CCY = r"(?:US\$|C\$|A\$|HK\$|NT\$|S\$|R\$|\$|€|£|¥|₹|₩|₪)"
_SYMBOLS = {"US$": "USD", "C$": "CAD", "A$": "AUD", "HK$": "HKD", "NT$": "TWD", "S$": "SGD",
            "R$": "BRL", "€": "EUR", "£": "GBP", "₹": "INR", "₩": "KRW", "₪": "ILS"}
_NUM = r"(\(?)" + _CCY + r"\s*(\(?\d[\d,]*(?:\.\d+)?\)?)" + _UNIT
_NUM_BARE = r"(\(?)" + _CCY + r"?\s*(\(?\d[\d,]*(?:\.\d+)?\)?)" + _UNIT
_SEP = r"\s*(?:to|and|through|[-–—])\s*"
_RANGE = re.compile(r"(?:between\s+)?" + _NUM + _SEP + _NUM_BARE, re.I)
_PLUS_MINUS = re.compile(
    _NUM + r",?\s*(?:plus\s+or\s+minus|±|\+/-|\+/−)\s*(?:" + _NUM + r"|(\d+(?:\.\d+)?)\s*%)", re.I)
_SINGLE = re.compile(_NUM, re.I)
_PCT = r"(-?\d+(?:\.\d+)?)\s*(?:%|percent\b)"
_PCT_RANGE = re.compile(_PCT.replace("(?:%|percent\\b)", "(?:%|percent)?") + _SEP + _PCT, re.I)
_PCT_SINGLE = re.compile(r"(?:around|approximately|about)?\s*" + _PCT, re.I)

#: A table header naming the unit for amounts that carry none of their own.
_HEADER_UNIT = re.compile(
    r"\((?:\$|us\$|usd)?\s*(?:in\s+)?(millions|billions|thousands)\)|\$\s*(millions|billions)"
    r"|in\s+(millions|billions)"
    # "(Millions of Dollars)" (Talen), "(Millions of Dollars Unless Otherwise Stated)"
    r"|\((millions|billions|thousands)\s+of\s+(?:U\.?S\.?\s+)?dollars\b", re.I)

# ── Metrics ──────────────────────────────────────────────────────────────────

#: Words before "revenue" that make it a part of revenue, not the total.
_PART = re.compile(
    r"(recurring|subscription|segment|product|services?|professional|license|licensing|cloud|"
    r"data\s+center|gaming|interest|other|deferred|unearned|platform|advertising|"
    r"contract|backlog|organic|comparable|comp|store|digital|fuel|same-store)\s*$", re.I)


@dataclass(frozen=True)
class Metric:
    key: str
    label: re.Pattern
    #: Whether a growth-rate statement of this metric is kept (as `<key>_growth`).
    growth: bool = False
    #: A metric that is itself a percentage (a margin): its figure is a
    #: percent, never an amount, and keeps its own key.
    pct: bool = False


METRICS = (
    Metric("revenue", re.compile(
        r"(?<![a-z-])(?:total\s+|net\s+|consolidated\s+)?(?:revenues?|net\s+sales|sales)\b", re.I),
        growth=True),
    Metric("adjusted_ebitda", re.compile(r"\badjusted\s+ebitda\b", re.I)),
    Metric("free_cash_flow", re.compile(r"\b(?:adjusted\s+)?free\s+cash\s+flows?\b", re.I)),
    # "a gross margin around 57%" (ASML), "GAAP gross margin of 47.5% to 48.5%".
    Metric("gross_margin", re.compile(
        r"\b(?:(?:non-?gaap|gaap|adjusted)\s+)?gross\s+margins?\b(?!\s+(?:dollars|expansion|contraction))",
        re.I), pct=True),
)

#: Words that may sit directly before "revenue" / "sales" without making it a
#: part of the total. Anything else — "shipbuilding revenue", "Marketplace
#: Revenue", "comparable restaurant sales", "system-wide sales" — names a
#: segment or a same-store measure, not what the income statement reports.
_LEAD_OK = frozenset("""
total net consolidated gaap non-gaap reported quarterly annual full-year year quarter fiscal
expect expects expected anticipate anticipates sees see projects project guides estimate
estimates forecasting forecast forecasts generate deliver achieve targets range now will
basis of to that for and with our its the in on at company company's guidance outlook
actual current updated prior previous revised million billion approximately about
""".split())


def _qualified(text: str, start: int) -> bool:
    """Whether the word straight before a label (spaces only between) makes it
    a part of revenue rather than the whole."""
    m = re.search(r"([A-Za-z][A-Za-z'’\-]*)\s+$", text[max(0, start - 40):start])
    if not m:
        return False  # a bullet, a colon, a number, a footnote mark
    return m.group(1).lower() not in _LEAD_OK


#: Between a label and its figure: no other metric, and no sentence end.
_OTHER_METRIC = re.compile(
    r"margin|income|expenses?|\beps\b|per\s+share|ebitda|cash\s+flow|tax|shares|capital|"
    r"backlog|bookings|arr\b|capex|[.;•▪]\s", re.I)
_GAP = 70

# ── Periods ──────────────────────────────────────────────────────────────────

_ORD = {"first": 1, "second": 2, "third": 3, "fourth": 4, "1st": 1, "2nd": 2, "3rd": 3, "4th": 4}
_YEAR = r"'?(20\d\d|\d\d)\b"
_MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
#: "for the fiscal year ending June 25, 2027", "the year that ends January 31, 2027".
_STATED_END = re.compile(
    r"\b(?:fiscal\s+)?year\s+(?:ending|that\s+ends|ends)\s+(?:on\s+)?("
    + "|".join(_MONTHS) + r")\s+(\d{1,2}),?\s+(20\d\d)\b", re.I)
#: "the second half of fiscal year 2026", "second-half fiscal 2026", "back half
#: of fiscal 2026", "H2 2026", "2H26". A half is not a year: storing it as one
#: made Aehr's $25-30M second half read as its fiscal 2026 outlook. The whole
#: phrase is one span, so its "fiscal year 2026" is not read again as a year.
#: No \b after the shorthand: "2H26" runs letter into digit. "H1"/"H2" must not
#: be followed by a digit either, or H100, H200 and H20 (products) read as halves.
_HALF_WORD = r"(?:first|second|back|front)[\s-]+half"
_HALF = re.compile(
    r"\b(?:" + _HALF_WORD + r"\b|[12]h(?![a-z])|h[12](?![a-z\d]))(?:\s+of)?"
    r"(?:\s+(?:the\s+)?(?:fiscal|fy))?(?:\s+year)?\s*(?:" + _YEAR + r")?", re.I)
_HALF_OF = re.compile(_HALF_WORD + r"\s+of\s+(?:the\s+)?$", re.I)
_QUARTER_OF = re.compile(r"quarter\s+of\s+(?:the\s+)?$", re.I)
_PERIODS = (
    ("d", _STATED_END),
    ("h", _HALF),
    # "third quarter of fiscal 2027", "fourth quarter 2026", "second fiscal quarter of 2026"
    ("q", re.compile(r"\b(first|second|third|fourth|1st|2nd|3rd|4th)[\s-]+(?:fiscal\s+)?quarter"
                     r"(?:\s+of)?(?:\s+(?:fiscal|fy))?(?:\s+year)?\s*(?:" + _YEAR + r")?", re.I)),
    ("q", re.compile(r"\bq([1-4])[\s-]*(?:fy|f|fiscal)?\s*(?:" + _YEAR + r")?", re.I)),
    ("q", re.compile(r"\bfq([1-4])[-\s]?" + _YEAR, re.I)),
    ("q", re.compile(r"\b([1-4])q\s?" + _YEAR, re.I)),
    # "fiscal year 2026", "full year 2026", "FY27", "fiscal 2027", "full-year"
    ("y", re.compile(r"\b(?:full[\s-]+(?:fiscal\s+)?year(?:\s+(?:fy|fiscal))?"
                     r"|fiscal\s+year|fiscal|fy-?)\s*"
                     + _YEAR, re.I)),
    ("y", re.compile(r"\b(20\d\d)\s+(?:full[\s-]+year|fiscal\s+year|annual)\b", re.I)),
    ("y", re.compile(r"\b(?:full[\s-]+year|for\s+the\s+(?:fiscal\s+)?year)\b()", re.I)),
    # "2025 Financial Outlook", "its 2026 financial guidance"
    ("y", re.compile(r"\b(20\d\d)\s+(?:financial\s+)?(?:outlook|guidance)\b", re.I)),
    # Talen's tables: "(Millions of Dollars) 2026E 2027E" over the columns, and
    # "2025E Adjusted EBITDA" on the row. Not every "2025E": a segment's table
    # (Albemarle) and a growth target (2025-2028E) carry one too.
    ("y", re.compile(r"(?<=millions of dollars\) )(20\d\d)E\b", re.I)),
    ("y", re.compile(r"(?<=millions of dollars\) 20\d\dE )(20\d\d)E\b", re.I)),
    ("y", re.compile(r"\b(20\d\d)E\s+$")),
    # "with 2026 revenue expected to be in the range of" (Quantinuum): the year
    # straight before the label, where the text looked back over ends.
    ("y", re.compile(r"\b(20\d\d)\s+$", re.I)),
    # "expectations for 2026" — a bare year, taken only after everything above.
    ("y", re.compile(r"\b(?:for|in)\s+(20\d\d)\b", re.I)),
)
_LOOKBACK = 900
#: A table's period headers sit this close above its first row.
_HEADER_SPAN = 300
#: Forward-looking context: the clause or the section above it says so.
#: Not "target": "Intermediate Financial Targets to Sales of $7 Billion" is a
#: multi-year ambition, not an outlook for a period.
_FORWARD = re.compile(r"expect|guidance|outlook|anticipat|forecast|project|\bsees\b|"
                      r"\bestimat", re.I)
_PRIOR = re.compile(r"(?:prior|previous|previously\s+(?:issued|provided)|earlier|original)\s+"
                    r"(?:guidance|outlook|range|expectation)|\(\s*previously\b\s*:?", re.I)
#: A loss stated in words rather than in parentheses: "Adjusted EBITDA loss of
#: approximately $200.0 million" (Fluence, 16 September 2026). The figure is
#: printed positive and means negative.
_LOSS = re.compile(r"\s*(?:\(\d\)|\d(?=\s))?\s*(?:an?\s+)?loss\s+of\b", re.I)
#: Between "prior guidance" and the figure it restates: "prior guidance
#: midpoint of a loss of approximately $10.0 million".
_PRIOR_LEAD = re.compile(
    r"\s*(?:mid-?point\s+(?:of\s+)?)?(?:(?:for\s+)?(?:an?\s+)?(loss)\s+(?:of\b)?)?", re.I)


@dataclass(frozen=True)
class Period:
    scope: str           # 'quarter' | 'year' | 'half'
    fiscal_year: int
    quarter: int         # 0 for a year or a half
    at: int              # where it was named in the text
    #: The end date the release states ("for the fiscal year ending June 25,
    #: 2027"); it beats any inference from the fiscal year end.
    stated: date | None = None


def _year(tok: str | None) -> int | None:
    if not tok:
        return None
    y = int(tok)
    return 2000 + y if y < 100 else y


def periods_in(text: str, offset: int = 0) -> list[Period]:
    """Every fiscal period the text names, in reading order. A period with no
    year keeps fiscal_year 0 and is dated later, from the filing.

    The patterns overlap — "third quarter of fiscal 2027" also contains "fiscal
    2027" — and the more specific one, tried first, keeps the span.
    """
    spans: list[tuple[int, int]] = []
    found: list[Period] = []
    for kind, pat in _PERIODS:
        for m in pat.finditer(text):
            if any(a < m.end() and m.start() < b for a, b in spans):
                continue
            if kind == "d":
                try:
                    stated = date(int(m.group(3)), _MONTHS[m.group(1).lower()], int(m.group(2)))
                except ValueError:
                    continue  # "February 30": not a date, and so not a period
                spans.append((m.start(), m.end()))
                before = text[max(0, m.start() - 40):m.start()]
                hm = _HALF_OF.search(before)
                if hm:  # "the second half of the fiscal year ending ...": a half
                    found.append(Period("half", 0, 0, offset + m.start() - len(hm.group(0))))
                elif not _QUARTER_OF.search(before):
                    # "the fourth quarter of the fiscal year ending ..." names
                    # the quarter, not the year; the span stays claimed so the
                    # generic "fiscal year" pattern does not add one either.
                    found.append(Period("year", 0, 0, offset + m.start(), stated=stated))
                continue
            spans.append((m.start(), m.end()))
            if kind == "h":
                found.append(Period("half", _year(m.group(1)) or 0, 0, offset + m.start()))
            elif kind == "q":
                g1 = m.group(1).lower()
                q = _ORD.get(g1) or int(g1)
                fy = _year(m.group(2) if m.lastindex and m.lastindex >= 2 else None) or 0
                found.append(Period("quarter", fy, q, offset + m.start()))
            else:
                fy = _year(m.group(1)) or 0
                found.append(Period("year", fy, 0, offset + m.start()))
    return sorted(found, key=lambda p: p.at)


def _month_end(y: int, m: int) -> date:
    return date(y, m, calendar.monthrange(y, m)[1])


@dataclass(frozen=True)
class FiscalCalendar:
    """A 52/53-week year: it ends on a weekday, not a month end. Fabrinet's
    ends on the last Friday of June (26 June 2026), Target's on the Saturday
    nearest 31 January. Dated to the month end instead, Fabrinet's December
    quarter read 31 December and missed its own books' 25 December.

    A quarter ends a whole number of weeks after the year before's end, as the
    company's own filed quarters space them: 13/26/39 for most, 12/24/36 for
    Costco (a sixteen-week fourth quarter), 16/28/40 for AutoZone and Kroger.
    A 53-week year can place its extra week differently (Dolby's first
    quarter runs fourteen weeks), so it keeps its own spacing when one is filed.
    """
    month: int     # the month the year closes
    weekday: int   # date.weekday() of every year end
    nearest: bool  # the weekday nearest the month's last day; else its last
    weeks: tuple[int, int, int] = (13, 26, 39)
    weeks53: tuple[int, int, int] | None = None
    #: The first filed year end the calendar was read from. A year closing
    #: before it may have been kept another way (a company that moved to a
    #: weekday calendar), so it keeps its month end.
    since: date = date.min

    def covers(self, y: int) -> bool:
        return self.year_end(y) >= self.since

    def year_end(self, y: int) -> date:
        last = _month_end(y, self.month)
        back = last - timedelta(days=(last.weekday() - self.weekday) % 7)
        return back + timedelta(days=7) if self.nearest and (last - back).days > 3 else back

    def quarter_end(self, y: int, quarter: int) -> date:
        """Quarter `quarter` of the year that closes in `self.month` of `y`."""
        end = self.year_end(y)
        if quarter >= 4:
            return end
        start = self.year_end(y - 1)
        weeks = self.weeks53 if self.weeks53 and (end - start).days == 371 else self.weeks
        return start + timedelta(weeks=weeks[quarter - 1])


def _closing_month(d: date, nearest: bool) -> tuple[int, int] | None:
    """The (year, month) a year end closes under each rule, None if it fits not."""
    if nearest:
        if d.day <= 3:
            return (d.year, d.month - 1) if d.month > 1 else (d.year - 1, 12)
        return (d.year, d.month) if (_month_end(d.year, d.month) - d).days <= 3 else None
    return (d.year, d.month) if (_month_end(d.year, d.month) - d).days < 7 else None


def _spacing(start: date, end: date, quarter_ends) -> tuple[int, int, int] | None:
    """Weeks from `start` to each of the three quarter ends filed before `end`."""
    inside = sorted(q for q in quarter_ends if start < q < end)
    if len(inside) != 3 or any((q - start).days % 7 for q in inside):
        return None
    return tuple((q - start).days // 7 for q in inside)


def calendar_of(year_ends: list[date], quarter_ends=()) -> FiscalCalendar | None:
    """The 52/53-week calendar a company's filed year ends follow, or None for
    a company whose years end on a month end (most of them).

    Read from the latest end back while each is a week-multiple year (364 or
    371 days) on the same weekday: a changed fiscal year ends the run. A run
    that never leaves a month end is a calendar-month filer whose ends happen
    to share a weekday. Both rules fit when every end lies within three days
    of the month's last; "nearest" is then the likelier, and it is SanDisk's:
    30 June 2023, 28 June 2024, 27 June 2025 fit "last Friday of June" too,
    which put fiscal 2026's end on 26 June instead of 3 July. Backtested on
    every filer's history, the year after the last filed one comes out right
    for 287 of 299 weekday-calendar companies.
    """
    ends = sorted(set(year_ends), reverse=True)
    if not ends:
        return None
    run = [ends[0]]
    for d in ends[1:]:
        if (run[-1] - d).days not in (364, 371):
            break
        run.append(d)
    if all(d == _month_end(d.year, d.month) for d in run):
        return None
    for nearest in (True, False):
        closes = [_closing_month(d, nearest) for d in run]
        if all(closes) and len({m for _, m in closes}) == 1:
            break
    else:
        return None
    spaced = {52: None, 53: None}
    for end, start in zip(run, run[1:], strict=False):  # newest year first
        weeks = _spacing(start, end, quarter_ends)
        key = 53 if (end - start).days == 371 else 52
        if weeks and spaced[key] is None:
            spaced[key] = weeks
    return FiscalCalendar(closes[0][1], run[0].weekday(), nearest,
                          spaced[52] or (13, 26, 39), spaced[53], run[-1])


def period_end(p: Period, fye: str, filed: date, fy_offset: int = 0,
               cal: FiscalCalendar | None = None) -> tuple[date, int] | None:
    """The end of a fiscal period, or None when it is not a period still to come.

    `fye` is EDGAR's fiscalYearEnd ("0131"). A year ending in its first week
    ("0103", "0201") belongs to the month before: Target's year that ends on
    1 February closes January's books. `fy_offset` is how the company names its
    years — label minus the calendar year the year ends in, read from its own
    XBRL: 0 for NVIDIA (fiscal 2027 ends January 2027), -1 for Target (fiscal
    2025 ended January 2026). Named that way, "Q3 FY26" is one date, not two.

    Guidance is for a period that has not ended — the quarter in progress, the
    year in progress, or at most the next year — so an end before the filing or
    more than fifteen months after it is not guidance, whatever the words say.

    A period is dated to its month end unless `cal` gives the company's
    52/53-week calendar (`calendar_of`); then it ends where the company's own
    books close, which is the date its financials are filed under.
    """
    if p.stated is not None:
        # The company named the date. Without a weekday calendar it is dated
        # to its month end like every other period (a year ending in its first
        # week closes the month before), and labelled by the calendar year it
        # ends in, adjusted the same way, plus the company's naming offset.
        y, m = p.stated.year, p.stated.month
        if p.stated.day <= 7:
            y, m = (y, m - 1) if m > 1 else (y - 1, 12)
        end = p.stated if cal is not None and p.stated >= cal.since else _month_end(y, m)
        if not (filed - timedelta(days=5) <= end <= filed + timedelta(days=460)):
            return None
        return end, (p.stated - timedelta(days=7)).year + fy_offset
    try:
        fm, fd = int(fye[:2]), int(fye[2:4])
    except (TypeError, ValueError):
        fm, fd = 12, 31
    fm = fm if 1 <= fm <= 12 else 12

    def end_of(label: int) -> date:
        # The year's closing month, counted in the calendar year the offset was
        # measured in (the end date less a week), so a "0103" year closing
        # December books keeps its label's year rather than falling back one.
        y, m = label - fy_offset, fm
        if fd <= 7:
            m = m - 1 or 12
        if cal is not None and cal.month == m and cal.covers(y):
            return cal.quarter_end(y, p.quarter) if p.scope == "quarter" else cal.year_end(y)
        if p.scope == "quarter":
            m -= 3 * (4 - p.quarter)
        while m <= 0:
            m, y = m + 12, y - 1
        return _month_end(y, m)

    lo, hi = filed - timedelta(days=5), filed + timedelta(days=460)
    if not p.fiscal_year:
        # "The first quarter", with no year, is the one under way or the next:
        # a release does not guide a quarter a year out without naming it.
        hi = filed + timedelta(days=130 if p.scope == "quarter" else 400)
    labels = [p.fiscal_year] if p.fiscal_year else \
        [filed.year - 1, filed.year, filed.year + 1, filed.year + 2]
    for label in labels:
        end = end_of(label)
        if lo <= end <= hi:
            return end, label
    return None


# ── Parsing ──────────────────────────────────────────────────────────────────

def _amount(neg_paren: str, raw: str, unit_word: str | None, unit_letter: str | None,
            fallback_scale: float | None) -> float | None:
    digits = raw.strip("()").replace(",", "")
    try:
        v = float(digits)
    except ValueError:
        return None
    unit = (unit_word or unit_letter or "").lower()
    scale = _SCALE.get(unit) or fallback_scale
    if scale is None:
        return None
    negative = bool(neg_paren) or raw.startswith("(")
    return (-v if negative else v) * scale


def _header_scale(text: str) -> float | None:
    m = None
    for m in _HEADER_UNIT.finditer(text):  # noqa: B007 - the last one is the nearest
        pass
    if not m:
        return None
    word = next(g for g in m.groups() if g).lower()
    return {"millions": 1e6, "billions": 1e9, "thousands": 1e3}[word]


def _scaled_in_words(text: str) -> bool:
    """Whether the nearest table header names its unit as "(Millions of Dollars)"."""
    last = None
    for last in _HEADER_UNIT.finditer(text):  # noqa: B007 - the last one is the nearest
        pass
    return bool(last and last.group(4))


def _currency(printed: str) -> str:
    """The currency an amount was printed in: an ISO code, or "$" for a bare
    dollar sign and "¥" for a yen sign, which only the filer can resolve."""
    m = re.search(_CCY, printed)
    if not m:
        return "$"  # a range's figures after the first, or a table under "$ millions"
    sym = m.group()
    return sym if sym in ("$", "¥") else _SYMBOLS[sym]


def _value_at(text: str, pos: int, table_scale: float | None):
    """The figure starting at `pos`: (low, high, unit, end) or None.

    Tried in order of specificity, so "$13 billion, plus or minus $300 million"
    is a tolerance and not a lone $13 billion, and "$2.9 billion to $3.1
    billion" is a range and not two figures.
    """
    s = text[pos:pos + 160]
    m = _PLUS_MINUS.match(s)
    if m:
        mid = _amount(m.group(1), m.group(2), m.group(3), m.group(4), table_scale)
        if mid is None:
            return None
        if m.group(9):
            tol = abs(mid) * float(m.group(9)) / 100
        else:
            tol = _amount(m.group(5), m.group(6), m.group(7), m.group(8),
                          _SCALE.get((m.group(3) or m.group(4) or "").lower()) or table_scale)
            if tol is None:
                return None
            tol = abs(tol)
        return mid - tol, mid + tol, _currency(m.group()), pos + m.end()
    m = _RANGE.match(s)
    if m:
        hi_unit = m.group(7) or m.group(8)
        hi_scale = _SCALE.get((hi_unit or "").lower()) or table_scale
        lo = _amount(m.group(1), m.group(2), m.group(3), m.group(4), hi_scale)
        hi = _amount(m.group(5), m.group(6), m.group(7), m.group(8),
                     _SCALE.get((m.group(3) or m.group(4) or "").lower()) or table_scale)
        if lo is None or hi is None:
            return None
        return min(lo, hi), max(lo, hi), _currency(m.group()), pos + m.end()
    m = _SINGLE.match(s)
    if m:
        v = _amount(m.group(1), m.group(2), m.group(3), m.group(4), table_scale)
        if v is None:
            return None
        return v, v, _currency(m.group()), pos + m.end()
    return None


def _pct_at(text: str, pos: int):
    s = text[pos:pos + 80]
    m = _PCT_RANGE.match(s)
    if m:
        a, b = float(m.group(1)), float(m.group(2))
        return min(a, b), max(a, b), "pct", pos + m.end()
    m = _PCT_SINGLE.match(s)
    if m:
        v = float(m.group(1))
        return v, v, "pct", pos + m.end()
    return None


_LEAD = re.compile(r"\s*(?:\(\d\)|\d(?=\s))?\s*"
                   r"(?:is|are|was|were|will\s+be|to\s+be|of|at|in\s+the\s+range\s+of|"
                   r"expected\s+to\s+be(?:\s+in\s+the\s+range\s+of)?|expected\s+to\s+range\s+from|"
                   # "raising ... its full-year 2026 revenue guidance to a range of $737
                   # million": "to" only after guidance, or "revenue grew to $X" would read,
                   # and only before the figure, or "guidance to be in the range of" stops.
                   # "raising its revenue guidance to between $505 million and
                   # $515 million", "raising its revenue expectations to be between" (IonQ).
                   r"(?:guidance|outlook|expectations)"
                   r"(?:\s+to(?:\s+be)?(?=\s+(?:a\s+range\s+of\b|between\b|\$|\d)))?|"
                   # "Revenue within a range of $540 million to $560 million" (Astera Labs).
                   r"within|a\s+range\s+of|range|"
                   r"approximately|about|roughly|around|between|of\s+between|:|,|–|—|\s)*", re.I)
#: Words straight before "gross margin" that keep it the company's own.
_MARGIN_LEAD_OK = re.compile(r"\b(?:a|an|with|overall|total|consolidated|company|corporate)\s+$", re.I)


def _ascending(printed: str) -> bool:
    """Whether the two numbers of a printed range read low then high."""
    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", printed)]
    return len(nums) < 2 or nums[0] <= nums[1]


#: The tolerance a margin is guided with: "plus or minus 50 basis points".
_BASIS_POINTS = re.compile(r",?\s*(?:plus\s+or\s+minus|±|\+/-)\s*(\d+(?:\.\d+)?)\s*"
                           r"(?:(basis\s+points|bps)\b|%|percent(?:age\s+points?)?\b)", re.I)
_GROWTH_LEAD = re.compile(
    # "Net sales for FY27 are expected to grow": the period may sit between.
    r"(?:\s+(?:for|in)\s+(?:the\s+)?(?:fiscal\s+)?(?:full[\s-]year\s+|year\s+)?(?:fy\s*)?'?\d{2,4})?"
    r"\s*(?:growth|are\s+expected\s+to\s+(?:grow|increase|decline)|is\s+expected\s+to\s+"
    r"(?:grow|increase|decline)|expected\s+to\s+(?:grow|increase)|to\s+(?:grow|increase)|"
    r"(?:will\s+)?(?:grow|increase))"
    r"(?:\s+(?:of|by|in\s+a\s+range(?:\s+around)?|in\s+the\s+range\s+of|approximately|about|"
    r"around|between|from|at|,))*\s*", re.I)


#: Words that make a figure a result rather than an outlook, before the label
#: or between it and the figure: "Total revenue was $1.31 billion", "Q2 record
#: free cash flow of $377 million".
_REPORTED_BEFORE = re.compile(
    r"\b(?:was|were|record|generated|delivered|achieved|reported|reports|totaled|grew|"
    r"came\s+in)\b", re.I)
#: A figure under "... for the first quarter ended March 29, 2026:" is a
#: result, even an unaudited preliminary one — unless an outlook word follows.
_ENDED = re.compile(r"\b(?:quarter|year|months|weeks|period)\s+ended\b", re.I)
#: The same, straight after the figure: "$190.7 billion, up 5.6%", "$649.8
#: million, compared to approximately $602.5 million in the same quarter last
#: year". A comparison with the PRIOR GUIDANCE is a revision, not a result.
_REPORTED_AFTER = re.compile(
    # "outlook to $31 to $34 million, up from $28 to $32 million previously"
    # (Quantinuum) is a revision: the clause says what it was before.
    r"^[\s,]*(?:(?:was|were)\b|(?:up|down)\b(?!\s+from\s+[^.;•]{3,60}\bpreviously\b)|an?\s+(?:\d+(?:\.\d+)?%\s+)?"
    r"(?:increase|decrease|decline|improvement)|increas|decreas|"
    r"(?:compared\s+(?:to|with)|versus|vs\.?)\s+(?!(?:the\s+|our\s+|its\s+)?"
    r"(?:prior|previous|previously|earlier|original|(?:fiscal\s+)?20\d\d\b))|"
    r"[+−]\s?\d|in\s+the\s+\w+\s+quarter\s+(?:were|was))", re.I)
#: "…, representing 83% growth" after a figure: a result's usual tail, but
#: also how an outlook states its implied growth ("Aehr expects total company
#: revenue to be between $130 million and $150 million, representing
#: approximately 160%-200% year-over-year growth"). A result only when the
#: figure's own clause says nothing forward-looking.
_REPRESENTING = re.compile(r"^[\s,]*(?:representing|which\s+represents?)\b", re.I)
#: A heading that introduces a list of expectations: "Rocket Lab expects:",
#: "Business Outlook", "Q3 FY27 Guidance".
_FORWARD_HEADING = re.compile(r"guidance|outlook|expects?\s*:|as\s+follows", re.I)
_HEADING_SPAN = 500


def _clause_bounds(text: str, start: int, end: int) -> tuple[int, int]:
    """The sentence or bullet holding text[start:end]."""
    back = text[max(0, start - 400):start]
    cut = max(back.rfind(". "), back.rfind("• "), back.rfind("▪ "), back.rfind("; "),
              back.rfind("◦ "))
    lo = max(0, start - 400) + cut + 2 if cut >= 0 else max(0, start - 400)
    ahead = re.search(r"\.\s|•|▪|◦|;", text[end:end + 300])
    hi = end + ahead.start() if ahead else min(len(text), end + 300)
    return lo, hi


#: Between two labels and their two figures: "2026 Adjusted EBITDA and Adjusted
#: Free Cash Flow guidance ranges of $1,750 million - $2,050 million and $980
#: million - $1,180 million, respectively". Guidance words only.
_PAIR_LEAD = re.compile(r"\s+(?:guidance|outlook)(?:\s+ranges?)?\s+(?:of|to|at)\s+(?:between\s+)?", re.I)
#: "In May, the Company issued revenue and Adjusted EBITDA guidance of ...": the
#: year's guidance so far, told before the figure this release gives.
_RETOLD = re.compile(r"\bin\s+(?:" + "|".join(_MONTHS) + r")\b(?:\s+20\d\d)?,", re.I)
_PAIR_AND = re.compile(r"\s*,?\s+and\s+(?:between\s+)?", re.I)


def _paired(text: str, lm: re.Match, metric: Metric) -> tuple | None:
    """This label's figure in a sentence that gives two metrics and then two
    ranges, "respectively": (value, end of the pair, start of its first label), or None. Read only where
    both labels, both ranges and the word itself are there, so nothing is
    paired by guess; a third metric or figure breaks the match."""
    if metric.pct:
        return None
    for other in METRICS:
        if other.key == metric.key or other.pct:
            continue
        ahead = re.match(r"\s+and\s+", text[lm.end():lm.end() + 10])
        behind = re.search(r"(?:" + other.label.pattern + r")\s+and\s+$", text[max(0, lm.start() - 60):lm.start()], re.I)
        if ahead and (ol := other.label.match(text, lm.end() + ahead.end())):
            at, mine, start = ol.end(), 0, lm.start()
        elif behind:
            # Dated from before the first label: "2026 Adjusted EBITDA and Adjusted ...".
            at, mine, start = lm.end(), 1, max(0, lm.start() - 60) + behind.start()
        else:
            continue
        lead = _PAIR_LEAD.match(text, at)
        first = _value_at(text, lead.end(), None) if lead else None
        joint = _PAIR_AND.match(text, first[3]) if first else None
        second = _value_at(text, joint.end(), None) if joint else None
        if (second and first[0] != first[1] and second[0] != second[1]
                and re.match(r"\s*,?\s*respectively\b", text[second[3]:second[3] + 20], re.I)):
            return (first, second)[mine], second[3], start
    return None


def parse_release(text: str) -> list[dict]:
    """Every guided figure a release states, before dating and plausibility.

    One dict per figure: metric, basis, low, high, unit ('usd' | 'pct'),
    prior when the release restates the guidance it replaces, the candidate
    Periods nearest first, and the evidence it was read from.
    """
    text = re.sub(r"\s+", " ", text)
    out: list[dict] = []
    for metric in METRICS:
        for lm in metric.label.finditer(text):
            if _PART.search(text[max(0, lm.start() - 30):lm.start()]):
                continue
            if metric.key == "revenue" and _qualified(text, lm.start()):
                continue
            after = lm.end()
            back = text[max(0, lm.start() - _LOOKBACK):lm.start()]
            table_scale = _header_scale(back[-600:])
            values: list[tuple] = []
            unit = None
            pair = _paired(text, lm, metric)
            if pair:
                v, end, first = pair
                lo, hi = _clause_bounds(text, first, end)
                if _RETOLD.search(text[lo:first]):
                    continue
                out.append({
                    "metric": metric.key,
                    "basis": "non-gaap" if metric.key != "revenue" and re.search(
                        r"adjusted|non-?gaap", lm.group(), re.I) else "",
                    "low": v[0], "high": v[1], "unit": v[2], "prior": None,
                    "periods": list(reversed(periods_in(text[max(0, first - _LOOKBACK):first],
                                                        max(0, first - _LOOKBACK)))),
                    "evidence": text[max(lo, first - 120):max(hi, end)].strip()})
                continue
            # Growth first: "net sales are expected to grow 3.0% to 3.75%" names
            # a rate, and the dollar reading must not reach past it to a later $.
            gm = _GROWTH_LEAD.match(text, after)
            if metric.growth and gm and gm.end() > after + 2:
                v = _pct_at(text, gm.end())
                if v:
                    values.append(v)
                    unit = "pct"
            start = after
            loss = False
            if metric.pct:
                # "Products gross margin", "homebuilding gross margin", "a
                # blended gross margin": a part's margin, not the company's.
                if _qualified(text, lm.start()) and not _MARGIN_LEAD_OK.search(
                        text[max(0, lm.start() - 20):lm.start()]):
                    continue
                lead = _LEAD.match(text, after)
                start = lead.end() if lead else after
                if start - after > _GAP:
                    continue
                v = _pct_at(text, start)
                # A range reads low to high and spans a few points: "45.1 %
                # -0.1 %" is a results table's margin and its change.
                if not v or v[0] < 0 or v[1] - v[0] > 10 or (
                        v[0] != v[1] and not _ascending(text[start:v[3]])):
                    continue
                # "Gross Margin 17.0% 18.0%": table columns — low and high, GAAP
                # and non-GAAP, or successive quarters; the row does not say.
                if v[0] == v[1] and re.match(r"\s*-?\d+(?:\.\d+)?\s*%", text[v[3]:]):
                    continue
                # "GAAP and non-GAAP gross margins are expected to be 63.3% and
                # 63.5%, respectively": two figures, not a range.
                if re.match(r"[^.;•]{0,60}\brespectively\b", text[v[3]:], re.I):
                    continue
                # "gross margin of 35.2%, in-line with our guidance": a result.
                if re.match(r"[\s,]*(?:in[\s-]line\s+with|above|below|exceeding|at\s+the\s+(?:high|low)|"
                            r"(?:improved|expanded|contracted|declined)\b)", text[v[3]:], re.I):
                    continue
                # "the previous outlook for gross margin of approximately 46.9%",
                # "exceeding the Company's 2024 gross margin guidance range".
                if re.search(r"\b(?:previous|prior|original|exceed\w*|above|below|within|in[\s-]line\s+with)\b"
                             r"[^.;•]{0,40}$", text[max(0, lm.start() - 60):lm.start()], re.I):
                    continue
                pm_ = _BASIS_POINTS.match(text, v[3])
                if pm_ and v[0] == v[1]:
                    # "approximately 54%, plus or minus 50 basis points" (AMD).
                    d = float(pm_.group(1)) / (100 if pm_.group(2) else 1)
                    v = (v[0] - d, v[1] + d, "pct", v[3] + pm_.end() - pm_.start())
                values.append(v)
                unit = "pct"
            if not values:
                # Revenue is never a loss; EBITDA and cash flow can be.
                lm_loss = _LOSS.match(text, after) if metric.key != "revenue" else None
                loss = lm_loss is not None
                lead = _LEAD.match(text, lm_loss.end() if lm_loss else after)
                start = lead.end() if lead else after
                if start - after > _GAP or _OTHER_METRIC.search(text[after:start]):
                    continue
                v = _value_at(text, start, table_scale)
                if not v:
                    continue
                values.append(v)
                unit = "amount"
                # A second figure straight after the first is the next column
                # of the same table row ("$1,523.2 - $1,529.2 million $5,991.1
                # - $6,011.1 million"). A second column that repeats the first
                # is GAAP beside non-GAAP (Micron), not another period.
                for _ in range(2):
                    last = values[-1]
                    nxt = re.match(r"\s*(?:[—–-]\s*)?", text[last[3]:])
                    w = _value_at(text, last[3] + (nxt.end() if nxt else 0), table_scale)
                    if not w:
                        break
                    if (w[0], w[1]) != (last[0], last[1]):
                        values.append(w)
                    else:
                        values[-1] = (last[0], last[1], last[2], w[3])
            if loss:
                # "loss of ($13) million" says it twice; it is still a loss.
                values = [(-max(abs(a), abs(b)), -min(abs(a), abs(b)), u, e)
                          for a, b, u, e in values]
            end = values[-1][3]
            lo, hi = _clause_bounds(text, lm.start(), end)
            clause = text[lo:hi]
            # A result, not an outlook.
            if _REPORTED_BEFORE.search(text[max(lo, lm.start() - 60):start]):
                continue
            if _REPORTED_AFTER.match(text[end:hi]):
                continue
            if _REPRESENTING.match(text[end:hi]) and not _FORWARD.search(text[lo:start]):
                continue
            # "raised its revenue and Adjusted EBITDA guidance to $4.630 billion -
            # $4.690 billion and $1.540 billion - $1.560 billion, respectively": the
            # first figure is the first label's, not necessarily this one's. Only
            # a second figure straight after says so: "$146 million to $151 million,
            # translating to ... 4% to 8%, respectively" is the net sales range.
            if re.match(r"\s*,?\s*and\s+(?:between\s+|approximately\s+|about\s+)?[$\d(]"
                        r"[^.;]{0,120}\brespectively\b", text[end:], re.I):
                continue
            # The guidance this figure replaces, when the release restates it.
            tail = text[end:end + 260]
            prior = None
            restated = False
            pm = _PRIOR.search(tail)
            if pm and unit == "amount" and pm.start() < 120:
                pl_ = _PRIOR_LEAD.match(tail, pm.end())
                lead = _LEAD.match(tail, pl_.end())
                p = _value_at(tail, lead.end() if lead else pl_.end(), table_scale)
                if p:
                    # The guidance a loss replaces was a loss too, whether or
                    # not it says so again ("loss of $63 million to $57
                    # million, compared to prior guidance of $65 million to
                    # $55 million").
                    if pl_.group(1) or loss:
                        prior = (-max(abs(p[0]), abs(p[1])), -min(abs(p[0]), abs(p[1])))
                    else:
                        prior = (p[0], p[1])
                    # Restating THIS figure's prior: in its own clause, with no
                    # other metric between ("net sales of $3.18 billion for
                    # fiscal 2025. Net income is expected to be ... (previously
                    # ...)" restates net income's).
                    restated = not _OTHER_METRIC.search(tail[:pm.start()])
            # An outlook says so: in its own sentence, or in the heading of the
            # list or table it sits in.
            # A range may rely on its heading; a lone figure in a table under
            # an "Outlook" heading is as often last year's actual (AMD's free
            # cash flow reconciliation), so it has to say so itself.
            ranged = values[0][0] != values[0][1] or bool(
                re.search(r"\bin\s+a\s+range|\brange\s+of\b", text[after:end], re.I))
            if ranged:
                if not (_FORWARD.search(clause) or _FORWARD_HEADING.search(back[-_HEADING_SPAN:])):
                    continue
            elif _scaled_in_words(back[-600:]) and not _value_at(text, start, None):
                # "(Millions of Dollars)" heads whole statements: a lone figure
                # under it is a result (Whirlpool's cash flow to date) or one
                # column of low and high (Vistra's reconciliation).
                continue
            else:
                # A lone figure needs its own sentence to say it is expected,
                # before the figure, and a sentence rather than a flattened
                # table (a clause that long has no sentence in it) — or to
                # restate the guidance it replaces, which only an outlook does
                # ("• Revenue of approximately $2.4 billion compared to the
                # prior guidance midpoint of approximately $3.0 billion", under
                # "revising its fiscal year 2026 guidance as follows:").
                if lm.start() - lo > 250 or not (
                        _FORWARD.search(text[lo:start]) or restated):
                    continue
            # "...the first quarter ended March 29, 2026: • Revenue of
            # approximately $970 million to $985 million" is a result.
            ended = list(_ENDED.finditer(back[-250:]))
            if ended and not _FORWARD.search(back[-250:][ended[-1].end():]):
                continue
            evidence = text[max(lo, lm.start() - 120):min(len(text), max(hi, end + 60))].strip()
            # Periods, nearest first: named in the clause after the label ("for
            # Q3 and $2.80 to $2.87 for FY27"), then everything above it — the
            # clause's own opening, then the headings.
            # Only just past the figure: further on is the next list's heading
            # ("$126 - $128 million Implied Fourth-quarter 2025:") or the next
            # exhibit's title.
            window = text[after:min(hi, end + 30)]
            ahead = [p for p in periods_in(window, after)
                     if re.search(r"\b(?:for|in|during|of)\s+(?:the\s+)?$",
                                  text[max(0, p.at - 16):p.at], re.I)
                     and ":" not in text[p.at:p.at + 22]]
            above = periods_in(back, lm.start() - len(back))
            # A margin's basis is in its own label ("GAAP gross margin 63.3%"
            # under a "GAAP to non-GAAP" heading is GAAP).
            basis = "non-gaap" if metric.key != "revenue" and re.search(
                r"non-?gaap|adjusted",
                text[max(0, lm.start() - 22):lm.end()] if metric.pct
                else text[max(0, lm.start() - 40):lm.end()], re.I) else ""
            key = metric.key + ("_growth" if unit == "pct" and not metric.pct else "")
            # Columns headed "Prior Guidance | Updated Guidance" (or "Current |
            # Prior", or with an "Actual" column first) are one period's
            # revision, not several periods.
            head = back[-_HEADER_SPAN:]
            roles = [m.group(1).lower() for m in re.finditer(
                r"\b(actual|prior|previous|current|updated|revised|new)\b", head, re.I)]
            if len(values) > 1 and len(roles) >= len(values) and \
                    {"prior", "previous"} & set(roles[-len(values):]):
                cols = roles[-len(values):]
                pairs = list(zip(values, cols, strict=True))
                now = [v for v, r in pairs if r in ("current", "updated", "revised", "new")]
                was = [v for v, r in pairs if r in ("prior", "previous")]
                if len(now) == 1:
                    values, prior = now, ((was[0][0], was[0][1]) if was else prior)
                else:
                    values = values[:1]
            if len(values) > 1:
                # One period per column, from the header just above the row.
                header = [p for p in above if lm.start() - p.at <= _HEADER_SPAN]
                cols = header[-len(values):] if len(header) >= len(values) else None
                if cols is None:
                    values = values[:1]
                else:
                    for val, per in zip(values, cols, strict=True):
                        out.append({"metric": key, "basis": basis, "low": val[0], "high": val[1],
                                    "unit": val[2], "prior": None, "periods": [per],
                                    "evidence": evidence})
                    continue
            val = values[0]
            out.append({"metric": key, "basis": basis, "low": val[0], "high": val[1],
                        "unit": val[2], "prior": prior,
                        "periods": ahead + list(reversed(above)), "evidence": evidence})
    return out


#: A guided quarter against the last filed quarter, and a year against it.
QUARTER_BAND = (0.4, 3.0)
YEAR_BAND = (2.0, 12.0)


def plausible(metric: str, scope: str, mid: float, last_quarter: float | None) -> bool:
    """Whether a guided amount is the right size for its period.

    Only revenue is checked against the filed quarter: EBITDA and cash flow can
    swing through zero, so a ratio says nothing about them. Growth rates are
    bounded on their own.
    """
    if metric.endswith("_growth"):
        return -60.0 <= mid <= 300.0
    if metric == "gross_margin":
        return 0.0 < mid < 100.0
    if metric != "revenue":
        return True
    if mid <= 0:
        return False
    if not last_quarter or last_quarter <= 0:
        return True  # a new filer: dated and unit-checked, not size-checked
    lo, hi = QUARTER_BAND if scope == "quarter" else YEAR_BAND
    return lo <= mid / last_quarter <= hi


def _verbatim(row: dict) -> bool:
    """The printed digits of each end appear in the evidence as filed."""
    flat = row["evidence"].replace(",", "")

    def printed(v: float) -> bool:
        a = abs(v)
        for scale in (1e9, 1e6, 1e3, 1.0):
            x = a / scale
            for dp in (0, 1, 2, 3):
                s = f"{x:.{dp}f}"
                if float(s) == round(x, dp) and abs(float(s) - x) < 1e-9 * max(1, x) and s in flat:
                    return True
        return False

    if row["unit"] == "pct":
        # "54%, plus or minus 50 basis points" prints the midpoint only.
        return (printed(row["low"]) and printed(row["high"])) or (
            row["low"] != row["high"] and printed((row["low"] + row["high"]) / 2)
            and bool(_BASIS_POINTS.search(row["evidence"])))
    # A tolerance ("plus or minus 2%") prints the midpoint, not the ends.
    mid = (row["low"] + row["high"]) / 2
    return (printed(row["low"]) and printed(row["high"])) or printed(mid)


def extract(text: str, *, filed: date, fye: str, fy_offset: int = 0,
            last_quarter_revenue: float | None = None,
            cal: FiscalCalendar | None = None, dollar: str = "USD", yen: str = "JPY",
            usd_per=None) -> tuple[list[dict], dict[str, int]]:
    """Dated, checked guidance rows from one release, and why others were refused.

    Amounts are kept in US dollars, as every figure on file is. One printed in
    another currency ("€14.2 billion") is checked as printed, then converted
    with `usd_per(code) -> USD per unit` (the rate on the filing date); with no
    rate it is refused. A bare "$" is `dollar` and "¥" is `yen`: a Canadian
    filer's 6-K means Canadian dollars, a Chinese one's yuan."""
    refused = {"no_period": 0, "half_year": 0, "implausible": 0, "not_verbatim": 0,
               "no_rate": 0}
    rows: list[dict] = []
    seen: set[tuple] = set()
    stated_at: dict[tuple, int] = {}
    stated_row: list[bool] = []
    key_at: dict[tuple, int] = {}
    for r in parse_release(text):
        if r["periods"] and r["periods"][0].scope == "half":
            refused["half_year"] += 1
            continue
        # The nearest period named is the figure's period. When that one is
        # already over, the figure is a result or a base ("based on the
        # following Q3 FY26 figures"), and a later period further up the page
        # does not make it guidance.
        got = period_end(r["periods"][0], fye, filed, fy_offset, cal) if r["periods"] else None
        dated = (r["periods"][0], *got) if got else None
        if dated is None:
            refused["no_period"] += 1
            continue
        p, end, label = dated
        code = {"$": dollar, "¥": yen}.get(r["unit"], r["unit"])
        rate = 1.0
        if code not in ("pct", "USD"):
            rate = usd_per(code) if usd_per else None
            if not rate:
                refused["no_rate"] += 1
                continue
        mid = (r["low"] + r["high"]) / 2 * rate
        if not plausible(r["metric"], p.scope, mid, last_quarter_revenue):
            refused["implausible"] += 1
            continue
        row = {"metric": r["metric"], "basis": r["basis"], "scope": p.scope,
               "fiscal_year": label,
               "fiscal_quarter": p.quarter, "period_end": end.isoformat(),
               "unit": "pct" if code == "pct" else "usd", "low": r["low"], "high": r["high"],
               "prior_low": r["prior"][0] if r["prior"] else None,
               "prior_high": r["prior"][1] if r["prior"] else None,
               "evidence": r["evidence"][:600]}
        if not _verbatim(row):
            refused["not_verbatim"] += 1
            continue
        if rate != 1.0:
            # Checked as printed; kept in dollars.
            row.update({k: row[k] * rate for k in ("low", "high", "prior_low", "prior_high")
                        if row[k] is not None})
        # The scope is part of the key: a December filer's fourth quarter and
        # its year both end on 31 December, and keyed on the date alone the
        # second of the two was dropped as a restatement of the first (Vertiv's
        # third-quarter 2026 release lost its full-year sales outlook).
        key = (row["metric"], row["basis"], row["scope"], row["period_end"])
        figure = ("fig", row["metric"], row["low"], row["high"])
        held = key_at.get(key)
        if (held is not None and rows[held]["low"] == rows[held]["high"]
                and row["low"] < row["high"] and row["low"] <= rows[held]["low"] <= row["high"]):
            # A midpoint stated first ("net sales of $4,413 million ... at the
            # midpoint of guidance") and the range around it in the table
            # below: the range is the outlook.
            seen.add(figure)
            stated_at[figure] = held
            rows[held] = row
            continue
        if key in seen or figure in seen:
            # The same outlook, restated in the CFO commentary exhibit. When
            # the restatement names its year end ("for the fiscal year ending
            # June 25, 2027") and the first mention only said "fiscal 2027",
            # the stated date is the better one.
            at = stated_at.get(figure)
            if (p.stated is not None and at is not None and not stated_row[at]
                    and rows[at]["scope"] == "year" and rows[at]["fiscal_year"] == label):
                seen.discard((rows[at]["metric"], rows[at]["basis"], rows[at]["scope"], rows[at]["period_end"]))
                key_at.pop((rows[at]["metric"], rows[at]["basis"], rows[at]["scope"], rows[at]["period_end"]), None)
                rows[at] = row
                key_at[key] = at
                stated_row[at] = True
                seen.add(key)
            continue
        seen.update((key, figure))
        key_at[key] = len(rows)
        stated_at[figure] = len(rows)
        stated_row.append(p.stated is not None)
        rows.append(row)
    return rows, refused


# ── Ingest ───────────────────────────────────────────────────────────────────

_RELEASES = 8


def select_filings(recent: dict, limit: int = _RELEASES) -> list[dict]:
    """The 8-Ks to read for guidance from a submissions index, newest first:
    the latest `limit` results releases (Item 2.02), and every Regulation FD
    filing (Item 7.01) in the same span.

    A guidance change between reports arrives under 7.01, often beside another
    item: Fluence's fiscal 2026 revenue outlook went from $3.0 billion to $2.4
    billion on 16 September 2026 in an 8-K filed under Items 5.02 (a new chief
    operating officer), 7.01 and 9.01. Read only at 2.02, the August range
    stood as current for two months. Most 7.01 filings carry no outlook (a
    conference deck, a governance letter); the parser keeps only figures dated
    to a period still ahead and printed verbatim, so reading them costs a fetch.
    """
    forms = recent.get("form", [])
    items = recent.get("items", [""] * len(forms))
    out: list[dict] = []
    results = 0
    for i, form in enumerate(forms):
        if form not in ("8-K", "8-K/A"):
            continue
        cited = items[i] or ""
        if "2.02" in cited:
            results += 1
        elif "7.01" not in cited:
            continue
        out.append({"accession": recent["accessionNumber"][i], "filed": recent["filingDate"][i]})
        if results >= limit:
            break
    return out


def releases(cik: int, limit: int = _RELEASES
             ) -> tuple[list[dict], str]:  # pragma: no cover - network
    """The 8-Ks to read for guidance (`select_filings`) and the fiscal year end."""
    from src.ingest import sec

    sub = sec.submissions(str(cik), max_age_hours=sec.SAME_RUN_HOURS)
    recent = sub.get("filings", {}).get("recent", {})
    return select_filings(recent, limit), sub.get("fiscalYearEnd") or "1231"


def release_text(cik: int, accession: str, cache_dir) -> str:  # pragma: no cover - network
    """A release's exhibits as text, kept in bronze: a filing never changes, so
    a weekly run fetches only what is new."""
    from pathlib import Path

    from src.ingest.base import write_atomic
    from src.ingest.eps_guidance import release_text as fetch

    path = Path(cache_dir) / f"{accession}.txt"
    if path.exists():
        return path.read_text()
    text = fetch(cik, accession)
    if text:
        write_atomic(path, text)
    return text


def quarterly_revenue(ch, symbols: list[str] | None = None
                      ) -> dict[str, list[tuple[date, float]]]:  # pragma: no cover - db
    """Each company's filed quarterly revenue, oldest first, for the size check."""
    where = "AND symbol IN {s:Array(String)}" if symbols else ""
    rows = ch.query(
        "SELECT symbol, period_end, argMax(value, first_filed) FROM financials_std FINAL "
        "WHERE field = 'revenue' AND period_type = 'quarterly' AND value > 0 "
        f"{where} GROUP BY symbol, period_end ORDER BY symbol, period_end",
        parameters={"s": symbols} if symbols else None).result_rows
    out: dict[str, list[tuple[date, float]]] = {}
    for sym, end, v in rows:
        out.setdefault(sym, []).append((end, float(v)))
    return out


def quarter_before(series: list[tuple[date, float]], filed: date) -> float | None:
    """The latest quarter that had ended by the filing: guidance two years old
    is sized against the business as it was then, not as it is now."""
    before = [v for end, v in series if end < filed]
    return before[-1] if before else None


def recent_reporters(ch, days: int) -> dict[str, int]:  # pragma: no cover - db
    """Companies that furnished an earnings release (Item 2.02) or a Regulation
    FD disclosure (Item 7.01) in the last `days` days, from the 8-K event feed:
    the only ones whose guidance can have changed since the last run."""
    rows = ch.query(
        "SELECT symbol, any(cik) FROM eightk_events FINAL "
        "WHERE filed >= today() - {d:UInt32} "
        "AND (items LIKE '%Results of Operations%' OR items LIKE '%Regulation FD%') "
        "AND symbol != '' GROUP BY symbol", parameters={"d": days}).result_rows
    return {s: int(c) for s, c in rows}


#: A year's own annual report is filed within this many days of its end.
_OWN_REPORT_DAYS = 135


def fiscal_year_offsets(ch, symbols: list[str] | None = None
                        ) -> dict[str, int]:  # pragma: no cover - db
    """How each company names its fiscal years: the label its XBRL gives its
    latest annual period, minus the calendar year that period ends in (early-
    January ends counted to December). 0 for most; -1 for Target.

    Only a year filed soon after it ended: `fy` is the filing's own year, so a
    prospectus stamps last year with this one. Quantinuum's 2025, filed in its
    S-1 of December 2026, read as "fiscal 2026", and its $31-34M outlook for
    2026 was refused as a year already over."""
    where = "AND symbol IN {s:Array(String)}" if symbols else ""
    rows = ch.query(
        "SELECT symbol, argMax(toInt32(fy) - toYear(period_end - 7), period_end) "
        "FROM financials_std FINAL "
        "WHERE field = 'revenue' AND period_type = 'annual' AND fy > 0 "
        f"AND filed <= period_end + {_OWN_REPORT_DAYS} {where} GROUP BY symbol",
        parameters={"s": symbols} if symbols else None).result_rows
    return {s: int(v) for s, v in rows if v in (-1, 0, 1)}


def fye_of(period_end: date) -> str:
    """A fiscal year end as EDGAR writes it ("0529"), from a filed year's end."""
    return period_end.strftime("%m%d")


def fiscal_year_ends(ch, symbols: list[str] | None = None
                     ) -> dict[str, str]:  # pragma: no cover - db
    """Each company's fiscal year end, from its own latest annual revenue
    period. EDGAR's `fiscalYearEnd` is wrong for some filers: "1231" for Aehr,
    whose years end in late May, which dated its fiscal 2026 to December."""
    where = "AND symbol IN {s:Array(String)}" if symbols else ""
    rows = ch.query(
        "SELECT symbol, max(period_end) FROM financials_std FINAL "
        "WHERE field = 'revenue' AND period_type = 'annual' AND period_end <= today() "
        f"{where} GROUP BY symbol",
        parameters={"s": symbols} if symbols else None).result_rows
    return {s: fye_of(d) for s, d in rows}


def fiscal_calendars(ch, symbols: list[str] | None = None
                     ) -> dict[str, FiscalCalendar]:  # pragma: no cover - db
    """Each 52/53-week filer's calendar (`calendar_of`), from the year and
    quarter ends of its own filed revenue. Month-end filers are absent."""
    where = "AND symbol IN {s:Array(String)}" if symbols else ""
    rows = ch.query(
        "SELECT symbol, groupUniqArrayIf(period_end, period_type = 'annual'), "
        "groupUniqArrayIf(period_end, period_type = 'quarterly') FROM financials_std FINAL "
        "WHERE field = 'revenue' AND period_type IN ('annual', 'quarterly') "
        f"AND period_end <= today() {where} GROUP BY symbol",
        parameters={"s": symbols} if symbols else None).result_rows
    out = {}
    for sym, years, quarters in rows:
        cal = calendar_of(list(years), quarters)
        if cal is not None:
            out[sym] = cal
    return out


def _usd_per(fx, filed: date):
    """USD per unit of a currency on the filing date, or None (no `fx`)."""
    if fx is None:
        return None

    def rate(code: str) -> float | None:
        conv = fx.to_usd(1.0, code, filed.isoformat())
        return conv[1] if conv and conv[1] else None

    return rate


_ROW_KEY = ("accession", "metric", "basis", "scope", "period_end")


def reads_path(root, dataset: str, as_of: str):
    """The file listing the filings a run re-read, keyed by its silver dataset:
    the earnings-release scan and the 8-K classifier both call ingest_filings,
    and an unkeyed name let one run's list overwrite the other's."""
    from pathlib import Path

    return Path(root) / "bronze" / "guidance_reads" / f"{dataset}-{as_of}.txt"


def superseded(old, new, reread: set[str]):
    """Rows of `old` a re-read replaces: from a filing in `reread` whose new
    parse no longer produces them. Rows of filings not re-read stay."""
    import polars as pl

    cand = old.filter(pl.col("accession").is_in(sorted(reread)))
    if new.height == 0 or cand.height == 0:
        return cand
    key = [c for c in _ROW_KEY if c in cand.columns and c in new.columns]
    keep = new.select(key).unique().cast({c: cand.schema[c] for c in key})
    return cand.join(keep, on=key, how="anti")


def ingest(symbols: dict[str, int] | None = None, *, ch=None, as_of: str | None = None,
           data_dir: str | None = None,
           limit: int = _RELEASES) -> int:  # pragma: no cover - network
    """Guidance from each company's recent earnings releases (Item 2.02) and
    Regulation FD filings (Item 7.01)."""
    if symbols is None:
        from src.ingest.symbols import fetch_symbols

        symbols = {r["ticker"].upper(): int(r["cik"])
                   for r in fetch_symbols() if r.get("ticker") and r.get("cik")}
    filings: list[dict] = []
    skipped: list[str] = []
    for ticker, cik in sorted(symbols.items()):
        try:
            found, fye = releases(cik, limit)
        except Exception:  # noqa: BLE001 - one company must not stop the run
            skipped.append(ticker)
            continue
        filings += [{"symbol": ticker, "cik": cik, "fye": fye, **f} for f in found]
    # Said out loud: a company skipped here has no guidance until next week's
    # run, and an empty answer for it looks exactly like "gives no guidance".
    if skipped:
        print(f"[company-guidance] {len(skipped)} of {len(symbols)} companies skipped "
              f"(submissions unreadable): {', '.join(skipped[:20])}", flush=True)
    return ingest_filings(filings, ch=ch, as_of=as_of, data_dir=data_dir,
                          companies=len(symbols))


def ingest_filings(filings: list[dict], *, ch=None, as_of: str | None = None,
                   data_dir: str | None = None, dataset: str = "company_guidance",
                   companies: int | None = None, fx=None) -> int:  # pragma: no cover - network
    """Guidance from specific 8-Ks: dicts of symbol, cik, accession, filed and,
    when known, fye. `ingest` passes a company's earnings releases; the Jev
    8-K classifier (transform/eightk_classify.py) passes catch-all filings it
    judged to carry guidance — investor days and mid-quarter updates, which
    the earnings-release scan never reads; `sixk_results.guidance` passes a
    foreign filer's 6-K releases with their text and currency ("text",
    "dollar", "yen"), and `fx` to put a euro outlook in dollars. Each caller writes its own silver
    dataset so neither run overwrites the other's partition."""
    import os
    import time
    from datetime import UTC, datetime
    from pathlib import Path

    import polars as pl

    from src.ingest.eightk import filing_url

    as_of = as_of or datetime.now(UTC).date().isoformat()
    ts = datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="seconds")
    root = Path(data_dir or os.environ.get("DATA_DIR", "./data"))
    tickers = sorted({f["symbol"] for f in filings})
    sizes = quarterly_revenue(ch, tickers) if ch is not None and tickers else {}
    offsets = fiscal_year_offsets(ch, tickers) if ch is not None and tickers else {}
    filed_fyes = fiscal_year_ends(ch, tickers) if ch is not None and tickers else {}
    cals = fiscal_calendars(ch, tickers) if ch is not None and tickers else {}

    rows: list[dict] = []
    refused = {"no_period": 0, "half_year": 0, "implausible": 0, "not_verbatim": 0,
               "no_rate": 0}
    guided: set[str] = set()
    reread: list[str] = []
    fyes: dict[int, str] = {}
    for f in filings:
        ticker, cik = f["symbol"], int(f["cik"])
        fye = filed_fyes.get(ticker) or f.get("fye") or fyes.get(cik)
        if not fye:
            try:
                from src.ingest import sec

                fye = fyes[cik] = sec.submissions(str(cik)).get("fiscalYearEnd") or "1231"
            except Exception:  # noqa: BLE001 - one company must not stop the run
                continue
        text = f.get("text") or release_text(cik, f["accession"], root / "bronze" / "release_text")
        if not text:
            continue
        reread.append(f["accession"])
        filed = date.fromisoformat(str(f["filed"]))
        got, why = extract(text, filed=filed, fye=fye, fy_offset=offsets.get(ticker, 0),
                           last_quarter_revenue=quarter_before(sizes.get(ticker, []), filed),
                           cal=cals.get(ticker), dollar=f.get("dollar", "USD"),
                           yen=f.get("yen", "JPY"), usd_per=_usd_per(fx, filed))
        for k, v in why.items():
            refused[k] += v
        for g in got:
            guided.add(ticker)
            rows.append({"symbol": ticker, "cik": cik, "accession": f["accession"],
                         "filed": str(f["filed"]), **g,
                         "url": filing_url(str(cik), f["accession"]), "ingested_at": ts})

    out = root / "silver" / dataset / f"dt={as_of}"
    out.mkdir(parents=True, exist_ok=True)
    schema = {c: pl.Utf8 for c in SILVER_COLUMNS}
    schema.update({"cik": pl.Int64, "fiscal_year": pl.Int64, "fiscal_quarter": pl.Int64,
                   "low": pl.Float64, "high": pl.Float64, "prior_low": pl.Float64,
                   "prior_high": pl.Float64})
    # A part per run, never one data.parquet: the earnings-flash poll reads a
    # company at a time into the day's partition, every two minutes, and each
    # run rewrote the file. Fabrinet's 2 November guidance then lived only in
    # ClickHouse, and a reload from silver dropped it. The reads list likewise
    # gathers every run's filings rather than keeping the last run's.
    pl.DataFrame(rows, schema=schema).write_parquet(out / f"part-{time.time_ns()}.parquet")
    reads = reads_path(root, dataset, as_of)
    reads.parent.mkdir(parents=True, exist_ok=True)
    before = reads.read_text().split() if reads.exists() else []
    reads.write_text("\n".join(dict.fromkeys(before + reread)))
    of = companies if companies is not None else len(tickers)
    print(f"[{dataset.replace('_', '-')}] {len(rows)} figure(s) from {len(guided)} of {of} "
          f"companies; refused: {refused}", flush=True)
    return len(rows)


if __name__ == "__main__":  # pragma: no cover - operator entry point
    import sys

    from src.ingest.symbols import fetch_symbols

    wanted = {s.upper() for s in sys.argv[1:]}
    every = {r["ticker"].upper(): int(r["cik"]) for r in fetch_symbols()
             if r.get("ticker") and r.get("cik")}
    print(ingest({k: v for k, v in every.items() if not wanted or k in wanted}))
