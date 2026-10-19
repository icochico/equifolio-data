"""Organic revenue growth as the company states it, read from its earnings
releases (the Item 2.02 / 7.01 exhibits already kept in bronze/release_text).

Organic growth is non-GAAP: each company excludes acquisitions, divestitures
and usually currency by its own definition, so the figure is shown as the
company's and its words are kept. Nothing is accepted on the parse alone, and
the rules follow `company_guidance`:

* the figure must sit right after the words ("organic revenue increased 8%",
  "organic sales growth of 3%", a table's "Organic Sales Growth +2.4 %"), with
  no sentence break between them;
* an outlook is never a result. A clause that expects, guides, targets or
  states a range is skipped, and so is "growth to 10%"; so is a bullet hanging
  from a guidance or outlook lead-in ("guidance remains unchanged, reflecting:"),
  prose that will, sees, plans or names next year or a long-term framework, and
  a clause naming a year after the filing's (bar a quarter's fiscal year);
* only plain connectives may sit between the words and the figure, so a
  segment's name, a dollar amount or another figure in between rejects it, as
  do segment sentences, region tables, wide multi-column rows and ARR/AUM;
* a decline is negative: "declined", "decreased", or the figure in
  parentheses. The header "growth (decline)" does not flip the sign;
* the period is the last one named before the figure (quarter or year; "the
  fourth quarter of fiscal year 2025" is a quarter, a "full-year guidance"
  mention is no period, and a half, six or nine months or year-to-date is
  refused), dated
  from the company's own filed period ends, so a Q4 release filed before the
  10-K is still dated to December;
* a figure outside -60% to +200% is a misread and is dropped;
* the first figure in reading order wins for each period type. Releases lead
  with the total company and break segments out further down.

CLI:  python -m src.ingest.organic_growth AME CARR [--all] [--as-of PARTITION]
"""
from __future__ import annotations

import calendar
import re
from datetime import date, timedelta

SILVER_COLUMNS = ("symbol", "cik", "accession", "filed", "period_end", "period_type",
                  "value_pct", "words", "url", "ingested_at")
PLAUSIBLE = (-60.0, 200.0)

_SUBJECT = (r"\borganic\s+(?:\d\s+)?(?:net\s+)?"
            r"(?:(?:revenues?|sales)(?:\s+(?:growth|change|increase|decline|decrease))?|growth)\b")
#: What may sit between the words and the figure: the verbs and connectives of
#: "increased 8%", "growth of nearly 10 percent", "growth was", a footnote mark
#: or a table's "(non-GAAP)". Anything else (a segment's name, a dollar amount,
#: another figure) means the figure belongs to something other than the words.
_GAP_WORD = (r"(?:increas(?:e|es|ed|ing)|grew|grow|grows|growth|rose|rise|rises|up|down|declin(?:e|es|ed)|"
             r"decl\s?ined|decreas(?:e|es|ed)|fell|fall|of|was|were|is|by|at|in|coming|rate|change|"
             r"approximately|about|nearly|roughly|around|negative|positive|flat|"
             r"\(\s*(?:non-gaap|decline|decrease)\s*\)|\(\s*(?:see|non-gaap)\b[^()]{0,60}\)|\(\s*[\da-z]\s*\)|\d(?:,\d)*(?![\d.,%])|\*|"
             r"for\s+the\s+(?:fiscal\s+)?(?:full\s+)?(?:first\s+|second\s+|third\s+|fourth\s+)?(?:quarter|year))")
_FIGURE = re.compile(
    _SUBJECT
    + r"(?P<gap>(?:\s*" + _GAP_WORD + r"(?![A-Za-z])){0,8})"
    + r"\s*(?P<open>\()?\s*(?P<sign>[+\-−])?\s*(?<![\d.,])(?P<num>\d{1,3}(?:\.\d+)?)\s*\)?\s*(?:%|percent\b)",
    re.I)
#: "negative organic sales growth of 2.2%", "lower core organic sales of 8.8%".
_NEGATIVE_BEFORE = re.compile(
    r"\b(?:(?:negative|lower|weaker|reduced)|(?:declin\w*|decreas\w*|drop\w*|fall\w*|reduction)\s+in(?:\s+the)?)"
    r"\s+(?:core\s+|net\s+)*$", re.I)
#: A table broken out by region or segment: its rows are not the company's.
_BREAKOUT = re.compile(r"\bby\s+(?:region|segment|business|geograph\w*|reportable)", re.I)
_BREAKOUT_SPAN = 3000
#: A reconciliation printed for the outlook, not the result.
_FORWARD_TABLE = re.compile(r"reconciliation\s+of\s+forward[\s-]+looking", re.I)
#: Growth of something that is not revenue.
_NOT_REVENUE = re.compile(r"\bAUM\b|net\s+flows|annuali[sz]ed|\bsubscription|\bARR\b|annual\s+recurring|\bbacklog|\bbookings?\b|\borders\b|\bACV\b|case\s+volume|\bproduction\b|recurring\s+fee|"
                         r"\bCAGR\b|compound(?:ed)?\s+annual", re.I)
#: "...48% for our commercial aerospace parts": the figure is for a part of the company.
_PART_AFTER = re.compile(r"\s*(?:%|percent)?\s*,?\s*(?:for|in|from|within)\s+(?:our|its|the|their)\s+"
                        r"(?!(?:quarter|year|full|first|second|third|fourth|period|month|prior|"
                        r"comparable|same|previous|last|current|fiscal|three|six|nine|twelve|"
                        r"company|total|consolidated|aggregate)\b)", re.I)
#: A table whose first column may be one of several entities (the last is "Consolidated").
_COLUMN_HEADER = re.compile(r"\bconsolidated\b|\btotal\s+company\b|\bpayments\s+total\b|\bworld\s+total\b|\btotal\s+total\b", re.I)
#: Four or more figures in a row: several entities or periods side by side.
_WIDE_ROW = re.compile(r"(?:\s*\(?\s*[+\-−]?\s*\d[\d.,]*\s*\)?\s*%\)?){3,}", re.I)
#: The next column of a table row: a bare figure or one whose parentheses close right
#: after the sign ("3.4 %", "(1 %)"), never a prose gloss with words in it ("(3.4% on a per day basis)").
_NEXT_FIGURE = re.compile(r"\s*\)?\s*(?:\(\s*[+\-−]?\d[\d.,]*\s*(?:%|percent)\s*\)|[+\-−]?\d[\d.,]*\s*(?:%|percent))")
#: "United States based organic net sales": a geography, not the company.
_BASED_BEFORE = re.compile(r"\bbased\s+$|\btotal\s+and\s+$|\breported\s+and\s+$|\bpro\s+forma\s+$|\brecurring\s+$|\bROW\s*\d?\s*$", re.I)
#: A sentence about one segment or group, just before or around the figure.
_SEGMENT_WORDS = re.compile(r"\bsegments?\b|\bdivisions?\b|\bGroup['’]s\b", re.I)
_SEGMENT_ONE = re.compile(r"\bsegment(?!s)|\bdivision(?!s)|\bGroup['’]s\b", re.I)
#: Words that make a figure the company's even after segments have been introduced.
_COMPANY_MARKER = re.compile(r"\btotal\b|\bconsolidated\b|\bcompany\b|\boverall\b|\bworldwide\b|\bhighlights\b", re.I)
_SEGMENT_MENTION = re.compile(r"\bsegments?\b", re.I)
_ACROSS_SEGMENTS = re.compile(r"\bacross\s+(?:all|both|each\s+of|our|the|its)\s+(?:\w+\s+)?segments?\b", re.I)
#: "Federal Solutions growth of 13%, including organic growth of 11%": the organic part of a named part's growth.
_PART_GROWTH_BEFORE = re.compile(
    r"(?P<name>(?-i:\b(?!Total\b|Revenues?\b|Net\b|Company\b|Overall\b|Reported\b|Record\b|Sales\b)[A-Z][A-Za-z&]+"
    r"(?:\s+[A-Za-z&]+){0,2}))\s+(?:(?:revenues?|sales)\s+)?"
    r"(?:growth\s+of|(?:increased|grew|rose|up)\s+(?:by\s+)?)\s*[\d.]+\s*%,?\s+(?:including|with|of\s+which)\s+(?:an?\s+)?$", re.I)
#: "Lung Diagnostics revenue ... was $24.2 million, with core organic growth of 41%": a named line's sentence.
_PART_REVENUE_LEAD = re.compile(
    r"^\W*(?:o\s+)?(?P<name>(?-i:(?!(?:Total|Net|Revenues?|Sales|Company|Consolidated|Overall|Reported|GAAP|Record|"
    r"Organic|The|Our|Its|This|In|For|During|Excluding|Including)\b)[A-Z][A-Za-z&]+(?:\s+[A-Z][A-Za-z&]+){0,2}))"
    r"\s+(?:net\s+)?(?:revenues?|sales)\b.*\b(?:with|including)\s+(?:an?\s+)?(?:core\s+)?$", re.I | re.S)
#: A "name" that is really a period or a basis: those sentences are the company's.
_NOT_A_PART = re.compile(r"\b(?:quarter|fiscal|year|first|second|third|fourth|full|half|q[1-4]|fy\d*|month|months|"
                         r"period|reported|adjusted|consolidated)\b", re.I)
#: The period named right after the figure ("8% for the fourth quarter and 7% for the full year").
_PERIOD_AFTER = re.compile(
    r"\s*(?:%|percent)?\s*(?:\(\s*\d+\s*\)\s*)?(?:for|in|during|over)?\s*(?:both\s+)?(?:the\s+)?"
    r"(?:(?:fiscal|full|first|second|third|fourth|calendar)[\s-]+)*"
    r"(?P<p>quarter|three\s+months|year|twelve\s+months)(?![\s-]*(?:over|ago|to)\b)", re.I)
#: "...16.6% compared to the prior year quarter", "...8.4 percent compared to our last fiscal year".
_COMPARED_AFTER = re.compile(
    r"\s*(?:%|percent)?\s*,?\s*(?:compared\s+(?:to|with)|versus|vs\.?|over|from)\s+(?:the\s+|our\s+)?"
    r"(?:prior|previous|last|same)[\s-]+(?:(?P<q>(?:fiscal[\s-]+)?year(?:['’]s)?[\s-]+(?:fiscal\s+)?quarter|quarter)|"
    r"(?P<y>fiscal\s+year)\b(?![\s-]*(?:quarter|period)))", re.I)
#: A second figure joined by "to" or a dash: a range, which is an outlook.
#: "increased 2.4% and 2.5%, respectively": the first figure is the first period named.
_RESPECTIVELY = re.compile(r"\s*(?:%|percent)?\s*(?:,|and|,\s*and)\s*\(?[+\-−]?\d[\d.]*\s*\)?\s*(?:%|percent)\s*,?\s*respectively", re.I)
_RANGE_AFTER = re.compile(r"\s*(?:to|-|–|—)\s*\(?[+\-−]?\d", re.I)
_TARGET_GAP = re.compile(r"\bto\s*$", re.I)
_FORWARD = re.compile(r"expect|guidance|outlook|anticipat|forecast|project|\bsees\b|"
                      r"\bestimat|\btarget|\bassum|\bindication", re.I)
#: Prose outlooks ("we now see", "we will deliver", "plans ... next year", a long-term
#: framework), read only near the figure: a table with no full stop runs on for
#: a page, and a CEO's "we see momentum" far below must not refuse its first row.
_FORWARD_NEAR = re.compile(r"\bwill\b|\b(?:we|now|still|to)\s+(?:now\s+|continue\s+to\s+)?see\b|"
                           r"\bnext\s+(?:fiscal\s+)?year\b|\bplans?\b|\bplanning\s+(?:for|to|on)\b|"
                           r"long[\s-]+term|\bframework\b", re.I)
_NEAR_BEFORE, _NEAR_AFTER = 200, 120
_FORWARD_HEADING = re.compile(r"(?:guidance|outlook)\s*:", re.I)
#: A lead-in a bullet list hangs from: "fiscal 2025 guidance remains unchanged, reflecting:".
_FORWARD_LEAD_IN = re.compile(r"\b(?:guidance|outlook)\b[^.:]{0,80}:(?=\s|$)", re.I)
#: A results heading after the lead-in: the list hangs from that instead.
_RESULTS_HEADING = re.compile(r"\bresults\b|\bhighlights\b", re.I)
_FULL_STOP = re.compile(r"(?<!\d)[.!?](?!\d)")
_LEAD_IN_SPAN = 250
#: A year named in the clause, with the quarter words that may precede it
#: ("first quarter fiscal 2027" is a result of a fiscal year named for its end).
_NAMED_YEAR = re.compile(r"(?<![\d$.,])(?:fy\s?|fiscal\s+(?:year\s+)?)?(20\d\d)(?![\d,.%]\d|\s*%)", re.I)
_QUARTER_BEFORE_YEAR = re.compile(r"(?:quarter|q[1-4]|[1-4]q|half|months)\W+(?:(?:of|the|ended|in)\s+)*$", re.I)
_QUARTER_AFTER_YEAR = re.compile(r"\W*(?:first|second|third|fourth|1st|2nd|3rd|4th)\s+(?:fiscal\s+)?quarter|\W*q[1-4]\b", re.I)
_DOWN = re.compile(r"declin|decl\s?ined|decreas|\bnegative\b|\bdown\b|\bfell\b", re.I)
_HEADER_PAREN = re.compile(r"\(\s*(?:decline|decrease)\s*\)", re.I)
#: A sentence or bullet break: a full stop that is not a decimal point, or a bullet.
_BREAK = re.compile(r"(?<!\d)[.!?](?!\d)|[;•◦▪●◾\n]")
_YEAR_WORDS = re.compile(r"full[\s-]+(?:fiscal\s+)?year|fiscal\s+year|\byear\s+ended|"
                         r"for\s+the\s+year|twelve\s+months", re.I)
#: "the fourth quarter of fiscal year 2025" is a quarter: the year word belongs to the quarter.
#: A period that is neither: a half, six or nine months, the year to date.
_OTHER_WORDS = re.compile(r"\b(?:six|nine)\s+months|\b(?:twenty[\s-]*six|thirty[\s-]*nine|26|39)\s+weeks|"
                          r"\bfirst\s+half\b|\bH1\b|\bhalf[\s-]+year|"
                          r"(?:year[\s-]+to[\s-]+date|\bytd\b)(?:\s+(?:first|second|third|fourth)\s+quarter)?", re.I)
#: "full-year guidance": a year named for an outlook is not the period of a result.
_OUTLOOK_AFTER = re.compile(r"[\s-]*(?:20\d\d\s+)?(?:guidance|outlook|expectations?|forecast|targets?)\b", re.I)
_QUARTER_WORDS = re.compile(r"quarter(?:\s+of\s+(?:the\s+)?fiscal\s+year)?|three\s+(?:and\s+(?:six|nine)\s+)?months|"
                            r"\b(?:thirteen|13)\s+weeks|\bq[1-4]\b|\b[1-4]q\b", re.I)
_SCOPE_SPAN = 300


def _clause(text: str, start: int, end: int) -> tuple[int, int]:
    """The sentence or bullet holding text[start:end]."""
    lo = 0
    for m in _BREAK.finditer(text, 0, start):
        lo = m.end()
    m = _BREAK.search(text, end)
    return lo, (m.start() if m else len(text))


def _scope(text: str, at: int, end: int | None = None) -> str:
    """The period of a figure: the one named right after it, else the one named
    last before `at` ('annual' when a year, else 'quarterly'). In a table row
    under a "Fourth Quarter  Full-Year" heading the first column is the
    quarter, so two headings side by side resolve to the earlier."""
    if end is not None and (a := _PERIOD_AFTER.match(text, end)):
        return "quarterly" if a.group("p").lower().startswith(("quarter", "three")) else "annual"
    if end is not None and (c := _COMPARED_AFTER.match(text, end)):
        return "quarterly" if c.group("q") else "annual"
    window = text[max(0, at - _SCOPE_SPAN):at]
    named = {"annual": [y for y in _YEAR_WORDS.finditer(window) if not _OUTLOOK_AFTER.match(window, y.end())],
             "quarterly": list(_QUARTER_WORDS.finditer(window)),
             "other": list(_OTHER_WORDS.finditer(window))}
    last = {k: v[-1] for k, v in named.items() if v}
    if not last:
        return "quarterly"
    if end is not None and len(last) > 1 and (_NEXT_FIGURE.match(text, end) or _RESPECTIVELY.match(text, end)):
        # A table row with a next column under two headings, or "X% and Y%, respectively":
        # the first figure is the earlier heading's.
        return min(last, key=lambda k: last[k].start())
    # Two names ending together ("quarter of fiscal year", "year-to-date second quarter"):
    # the longer one, which starts first, is the period.
    return max(last, key=lambda k: (last[k].end(), -last[k].start()))


def _part_growth(before: str) -> bool:
    pm = _PART_GROWTH_BEFORE.search(before)
    return bool(pm) and not _NOT_A_PART.search(pm.group("name"))


def _quote(text: str, lo: int, hi: int, m: re.Match) -> str:
    """The clause as the evidence for a figure, at most 400 characters and
    always holding the figure: a long sentence is cut around the match."""
    seg = text[lo:hi]
    if len(seg) > 400:
        start = max(0, min(m.start() - lo - 150, len(seg) - 400))
        seg = seg[start:start + 400]
    return " ".join(seg.split())


def _lead_in(text: str, lo: int) -> bool:
    """A forward heading or lead-in the clause hangs from, back to the previous full stop."""
    window = text[max(0, lo - _LEAD_IN_SPAN):lo]
    stops = list(_FULL_STOP.finditer(window))
    if stops:
        window = window[stops[-1].end():]
    m = None
    for m in _FORWARD_LEAD_IN.finditer(window):
        pass
    return bool(m) and not _RESULTS_HEADING.search(window[m.end():])


def _later_year(words: str, filed: date | None) -> bool:
    """A year after the filing's, other than a quarter's fiscal year: an outlook.
    A fiscal year named for its end may run one past the filing year when a
    quarter is named with it ("first quarter fiscal 2027", filed October 2026)."""
    if filed is None:
        return False
    for y in _NAMED_YEAR.finditer(words):
        year = int(y.group(1))
        if year <= filed.year:
            continue
        if year == filed.year + 1 and (_QUARTER_BEFORE_YEAR.search(words[:y.start()])
                                       or _QUARTER_AFTER_YEAR.match(words, y.end())):
            continue
        return True
    return False


def parse(text: str, filed: date | None = None) -> list[dict]:
    """Every stated organic growth figure in a release, in reading order.
    `filed` lets a year after the filing's mark a clause as an outlook."""
    out: list[dict] = []
    for m in _FIGURE.finditer(text):
        gap = m.group("gap")
        if _TARGET_GAP.search(gap) or _RANGE_AFTER.match(text, m.end()):
            continue
        if m.group("sign") and text[:m.start("sign")].rstrip()[-1:].isdigit():
            continue  # "6-8%": the top of a range
        if (_BREAKOUT.search(text[max(0, m.start() - _BREAKOUT_SPAN):m.start()])
                or _FORWARD_TABLE.search(text[max(0, m.start() - 800):m.start()])
                or _PART_AFTER.match(text, m.end())
                or _BASED_BEFORE.search(text[max(0, m.start() - 20):m.start()])
                or _WIDE_ROW.match(text, m.end())
                or (_COLUMN_HEADER.search(text[max(0, m.start() - 400):m.start()])
                    and len(re.findall(r"%", text[m.end():m.end() + 50])) >= 2)):
            continue
        lo, hi = _clause(text, m.start(), m.end())
        words = " ".join(text[lo:hi].split())
        near = text[max(lo, m.start() - _NEAR_BEFORE):min(hi, m.end() + _NEAR_AFTER)]
        if (_FORWARD.search(words) or _NOT_REVENUE.search(words)
                or ((pr := _PART_REVENUE_LEAD.search(text[lo:m.start()])) and not _NOT_A_PART.search(pr.group("name")))
                or _SEGMENT_WORDS.search(text[lo:hi]) or _SEGMENT_ONE.search(text[_clause(text, max(0, lo - 1), lo)[0]:lo])
                or _FORWARD_HEADING.search(text[max(0, lo - 200):lo])
                or _lead_in(text, lo) or _FORWARD_NEAR.search(near) or _later_year(near, filed)
                or _part_growth(text[lo:m.start()])
                or re.search(r"\bmargins?\b", text[lo:m.start()], re.I)):
            continue
        # Once segments have been introduced, a figure is the company's only when
        # it says so ("total", "consolidated", ...). "growth across all segments"
        # is a statement about the whole company and does not count as an introduction.
        if (_SEGMENT_MENTION.search(_ACROSS_SEGMENTS.sub("", text[:lo]))
                and not _COMPANY_MARKER.search(text[lo:hi])):
            continue
        value = float(m.group("num"))
        lead = _HEADER_PAREN.sub("", m.group(0)[: m.start("gap") - m.start()] + gap)
        if (m.group("open") or m.group("sign") in ("-", "−") or _DOWN.search(lead)
                or _NEGATIVE_BEFORE.search(text[max(0, m.start() - 20):m.start()])):
            value = -value
        if m.group("num") not in words:
            continue
        scope = _scope(text, m.start(), m.end())
        if scope == "other":
            continue
        out.append({"value_pct": value, "scope": scope,
                    "words": _quote(text, lo, hi, m), "at": m.start()})
    return out


def _add_months(d: date, months: int) -> date:
    m = d.month - 1 + months
    y, m = d.year + m // 12, m % 12 + 1
    last = calendar.monthrange(y, m)[1]
    # A month-end stays a month-end; a 52/53-week day (the 27th) keeps its day.
    return date(y, m, last if d.day == calendar.monthrange(d.year, d.month)[1] else min(d.day, last))


def release_period_end(scope: str, ends: list[date], filed: date) -> date | None:
    """The period a results release reports: the latest of its kind ending at
    least a week before filing, stepped on from the company's last filed
    period end (a Q4 release precedes the 10-K that files Q4)."""
    known = [e for e in ends if e < filed]
    if not known:
        return None
    step = 3 if scope == "quarterly" else 12
    end = max(known)
    while (nxt := _add_months(end, step)) <= filed - timedelta(days=7):
        end = nxt
    return end if (filed - end).days <= 120 else None


def extract(text: str, *, filed: date, quarter_ends: list[date],
            annual_ends: list[date]) -> tuple[list[dict], dict[str, int]]:
    """Dated, checked figures from one release (one per period type), and why others were refused."""
    refused = {"no_period": 0, "implausible": 0}
    rows: list[dict] = []
    taken: set[str] = set()
    for f in parse(text, filed=filed):
        if f["scope"] in taken:
            continue
        if not PLAUSIBLE[0] <= f["value_pct"] <= PLAUSIBLE[1]:
            refused["implausible"] += 1
            continue
        ends = quarter_ends if f["scope"] == "quarterly" else annual_ends
        end = release_period_end(f["scope"], ends, filed)
        if end is None:
            refused["no_period"] += 1
            continue
        taken.add(f["scope"])
        rows.append({"period_end": end.isoformat(), "period_type": f["scope"],
                     "value_pct": f["value_pct"], "words": f["words"]})
    return rows, refused


# ── Ingest ───────────────────────────────────────────────────────────────────

_RELEASES = 8


def period_ends(ch, symbols: list[str]) -> dict[str, dict[str, list[date]]]:  # pragma: no cover - db
    """Each company's filed revenue period ends, by period type, oldest first."""
    rows = ch.query(
        "SELECT symbol, period_type, groupArray(period_end) FROM ("
        " SELECT DISTINCT symbol, period_type, period_end FROM financials_std FINAL"
        " WHERE field = 'revenue' AND period_type IN ('quarterly', 'annual')"
        " AND symbol IN {s:Array(String)} ORDER BY period_end)"
        " GROUP BY symbol, period_type", parameters={"s": symbols}).result_rows
    out: dict[str, dict[str, list[date]]] = {}
    for sym, ptype, ends in rows:
        out.setdefault(sym, {})[ptype] = sorted(ends)
    return out


def ingest_filings(filings: list[dict], *, ch=None, as_of: str | None = None,
                   data_dir: str | None = None, companies: int | None = None,
                   ends: dict[str, dict[str, list[date]]] | None = None) -> int:
    """Stated organic growth from specific releases: dicts of symbol, cik,
    accession, filed. `ends` (tests) stands in for the period ends read from ClickHouse."""
    import os
    from datetime import UTC, datetime
    from pathlib import Path

    import polars as pl

    from src.ingest.company_guidance import release_text
    from src.ingest.eightk import filing_url

    as_of = as_of or datetime.now(UTC).date().isoformat()
    ts = datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="seconds")
    root = Path(data_dir or os.environ.get("DATA_DIR", "./data"))
    tickers = sorted({f["symbol"] for f in filings})
    if ends is None:
        ends = period_ends(ch, tickers) if ch is not None and tickers else {}

    rows: list[dict] = []
    refused = {"no_period": 0, "implausible": 0}
    stated: set[str] = set()
    for f in filings:
        ticker, cik = f["symbol"], int(f["cik"])
        text = release_text(cik, f["accession"], root / "bronze" / "release_text")
        if not text:
            continue
        own = ends.get(ticker, {})
        got, why = extract(text, filed=date.fromisoformat(str(f["filed"])),
                           quarter_ends=own.get("quarterly", []), annual_ends=own.get("annual", []))
        for k, v in why.items():
            refused[k] += v
        for g in got:
            stated.add(ticker)
            rows.append({"symbol": ticker, "cik": cik, "accession": f["accession"],
                         "filed": str(f["filed"]), **g,
                         "url": filing_url(str(cik), f["accession"]), "ingested_at": ts})

    out = root / "silver" / "organic_growth_stated" / f"dt={as_of}"
    out.mkdir(parents=True, exist_ok=True)
    schema = {c: pl.Utf8 for c in SILVER_COLUMNS}
    schema.update({"cik": pl.Int64, "value_pct": pl.Float64})
    pl.DataFrame(rows, schema=schema).write_parquet(out / "data.parquet")
    of = companies if companies is not None else len(tickers)
    print(f"[organic-growth] {len(rows)} figure(s) from {len(stated)} of {of} companies; "
          f"refused: {refused}", flush=True)
    return len(rows)


def ingest(symbols: dict[str, int] | None = None, *, ch=None, as_of: str | None = None,
           data_dir: str | None = None, limit: int = _RELEASES) -> int:  # pragma: no cover - network
    """Stated organic growth from each company's recent releases (the same
    filings `company_guidance` reads; their text is already cached in bronze)."""
    from src.ingest import company_guidance

    if symbols is None:
        from src.ingest.symbols import fetch_symbols

        symbols = {r["ticker"].upper(): int(r["cik"])
                   for r in fetch_symbols() if r.get("ticker") and r.get("cik")}
    filings: list[dict] = []
    skipped: list[str] = []
    for ticker, cik in sorted(symbols.items()):
        try:
            found, _ = company_guidance.releases(cik, limit)
        except Exception:  # noqa: BLE001 - one company must not stop the run
            skipped.append(ticker)
            continue
        filings += [{"symbol": ticker, "cik": cik, **f} for f in found]
    if skipped:
        print(f"[organic-growth] {len(skipped)} of {len(symbols)} companies skipped "
              f"(submissions unreadable): {', '.join(skipped[:20])}", flush=True)
    return ingest_filings(filings, ch=ch, as_of=as_of, data_dir=data_dir, companies=len(symbols))


if __name__ == "__main__":  # pragma: no cover - operator entry point
    import argparse

    from src.cli import _ch_client
    from src.ingest.symbols import fetch_symbols

    ap = argparse.ArgumentParser()
    ap.add_argument("symbols", nargs="*")
    ap.add_argument("--as-of")
    a = ap.parse_args()
    every = {r["ticker"].upper(): int(r["cik"]) for r in fetch_symbols()
             if r.get("ticker") and r.get("cik")}
    wanted = {s.upper() for s in a.symbols}
    print(ingest({k: v for k, v in every.items() if not wanted or k in wanted},
                 ch=_ch_client(), as_of=a.as_of))
