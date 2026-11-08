"""Fourth-quarter figures from earnings releases (8-K Item 2.02, EX-99.1).

A 10-K reports the fiscal year and, for most filers, no separate fourth
quarter. ServiceNow's companyfacts carries a 364-day 2025 revenue figure and
nothing covering October to December, so every trailing-twelve sum built from
its quarters skips one and reaches back into the prior year.

The quarter was still filed — just not as XBRL. The earnings release attached
to the 8-K ServiceNow filed on 2026-01-28 states "Total revenues of $3,568
million in Q4 2025" and prints a Three Months Ended / Year Ended income
statement. This module ingests that filed figure. It does not compute one.

Press-release tables are untagged HTML, so parsing is where accuracy can go
quietly wrong: a GAAP and a non-GAAP table side by side, columns in a different
order, figures in thousands rather than millions. Nothing is accepted on the
strength of the parse alone. A value is written only when BOTH gates pass:

1. The same row's "Year Ended" figure reconciles to the 10-K's XBRL annual
   value. That proves the row, the column order and the scale in one test —
   the right number in the wrong column, or in thousands, does not reconcile.
2. The filed Q1 + Q2 + Q3 plus the release's Q4 equals the filed year, within
   the rounding of a table printed in millions. The identity VALIDATES a filed
   number here; it never supplies one.

Anything ambiguous or unreconciled is skipped and counted, not guessed. The raw
exhibit is kept in bronze so a parser fix can be replayed without refetching.

CLI:  python -m src.ingest.earnings_release --symbols NOW,AVGO --years 3
"""
from __future__ import annotations

import argparse
import os
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from html import unescape
from html.parser import HTMLParser
from pathlib import Path

from src.ingest import sec

#: Registry fields recovered this way. Flows only: a balance sheet already
#: reports its year-end instant in the 10-K, so there is no gap to fill.
FIELD_LABELS: dict[str, re.Pattern] = {
    # A bare "Total" is included because REIT income statements list revenue
    # components under a "Revenue:" heading and total them on an unlabelled line
    # — AvalonBay prints "Total 767,856 ... 3,040,725" and the words "total
    # revenue" appear nowhere in the filing. It is safe only because the gates
    # judge the number: a total of anything else (expenses, assets) does not
    # equal the 10-K's annual revenue AND complete the filed quarters to it.
    "revenue": re.compile(
        r"^(total\s+)?(net\s+)?(revenues?|sales)(,\s*net)?$|^total\s+net\s+(revenues?|sales)$"
        r"|^(total\s+)?net\s+operating\s+revenues?$"   # Coca-Cola
        r"|^total$"),
    "operating_income": re.compile(
        r"^(total\s+)?(operating\s+income|income\s+from\s+operations)(\s*\(loss\))?$"
        r"|^(operating\s+)?(income|loss)\s*\((loss|income)\)\s+from\s+operations$"
        r"|^operating\s+(income\s*)?\(loss\)(\s+income)?$"),
    # The registry's `net_income` is XBRL NetIncomeLoss — net income attributable
    # to the PARENT — so the release line that matches it is usually spelled out:
    # "Net income attributable to shareowners of The Coca-Cola Company", "Net
    # income/(loss) attributable to Pfizer Inc. common shareholders". A pattern
    # accepting only a bare "Net income" refused every one of those, and net
    # income was the most-rejected field of the whole universe run.
    #
    # Minority-interest lines are excluded explicitly ("attributable to
    # noncontrolling interests", "before allocation to noncontrolling"): they are
    # the other half of the same split, and the gates would refuse them anyway,
    # but there is no reason to offer them.
    "net_income": re.compile(
        r"^net\s+(income|earnings)(\s*(/\s*)?\(\s*loss\s*\))?"
        r"(\s+attributable\s+to\s+(?!.*non-?controlling).+)?$"
        r"|^net\s+\(loss\)\s+(income|earnings)$|^net\s+loss$"),
}

#: How long after a fiscal year end the earnings 8-K is looked for.
RELEASE_WINDOW_DAYS = 100
#: Exhibits read per filing. Two covers press release + financial statements.
_MAX_EXHIBITS = 2
SCALES = (1.0, 1_000.0, 1_000_000.0)


# --------------------------------------------------------------------------- parsing

class _Tables(HTMLParser):
    """Collect every <table> as rows of cell text."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[list[list[str]]] = []
        self._rows: list[list[str]] | None = None
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self._depth = 0

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._depth += 1
            if self._depth == 1:
                self._rows = []
        elif tag == "tr" and self._rows is not None:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(re.sub(r"\s+", " ", "".join(self._cell)).strip())
            self._cell = None
        elif tag == "tr" and self._row is not None and self._rows is not None:
            if any(c for c in self._row):
                self._rows.append(self._row)
            self._row = None
        elif tag == "table":
            if self._depth == 1 and self._rows is not None:
                self.tables.append(self._rows)
                self._rows = None
            self._depth = max(0, self._depth - 1)

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def parse_tables(html_text: str) -> list[list[list[str]]]:
    p = _Tables()
    p.feed(unescape(html_text))
    return p.tables


_NUM = re.compile(r"^\(?-?\$?\s*\(?(\d[\d,]*(?:\.\d+)?)\)?%?$")
_MINUS = re.compile("[−–—]")


def parse_number(cell: str) -> float | None:
    """A printed financial figure, or None. Parentheses or a leading minus
    (hyphen, en dash or "−") mean negative; a dash alone is no figure."""
    s = _MINUS.sub("-", cell).replace("$", "").replace(" ", "").strip()
    if not s.strip("-") or s.endswith("%"):
        return None
    m = _NUM.match(s)
    if not m:
        return None
    v = float(m.group(1).replace(",", ""))
    return -v if "(" in s or s.startswith("-") else v


def _label(row: list[str]) -> str:
    txt = next((c for c in row if c and parse_number(c) is None and c not in {"$", ")"}), "")
    txt = re.sub(r"\(\d\)|\*+|:$", "", txt.lower()).strip()
    return re.sub(r"\s+", " ", txt)


def _numbers(row: list[str]) -> list[float]:
    out: list[float] = []
    for c in row:
        v = parse_number(c)
        if v is not None:
            out.append(v)
    return out


#: How releases head a quarter column and a year column. "Three months ended"
#: is only one convention: Broadcom prints "Fiscal Quarter Ended / Fiscal Year
#: Ended", retailers and chipmakers "13 Weeks Ended / 52 Weeks Ended". The
#: reconciliation gates judge the numbers; these only decide which tables to read.
_QUARTER_COLUMN = re.compile(
    r"three\s+months\s+ended|quarters?\s+ended|(thirteen|13|fourteen|14)[\s-]+weeks\s+ended"
    r"|fourth[\s-]+quarter|\bq[1-4]\b|\b[1-4]q\d{2}\b")
_YEAR_COLUMN = re.compile(
    r"year\s+ended|twelve\s+months\s+ended|(fifty[\s-]+(two|three)|52|53)[\s-]+weeks\s+ended"
    r"|full[\s-]+year")

_MONTHS = ("january february march april may june july august september "
           "october november december").split()


def _names_period_end(header_text: str, fy_end: str) -> bool:
    """Whether a table's header names this fiscal year end.

    Month-and-day and the year are checked separately, not as one string.
    Releases routinely split them across header rows — "Three Months Ended
    December 31," above a row of "2025 | 2024" — and a literal "December 31,
    2025" match refused NVIDIA, Meta, Marvell, CoreWeave and DoorDash, every one
    of which reconciles to a single unambiguous figure. The month may be spelled
    out or abbreviated; spacing and punctuation are ignored.
    """
    d = date.fromisoformat(fy_end)
    flat = re.sub(r"[^a-z0-9]", "", header_text.lower())
    year = str(d.year)
    # Banks label quarters "4Q25": the two-digit year and the quarter together.
    if f"4q{year[2:]}" in flat or f"q4{year[2:]}" in flat:
        return True
    if year not in flat:
        return False
    month = _MONTHS[d.month - 1]
    if f"{month}{d.day}" in flat or f"{month[:3]}{d.day}" in flat:
        return True
    # REITs and others label the column by fiscal quarter instead of by date —
    # AvalonBay heads its columns "Q4 2025 | Q4 2024 | Q3 2025 | Full Year 2025"
    # and never prints the period end. Naming the fourth quarter and the year is
    # the same claim about which period the column covers.
    return "q4" in flat or "fourthquarter" in flat


#: Header rows inspected for column and date labels. Coca-Cola puts the title,
#: the unit line and "Three Months Ended" on separate rows before any date.
_HEADER_ROWS = 6


def candidates(tables: list[list[list[str]]], field_name: str,
               fy_end: str | None = None) -> list[tuple[float, float]]:
    """Every (quarter, year) pairing of the figures printed for `field_name`.

    No column layout is assumed. ServiceNow prints quarter, prior quarter, year,
    prior year in one table; Netflix three quarters then two years, in thousands;
    Coca-Cola prints the three-month and the twelve-month statements as SEPARATE
    tables, so no single table holds both. Pairings are therefore offered within
    a table that prints both, and across a quarter-only table and a year-only
    table from the same filing. Either way every candidate is a printed number,
    and the reconciliation gates decide which pairing, if any, is real.

    A table must name the fiscal year end in its header when `fy_end` is given.
    """
    pattern = FIELD_LABELS[field_name]
    both: list[tuple[float, float]] = []
    q_only: list[float] = []
    y_only: list[float] = []
    for t in tables:
        header = " ".join(" ".join(r) for r in t[:_HEADER_ROWS])
        flat = header.lower()
        has_q, has_y = bool(_QUARTER_COLUMN.search(flat)), bool(_YEAR_COLUMN.search(flat))
        if not (has_q or has_y):
            continue
        if fy_end and not _names_period_end(header, fy_end):
            continue
        for row in t:
            if not pattern.match(_label(row)):
                continue
            n = _numbers(row)
            if has_q and has_y:
                if len(n) >= 2:
                    both.extend((n[i], n[j]) for i in range(len(n))
                                for j in range(len(n)) if i != j)
            elif has_q:
                q_only.extend(n)
            else:
                y_only.extend(n)
    return both + [(q, y) for q in q_only for y in y_only]


# ----------------------------------------------------------------------- reconciliation

@dataclass
class Gap:
    """One fiscal year missing its filed fourth quarter, for one field."""
    symbol: str
    cik: int
    field: str
    fy_end: str
    fy: int
    annual: float
    q123: float


@dataclass
class Outcome:
    accepted: list[dict] = field(default_factory=list)
    rejected: dict[str, int] = field(default_factory=dict)

    def reject(self, why: str) -> None:
        self.rejected[why] = self.rejected.get(why, 0) + 1


def _tolerance(scale: float, annual: float) -> float:
    """Gate 1: the printed year against the 10-K's XBRL annual.

    Loose enough to survive a figure rounded to the table's unit and the odd
    reclassification between a January release and the 10-K that follows it.
    This gate only has to identify the right row, column and scale.
    """
    return max(2.5 * scale, 0.0005 * abs(annual))


def _identity_tolerance(scale: float, annual: float) -> float:
    """Gate 2: filed Q1-Q3 plus this figure against the filed year.

    Tight, because this is an exact accounting identity — but not tighter than
    rounding. FOUR figures carry it, not one: the three XBRL quarters are rounded
    to the filer's unit just as the printed quarter is, each by up to half a
    unit. At 0.6 of a unit Pfizer was refused — its release prints -1,648 against
    an identity of -1,647, the gap entirely rounding. Loose tolerance here does not merely admit
    error, it destroys the gate's power to discriminate: AvalonBay's Q3 and Q4
    revenues are 0.14% apart, so at 0.05% both satisfied the sum and the pair was
    thrown out as ambiguous. At rounding precision only the true quarter fits.
    """
    return max(2.0 * scale, 1e-6 * abs(annual))


def reconcile(pairs: list[tuple[float, float]], gap: Gap) -> tuple[float, float] | None:
    """The single (Q4 value, scale) both gates accept, or None.

    Returns None — rather than the first match — when two different Q4 values
    both reconcile, because that means the table is ambiguous and choosing one
    would be a guess.
    """
    accepted: set[tuple[float, float]] = set()
    for q, y in pairs:
        for scale in SCALES:
            if abs(y * scale - gap.annual) > _tolerance(scale, gap.annual):
                continue                              # gate 1: the year column
            if abs(gap.q123 + q * scale - gap.annual) > _identity_tolerance(scale, gap.annual):
                continue                              # gate 2: the quarters sum
            accepted.add((round(q * scale, 2), scale))
    values = {v for v, _ in accepted}
    if len(values) != 1:
        return None
    return next(iter(accepted))


# ----------------------------------------------------------------------------- gaps

def find_gaps(ch, symbols: list[str] | None, years: int) -> list[Gap]:
    """Fiscal years with a filed annual and filed Q1-Q3 but no filed Q4."""
    since = (date.today() - timedelta(days=365 * years + 120)).isoformat()
    where = "AND symbol IN %(syms)s" if symbols else ""
    rows = ch.query(
        f"""
        SELECT symbol, cik, field, toString(period_end), period_type, fy, value
        FROM financials_std FINAL
        WHERE field IN %(fields)s AND period_end >= %(since)s {where}
        """,
        parameters={"fields": list(FIELD_LABELS), "since": since,
                    "syms": symbols or []},
    ).result_rows
    by: dict[tuple, dict] = {}
    for sym, cik, fld, end, ptype, fy, value in rows:
        g = by.setdefault((sym, cik, fld), {"annual": {}, "quarterly": {}})
        g.setdefault(ptype, {})[end] = (value, fy)

    gaps: list[Gap] = []
    for (sym, cik, fld), g in by.items():
        quarters = g.get("quarterly", {})
        for end, (annual, fy) in g.get("annual", {}).items():
            if end in quarters:
                continue
            e = date.fromisoformat(end)
            within = [v for q, (v, _) in quarters.items()
                      if e - timedelta(days=365) < date.fromisoformat(q) < e]
            if len(within) == 3:
                gaps.append(Gap(sym, int(cik), fld, end, int(fy or e.year),
                                float(annual), float(sum(within))))
    return gaps


# -------------------------------------------------------------------------- network

def _release_filing(cik: int, fy_end: str, cache: dict | None = None) -> dict | None:
    """The earliest Item 2.02 8-K filed within the window after `fy_end`.

    `cache` holds each filer's submissions index for the run: it covers every
    fiscal year at once, and refetching it per year roughly doubled the requests
    of a universe run against SEC's rate limit.
    """
    if cache is not None and cik in cache:
        subs = cache[cik]
    else:
        subs = sec.submissions(str(cik))
        if cache is not None:
            cache[cik] = subs
    r = subs.get("filings", {}).get("recent", {})
    end = date.fromisoformat(fy_end)
    best = None
    for i, form in enumerate(r.get("form", [])):
        if form not in ("8-K", "8-K/A"):
            continue
        if "2.02" not in (r.get("items") or [""] * (i + 1))[i]:
            continue
        filed = date.fromisoformat(r["filingDate"][i])
        if not (end < filed <= end + timedelta(days=RELEASE_WINDOW_DAYS)):
            continue
        if best is None or filed < best["filed"]:
            best = {"filed": filed, "accession": r["accessionNumber"][i]}
    return best


_ROW = re.compile(r"<tr[^>]*>(.*?)</tr>", re.I | re.S)
_CELL = re.compile(r"<td[^>]*>(.*?)</td>", re.I | re.S)
_HREF = re.compile(r'href="([^"]+)"', re.I)


def exhibit_hrefs(index_html: str) -> list[str]:
    """Every EX-99.x document in a filing index, in order.

    The income statement is not always in EX-99.1. AvalonBay's EX-99.1 is a
    supplemental package of FFO and NOI tables with no revenue total in it at
    all; the statement is in EX-99.2.
    """
    out: list[str] = []
    for row in _ROW.findall(index_html):
        cells = [re.sub(r"<[^>]+>", "", c).strip().upper() for c in _CELL.findall(row)]
        if not any(c.startswith("EX-99") for c in cells):
            continue
        m = _HREF.search(row)
        if not m:
            continue
        href = re.sub(r"^/ix\?doc=", "", m.group(1))
        out.append(href if href.startswith("http") else f"https://www.sec.gov{href}")
    return out


def exhibit_href(index_html: str) -> str | None:
    """The EX-99.1 document link from a filing index page, or None.

    Matched one ROW at a time. A single pattern spanning the whole table matched
    lazily from the first row's link to the first "EX-99.1" anywhere below it —
    so it returned the 8-K cover's inline-XBRL viewer, every figure parsed from
    that page failed reconciliation, and 185 of 185 basket gaps were rejected.
    The gates did their job; the lookup handed them the wrong document.
    """
    for row in _ROW.findall(index_html):
        cells = [re.sub(r"<[^>]+>", "", c).strip() for c in _CELL.findall(row)]
        if not any(c.upper() == "EX-99.1" for c in cells):
            continue
        m = _HREF.search(row)
        if not m:
            return None
        href = m.group(1)
        # The index links through the inline-XBRL viewer for some documents.
        href = re.sub(r"^/ix\?doc=", "", href)
        return href if href.startswith("http") else f"https://www.sec.gov{href}"
    return None


def _exhibit_urls(cik: int, accession: str) -> list[str]:
    nodash = accession.replace("-", "")
    return exhibit_hrefs(sec.get_text(
        f"https://www.sec.gov/Archives/edgar/data/{cik}/{nodash}/{accession}-index.htm"))


# ----------------------------------------------------------------------------- run

def run(ch, symbols: list[str] | None, years: int, data_dir: str | Path,
        as_of: str, on_flush=None, flush_every: int = 500) -> Outcome:
    """Fill fourth-quarter gaps. `on_flush(rows)` persists accepted rows in
    chunks, so a universe run that dies partway keeps everything accepted up to
    that point instead of holding it all in memory until the end."""
    gaps = find_gaps(ch, symbols, years)
    outcome = Outcome()
    root = Path(data_dir)
    bronze = root / "bronze" / "edgar" / "earnings_release" / f"dt={as_of}"
    bronze.mkdir(parents=True, exist_ok=True)

    by_year: dict[tuple[int, str], list[Gap]] = {}
    for g in gaps:
        by_year.setdefault((g.cik, g.fy_end), []).append(g)

    subs_cache: dict = {}
    pending: list[dict] = []
    total = len(by_year)
    for done, ((cik, fy_end), year_gaps) in enumerate(by_year.items(), start=1):
        if done % 250 == 0 or done == total:
            print(f"[earnings_release] {done:,}/{total:,} filer-years  "
                  f"accepted {len(outcome.accepted):,}  "
                  f"rejected {sum(outcome.rejected.values()):,}", flush=True)
        if on_flush and len(pending) and done % flush_every == 0:
            on_flush(pending); pending = []
        try:
            filing = _release_filing(cik, fy_end, subs_cache)
        except Exception:  # noqa: BLE001 - one filer's lookup must not stop the run
            outcome.reject("submissions lookup failed"); continue
        if not filing:
            for _ in year_gaps:
                outcome.reject("no earnings 8-K in window")
            continue
        # Every EX-99 exhibit of the filing, cached one file each. The first is
        # usually the press release; the statement itself may be in a later one.
        cached = sorted(bronze.glob(f"{cik}-{filing['accession']}*.htm"))
        try:
            if not cached:
                urls = _exhibit_urls(cik, filing["accession"])
                if not urls:
                    for _ in year_gaps:
                        outcome.reject("no EX-99 exhibit")
                    continue
                for n, url in enumerate(urls[:_MAX_EXHIBITS], start=1):
                    path = bronze / f"{cik}-{filing['accession']}-{n}.htm"
                    path.write_text(sec.get_text(url))
                    cached.append(path)
        except Exception:  # noqa: BLE001
            outcome.reject("exhibit fetch failed"); continue

        tables = []
        for path in cached:
            tables += parse_tables(path.read_text(errors="ignore"))
        for g in year_gaps:
            got = reconcile(candidates(tables, g.field, g.fy_end), g)
            if got is None:
                outcome.reject(f"{g.field}: not reconciled")
                continue
            value, _scale = got
            row = {
                "cik": g.cik, "symbol": g.symbol, "field": g.field,
                "statement": "income", "period_end": g.fy_end,
                "period_type": "quarterly", "fy": g.fy, "fp": "Q4",
                "filed": filing["filed"].isoformat(), "value": value,
                # The accession, not a specific exhibit: the tables of every
                # EX-99 in the filing are read together, so which one carried
                # the figure is not known here. Claiming EX-99.1 was wrong for
                # AvalonBay, whose statement is in EX-99.2.
                "tag": f"8-K:{filing['accession']}", "tag_rank": 0,
            }
            outcome.accepted.append(row)
            pending.append(row)
        # the submissions index is only needed while this filer's years run
        if len(subs_cache) > 64:
            subs_cache.clear()
    if on_flush and pending:
        on_flush(pending)
    return outcome


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", default="")
    ap.add_argument("--years", type=int, default=3)
    args = ap.parse_args()

    import polars as pl
    from src.cli import _ch_client
    from src.load import clickhouse

    ch = _ch_client()
    as_of = date.today().isoformat()
    data_dir = os.environ.get("DATA_DIR", "./data")
    syms = [s.strip().upper() for s in args.symbols.split(",") if s.strip()] or None
    part = f"{as_of}-earnings"
    outdir = Path(data_dir) / "silver" / "financials_std" / f"dt={part}"
    outdir.mkdir(parents=True, exist_ok=True)
    from datetime import datetime
    run_id = datetime.now().strftime("%H%M%S")
    chunks = {"n": 0}

    def flush(rows: list[dict]) -> None:
        # One file per chunk per run, never overwritten: runs are cumulative in
        # ClickHouse (each fills gaps, so the next finds only what is left) and
        # silver must accumulate identically, or a rebuild from silver loses rows.
        chunks["n"] += 1
        pl.DataFrame(rows).write_parquet(
            outdir / f"part-earnings-{run_id}-{chunks['n']:04d}.parquet")
        # Reloads every file in the partition; identical keys collapse.
        clickhouse.load(ch, "financials_std", part)
        print(f"[earnings_release] flushed {len(rows):,} rows (chunk {chunks['n']})", flush=True)

    out = run(ch, syms, args.years, data_dir, as_of, on_flush=flush)

    print(f"[earnings_release] accepted {len(out.accepted)}", flush=True)
    for why, n in sorted(out.rejected.items(), key=lambda x: -x[1]):
        print(f"[earnings_release]   rejected {n:>5}  {why}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
