"""ADS ratio: how many ordinary shares one US-traded depositary share carries.

A foreign issuer reports its share count and earnings per *ordinary* share, but
what trades in New York is often a depositary share bundling several of them —
TSMC's ADS is five common shares, Banco de Chile's two hundred. Price × shares
on those figures overstates market cap by the ratio, and price / EPS inflates
P/E by the same factor: Banco de Chile read a P/E in the thousands.

The ratio is not XBRL-tagged (TSMC's `dei:Security12bTitle` is just "Common
Shares"), but every 20-F states it in prose — on the cover's Section 12(b) table,
in Item 12.D, or in a footnote to the ownership table — worded a dozen ways:

    "American Depositary Shares, each representing 200 shares"
    "American Depositary Shares representing two ordinary shares"
    "each ADS represents five (5) common shares"
    "Each American Depositary Share representing ten shares of ... Common Stock"
    "ADSs, each representing one-half of one ordinary share"

As with the narrative ingest, a miss is silence, never a guess: a filing that
talks about depositary shares without a parseable ratio produces no row, and
readers treat a missing ratio as 1 (the price and the share count describe the
same security) — the same answer they gave before this table existed.

A filing that never mentions depositary shares at all is a direct listing
(Bitdeer's Class A ordinary shares, Canadian 40-F filers) and gets ratio 1,
basis "direct", so coverage can be audited.

CLI:  python -m src.ingest.adr_ratio TSM BCH SHEL
"""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

from src.ingest import sec
from src.ingest.base import BaseScraper
from src.ingest.company_narrative import strip_html

SILVER_COLUMNS = ("symbol", "cik", "ratio", "basis", "evidence", "accession",
                  "filed", "fetched_at")

#: Periodic reports whose cover page lists the registered securities, the ADS
#: among them. Not only a foreign private issuer's 20-F or 40-F: a foreign
#: company can lose that status and file 10-Ks and 10-Qs while its ADS stays
#: listed. DBV Technologies did, and reading only 20-Fs kept its 2020 ratio of
#: one-half an ordinary share per ADS against a current five — a $10bn market
#: cap for a company worth about one.
PERIODIC_FORMS = ("20-F", "40-F", "10-K", "10-Q")


def latest_report(recent: dict) -> int | None:
    """Index of the newest periodic report in a submissions `recent` block
    (which runs newest first), or None when there is none."""
    return next((i for i, f in enumerate(recent.get("form", [])) if f in PERIODIC_FORMS), None)

#: US exchanges. A ratio describes the listed depositary share; an OTC line for
#: the same company (TSMWF) trades the ordinary share itself.
LISTED_EXCHANGES = frozenset({"NYSE", "Nasdaq", "NYSE American", "NYSE Arca", "CBOE", "BATS"})

_UNITS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19, "twenty": 20, "twenty-five": 25, "thirty": 30, "forty": 40,
    "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
    "one hundred": 100, "a hundred": 100, "two hundred": 200, "one thousand": 1000,
    "a thousand": 1000,
}
#: "twenty-five Series A Shares" (Televisa's CPO).
for _tens, _t in (("twenty", 20), ("thirty", 30), ("forty", 40), ("fifty", 50)):
    for _one in ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine"):
        _UNITS[f"{_tens}-{_one}"] = _t + _UNITS[_one]
_FRACTIONS = {
    "one-half": 0.5, "one half": 0.5, "a half": 0.5, "one-third": 1 / 3,
    "one-quarter": 0.25, "one-fourth": 0.25, "one-fifth": 0.2, "one-tenth": 0.1,
    "one-twentieth": 0.05, "one-fiftieth": 0.02, "one-hundredth": 0.01,
}
#: "five-ninths of one share" (SK Telecom): a numerator word and a denominator
#: ordinal. Composed rather than listed, so any such pair parses.
_ORDINALS = {"halves": 2, "thirds": 3, "quarters": 4, "fourths": 4, "fifths": 5,
             "sixths": 6, "sevenths": 7, "eighths": 8, "ninths": 9, "tenths": 10}
for _num in ("two", "three", "four", "five", "six", "seven", "eight", "nine"):
    for _den, _d in _ORDINALS.items():
        if _UNITS[_num] < _d:
            _FRACTIONS[f"{_num}-{_den}"] = _UNITS[_num] / _d
_WORDS = sorted({*_UNITS, *_FRACTIONS}, key=len, reverse=True)
_NUM = (r"(?P<num>\d[\d,]*(?:\.\d+)?|\d+\s*/\s*\d+|"
        + "|".join(re.escape(w) for w in _WORDS) + r")\b")

_ANCHOR = (r"(?:(?:American|Global)\s+Depositary\s+(?:Shares?|Receipts?)|ADSs?|ADRs?|GDSs?"
           r"|depositary\s+shares?)")
_VERB = r"(?:represent(?:s|ing|ed)?|evidenc(?:es|ing)|equal(?:s|ing)?(?:\s+to)?)"
#: What sits between the count and "share(s)": "ordinary", "fully paid Class A",
#: "(5) common", "of the registrant's". Bounded so the match cannot wander.
_BETWEEN = r"(?:\s*\(\s*[\d.,/]+\s*\))?(?:\s+of\s+(?:one|an?))?(?:\s+[\w’'.-]+){0,5}?"

_FORWARD = re.compile(
    rf"{_ANCHOR}[^.;]{{0,80}}?\b{_VERB}\s+(?:the\s+right\s+to\s+receive\s+)?"
    rf"(?:an?\s+aggregate\s+of\s+)?{_NUM}{_BETWEEN}\s+shares?\b",
    re.I)
_REVERSE = re.compile(
    rf"{_NUM}{_BETWEEN}\s+shares?\s+(?:per|for\s+each|for\s+every)\s+"
    r"(?:one\s+)?(?:ADS|ADR|American\s+Depositary\s+Share)\b",
    re.I)
#: A depositary share over an intermediate instrument rather than shares:
#: Coca-Cola FEMSA's ADS is "10 units", Televisa's GDS "five Ordinary
#: Participation Certificates ... (“CPOs”)". The instrument's own definition
#: ("Units, each consisting of 3 Series B shares and 5 Series L shares") is then
#: looked up and its share counts summed; without one, nothing is read.
_TO_UNIT = re.compile(
    rf"{_ANCHOR}[^.;]{{0,80}}?\b{_VERB}\s+{_NUM}\s+(?P<unit>(?:[A-Z][\w-]*\s+){{0,3}}?"
    r"(?:units?|CPOs?|Certificates?))\b(?:\s*\([^()]{0,80}\))?(?:\s*\(\W*(?P<alias>[A-Z]{2,6})s?\W*\))?",
    re.I)
_HOLDS = (r"(?:each\s+)?(?:consisting\s+of|comprised\s+of|composed\s+of|representing|represented\s+by"
          r"|each\s+of\s+which\s+(?:is|was)\s+represented\s+by)")
_SERIES_SHARES = re.compile(rf"{_NUM}(?:\s+[\w“”\"'’.-]+){{0,3}}?\s+shares?\b", re.I)


def _unit_heads(unit: str, alias: str | None) -> str:
    heads = [re.escape(unit.split()[-1].rstrip("sS"))]
    if alias:
        heads.append(re.escape(alias.rstrip("sS")))  # "CPOs" is defined as "CPO s, each ..."
    return "|".join(heads)


def _unit_shares(text: str, unit: str, alias: str | None) -> float | None:
    """Shares in one intermediate unit, from its definition in `text`."""
    pat = re.compile(rf"\b(?:{_unit_heads(unit, alias)})\s?s?\b,?\s*{_HOLDS}\s+", re.I)
    for d in pat.finditer(text):
        total, pos, n = 0.0, d.end(), 0
        while (m := _SERIES_SHARES.match(text, pos)) and (v := _value(m.group("num"))):
            total, n, pos = total + v, n + 1, m.end()
            nxt = re.match(r"(?:,\s*(?:no|without)\s+par\s+value)?\s*(?:,\s*(?:and\s+)?|and\s+)", text[pos:], re.I)
            if not nxt:
                break
            pos += nxt.end()
        if n:
            return total
    return None


_OUTSTANDING = re.compile(r"number\s+of\s+outstanding\s+shares", re.I)


def unit_basis(text: str) -> tuple[float, float | None] | None:
    """(units per depositary share, units outstanding per the cover) for an
    ADS over units, or None. The count is None when the cover states it in
    shares only."""
    text = _clean(text)
    lo, hi = _cover_span(text)
    m = next(_TO_UNIT.finditer(text[lo:hi]), None)
    k = _value(m.group("num")) if m else None
    if not k:
        return None
    o = _OUTSTANDING.search(text)
    if not o:
        return k, None
    para = text[o.end():o.end() + 2000].split("Indicate by check mark")[0]
    counts = re.findall(rf"(\d[\d,]{{6,}})\s+(?:[A-Z][\w-]{{0,3}}\s+)?(?:{_unit_heads(m.group('unit'), m.group('alias'))})"
                        r"\s?s?\b", para, re.I)
    total = sum(float(c.replace(",", "")) for c in counts)
    return k, (total or None)


def settle(ratio: float, basis: tuple[float, float | None] | None, filed: float | None) -> float:
    """The ratio on the basis the company's own share count is filed in.

    A ratio divides the filed count, so it must count what that count counts:
    FEMSA files its capital and its earnings per share in units (3.43bn), and
    against them its ADS is 10 units, not the 50 shares inside them. A filed
    count within 2% of the cover's units outstanding is a count of units."""
    if basis and basis[1] and filed and abs(filed / basis[1] - 1) <= 0.02:
        return float(basis[0])
    return ratio


#: Depositary instruments over debt are not the listed equity. Preferred shares
#: stay in: Itaú's and Petrobras's listed ADSs are preferred-share ADSs.
_EXCLUDE = re.compile(r"warrant|\bnotes?\b|debenture", re.I)
#: "Global Depositary" only over shares or receipts: Credicorp's 20-F speaks
#: of Peru's Global Depositary Notes, which are debt.
_GLOBAL = r"Global\s+Depositary\s+(?:Shares?|Receipts?)"
_MENTIONS_DEPOSITARY = re.compile(rf"\b[AG]DSs?\b|American\s+Depositary|{_GLOBAL}", re.I)
#: Whether a filing speaks of a depositary programme at all. "ADS"
#: counts only in capitals: the case-insensitive match above also hits "ads",
#: and MercadoLibre, Wix, Fiverr and Taboola — advertising businesses listed
#: directly — read as unparsed ADRs.
_NAMES_DEPOSITARY = re.compile(rf"(?i:American\s+Depositary|{_GLOBAL})|\b[AG]DSs?\b")
#: A filing that says it has no depositary shares: Item 12.D answered "Not
#: applicable" (Bitdeer), or a programme ended in favour of a direct listing
#: (AstraZeneca, 2026).
_NO_ADS = re.compile(
    r"(?:American\s+Depositary\s+Shares?|ADSs?)\s*[.:\u2013\u2014-]?\s*(?:Not\s+applicable|None\b)"
    # "The Company does not have any outstanding American Depositary Shares"
    # (Radware), "...securities registered as American Depositary Receipts".
    r"|do(?:es)?\s+not\s+have\s+(?:any\s+)?(?:outstanding\s+|securities\s+registered\s+as\s+)?"
    r"American\s+Depositary"
    # A programme that has ended: "ICON plc's American Depositary Receipt
    # ("ADR") program was terminated" (2013), "prior to termination of the
    # depositary agreement" (Yidi), "removal of the ADS program" (Boqii).
    r"|(?:AD[RS]\W*\)?|Receipts?|Shares?)\s+program(?:me)?\s+was\s+terminated"
    r"|prior\s+to\s+(?:the\s+)?termination\s+of\s+the\s+depositary\s+agreement"
    r"|removal\s+of\s+the\s+AD[SR]\s+program"
    r"|terminat\w*\s+(?:its|the|our)\s+(?:American\s+Depositary\s+(?:Receipts?|Shares?)|ADRs?|ADSs?)"
    r"(?:\s*\(\W*AD[RS]\W*\))?\s+(?:programme|program|facility)",
    re.I)

#: The cover page is where the ratio of the listed security is stated as of
#: today; later text can describe a ratio the depositary has since changed. The
#: cover is found by its Section 12(b) table, not by position: Turkcell's sits
#: 158,000 characters in, behind a long preamble. Without one, the opening
#: stretch stands in for it.
_COVER_CHARS = 25_000
_SECTION_12B = re.compile(r"Section\s+12\s*\(\s*b\s*\)", re.I)
_COVER_SPAN = 4_000
#: The old side of a ratio change — "changed the ADS ratio from one ADS
#: representing one ordinary share to one ADS representing two" (Himax).
_RATIO_FROM = re.compile(r"\bfrom\s+(?:one|an?|each)?\s*$", re.I)
_HISTORICAL = re.compile(r"[^.;]{0,120}?\b(?:before|prior\s+to)\s+the\b", re.I)


def _cover_span(text: str) -> tuple[int, int]:
    m = _SECTION_12B.search(text)
    return (m.start(), m.start() + _COVER_SPAN) if m else (0, _COVER_CHARS)


def _value(token: str) -> float | None:
    t = re.sub(r"\s+", " ", token.strip().lower())
    if t in _FRACTIONS:
        return _FRACTIONS[t]
    if t in _UNITS:
        return float(_UNITS[t])
    if "/" in t:
        a, b = (s.strip() for s in t.split("/", 1))
        return float(a) / float(b) if a.isdigit() and b.isdigit() and int(b) else None
    try:
        return float(t.replace(",", ""))
    except ValueError:
        return None


#: A ratio is always stated within a sentence or two of the word it describes,
#: so the patterns are run over windows around each mention rather than over the
#: whole filing. On a 20-F of several million characters, scanning everywhere
#: cost minutes per document; the windows cover the same text in seconds.
_WINDOW_BACK, _WINDOW_FWD = 200, 400
#: Largest ratio believed outside the cover page, and on it.
_MAX_BODY_RATIO = 5000
_MAX_COVER_RATIO = 1_000_000


def candidates(text: str) -> list[tuple[float, int, str]]:
    """Every stated ratio: (ordinary shares per ADS, position, snippet)."""
    out: dict[int, tuple[float, int, str]] = {}
    for mention in _MENTIONS_DEPOSITARY.finditer(text):
        lo = max(0, mention.start() - _WINDOW_BACK)
        window = text[lo:mention.end() + _WINDOW_FWD]
        for pat in (_FORWARD, _REVERSE):
            for m in pat.finditer(window):
                start = lo + m.start()
                if start in out or _EXCLUDE.search(m.group(0)):
                    continue
                if _RATIO_FROM.search(text[max(0, start - 20):start]):
                    continue
                # A ratio that held until a change: "each represented 150 Class A
                # ordinary shares before the mandatory exchange of the ADSs"
                # (Boqii, whose programme ended in 2025).
                if _HISTORICAL.match(text, lo + m.end()):
                    continue
                v = _value(m.group("num"))
                # A depositary bundles between a hundredth and a few thousand
                # shares; beyond that the match usually caught a count, not a
                # ratio. Penny-share programmes are the exception — DXF's ADS
                # is 60,000 shares, Azul's 500,000 — so larger values are kept
                # here and `extract_ratio` accepts them from the cover only,
                # where a count of shares sold is never stated.
                if v is None or not 0.001 <= v <= _MAX_COVER_RATIO:
                    continue
                out[start] = (v, start, m.group(0)[:240])
        for m in _TO_UNIT.finditer(window):
            start = lo + m.start()
            if start in out or _EXCLUDE.search(m.group(0)):
                continue
            k, per = _value(m.group("num")), _unit_shares(text, m.group("unit"), m.group("alias"))
            if k and per and 0.001 <= k * per <= _MAX_COVER_RATIO:
                out[start] = (k * per, start, m.group(0)[:240])
    return sorted(out.values(), key=lambda c: c[1])


_INVISIBLE = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff]")
_NUMBER_WORD = (r"(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen"
                r"|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty"
                r"|seventy|eighty|ninety|hundred|thousand|and)")
#: "thirty-five (35) Ordinary Shares", "ten thousand (10,000) Ordinary Shares":
#: the figure in brackets is the number the words spell, and the only one of
#: the two a parser can read without a grammar of English numerals.
_WORDS_THEN_DIGITS = re.compile(
    rf"\b{_NUMBER_WORD}(?:[\s-]+{_NUMBER_WORD})*\s*\(\s*(\d[\d,]*(?:\.\d+)?)\s*\)", re.I)


def _clean(text: str) -> str:
    """Zero-width characters out (they split "Shares" from "Not applicable" in
    typeset covers), and spelled-out numbers with a bracketed figure reduced to
    the figure."""
    text = _INVISIBLE.sub("", text).replace("\u00a0", " ")
    return _WORDS_THEN_DIGITS.sub(lambda m: m.group(1), text)


def extract_ratio(text: str) -> tuple[float, str, str] | None:
    """(ratio, basis, evidence) from a 20-F's stripped text, or None.

    basis: "cover" when the cover page states it, "text" when only the body
    does (the most-stated value wins, and must be stated more often than any
    rival), "direct" when the filing never mentions depositary shares.
    """
    text = _clean(text)
    found = candidates(text)
    if not found:
        if not _NAMES_DEPOSITARY.search(text):
            return 1.0, "direct", ""
        if m := _NO_ADS.search(text):
            return 1.0, "direct", m.group(0)[:240]
        return None
    lo, hi = _cover_span(text)
    cover = [c for c in found if lo <= c[1] < hi]
    found = [c for c in found if lo <= c[1] < hi or c[0] <= _MAX_BODY_RATIO]
    if not found:
        return None
    if cover:
        v, _, snippet = cover[0]
        return v, "cover", snippet
    counts = Counter(round(c[0], 6) for c in found)
    (best, n), *rest = counts.most_common()
    if rest and rest[0][1] == n:
        return None  # two ratios stated equally often: ambiguous, stay silent
    snippet = next(c[2] for c in found if round(c[0], 6) == best)
    return best, "text", snippet


def listed_tickers(profile: dict) -> list[str]:
    """Tickers of a submissions document that trade on a US exchange."""
    tickers = profile.get("tickers") or []
    exchanges = profile.get("exchanges") or []
    return [t.upper() for t, x in zip(tickers, exchanges) if t and x in LISTED_EXCHANGES]


#: EDGAR codes a foreign country as a letter and a digit (F3 Chile, E9 Cayman,
#: X0 United Kingdom); US states and territories are two letters.
_FOREIGN_CODE = re.compile(r"^[A-Z]\d$")


def is_foreign(profile: dict) -> bool:
    """Foreign-located or foreign-incorporated. `isForeignLocation` alone misses
    most of them — EDGAR leaves it null or 0 for Banco de Chile, Toyota and BP."""
    addrs = profile.get("addresses") or {}
    codes = [profile.get("stateOfIncorporation")]
    for a in addrs.values():
        if (a or {}).get("isForeignLocation"):
            return True
        codes.append((a or {}).get("stateOrCountry"))
    return any(c and _FOREIGN_CODE.match(c.strip().upper()) for c in codes)


def _write(path: Path, text: str) -> None:
    """Atomic: an interrupted run must not leave a truncated file that the
    resume check would then treat as done."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


class AdrRatioScraper(BaseScraper):
    source = "sec"
    dataset = "adr_ratios"

    def __init__(self, filers: dict[int, list[str]], data_dir=None) -> None:
        super().__init__(data_dir)
        #: {cik: [listed tickers]}
        self.filers = filers
        self.fetch_errors = 0

    def fetch(self, date: str, workers: int | None = None) -> Path:
        """One submissions read per filer, plus its 20-F for a foreign issuer.

        A 20-F runs to megabytes, so reads are spread across a thread pool; the
        SEC budget is enforced by `sec._throttle` whatever the pool size.
        """
        import os
        from concurrent.futures import ThreadPoolExecutor

        bdir = self.bronze_dir(date)
        bdir.mkdir(parents=True, exist_ok=True)
        todo = [(c, t) for c, t in sorted(self.filers.items())
                if not (bdir / f"{c}.txt").exists()]   # idempotent: a re-run resumes
        n = workers or int(os.environ.get("ADR_WORKERS", "6"))
        with ThreadPoolExecutor(max_workers=max(1, n)) as pool:
            ok = list(pool.map(lambda ct: self._fetch_one(bdir, *ct), todo))
        self.fetch_errors = ok.count(False)
        return bdir

    @staticmethod
    def _fetch_one(bdir: Path, cik: int, tickers: list[str]) -> bool:
        out = bdir / f"{cik}.txt"
        try:
            r = sec.submissions(str(cik), max_age_hours=sec.SAME_RUN_HOURS).get("filings", {}).get("recent", {})
            idx = latest_report(r)
            if idx is None:
                _write(out, "")  # no periodic report: nothing to read
                return True
            accession, doc = r["accessionNumber"][idx], r["primaryDocument"][idx]
            raw = sec.get_text(sec.doc_url(str(cik), accession, doc))
        except Exception:  # noqa: BLE001 - one company must not stop the run
            return False
        _write(out, f"{','.join(tickers)}\t{accession}\t{r['filingDate'][idx]}\n{strip_html(raw)}")
        return True

    def parse(self, bronze_dir: Path, filed_counts: dict[str, float] | None = None) -> object:
        """`filed_counts` ({symbol: the share count its valuation is struck
        on}) settles a ratio over units on the basis that count is in."""
        from datetime import UTC, datetime

        import polars as pl

        ts = datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="seconds")
        rows = []
        self.unparsed: list[str] = []
        for f in sorted(bronze_dir.glob("*.txt")):
            head, _, body = f.read_text(encoding="utf-8").partition("\n")
            parts = head.split("\t")
            if len(parts) != 3:
                continue
            tickers, accession, filed = parts
            got = extract_ratio(body)
            if got is None:
                self.unparsed.append(tickers)
                continue
            ratio, basis, evidence = got
            units = unit_basis(body) if basis != "direct" else None
            for t in filter(None, tickers.split(",")):
                rows.append({"symbol": t, "cik": int(f.stem),
                             "ratio": settle(ratio, units, (filed_counts or {}).get(t)), "basis": basis,
                             "evidence": evidence, "accession": accession, "filed": filed,
                             "fetched_at": ts})
        schema = {"symbol": pl.Utf8, "cik": pl.Int64, "ratio": pl.Float64, "basis": pl.Utf8,
                  "evidence": pl.Utf8, "accession": pl.Utf8, "filed": pl.Utf8,
                  "fetched_at": pl.Utf8}
        return pl.DataFrame(rows, schema=schema) if rows else pl.DataFrame(schema=schema)


def foreign_filers(data_dir: str | None = None) -> dict[int, list[str]]:
    """{cik: listed tickers} for foreign-located filers, from each company's newest
    profile bronze (the submissions documents the profile ingest already fetched).

    Across the folders, not the newest alone: the nightly run writes a folder
    of the day's few new symbols, and the Sunday job that read only that found
    1 foreign filer on 13 December 2026 against 1,868 the week after."""
    import json
    import os

    root = Path(data_dir or os.environ.get("DATA_DIR", "./data")) / "bronze" / "sec" / "company_profiles"
    parts = sorted(p for p in root.glob("dt=*") if p.is_dir())
    if not parts:
        return {}
    out: dict[int, list[str]] = {}
    newest = {f.name: f for p in parts for f in p.glob("*.json")}
    for f in newest.values():
        try:
            prof = json.loads(f.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if not is_foreign(prof) or not prof.get("cik"):
            continue
        tickers = listed_tickers(prof)
        if tickers:
            out[int(prof["cik"])] = tickers
    return out


#: The count market value is struck on (executors._SH): the larger of the
#: latest diluted count and the latest cover count.
FILED_COUNTS_SQL = (
    "SELECT symbol, greatest(argMaxIf(value, period_end, field = 'shares_diluted'), "
    "argMaxIf(value, period_end, field = 'shares_outstanding')) "
    "FROM financials_std WHERE field IN ('shares_diluted', 'shares_outstanding') "
    "AND period_end >= today() - 800 GROUP BY symbol")


def _filed_counts() -> dict[str, float]:  # pragma: no cover - db
    """{symbol: filed share count}, or {} when ClickHouse is unreachable (a
    ratio over units then stays on shares, as before)."""
    try:
        from src.cli import _ch_client
        return {s: float(v) for s, v in _ch_client().query(FILED_COUNTS_SQL).result_rows if v}
    except Exception as exc:  # noqa: BLE001 - the ratios stand without it
        print(f"[adr] filed share counts unavailable: {str(exc)[:120]}", flush=True)
        return {}


def ingest_adr_ratios(filers: dict[int, list[str]] | None = None, as_of: str | None = None,
                      data_dir: str | None = None) -> int:  # pragma: no cover - network
    from datetime import UTC, datetime

    as_of = as_of or datetime.now(UTC).date().isoformat()
    filers = foreign_filers(data_dir) if filers is None else filers
    scraper = AdrRatioScraper(filers, data_dir=data_dir)
    df = scraper.parse(scraper.fetch(as_of), filed_counts=_filed_counts())
    scraper.write_silver(df, as_of)
    if scraper.unparsed:
        print(f"[adr] {len(scraper.unparsed)} filer(s) mention depositary shares without a "
              f"parseable ratio: {', '.join(scraper.unparsed[:20])}", flush=True)
    return len(df)


if __name__ == "__main__":  # pragma: no cover - operator entry point
    import sys

    wanted = {s.upper() for s in sys.argv[1:]}
    all_filers = foreign_filers()
    picked = {c: t for c, t in all_filers.items() if not wanted or wanted & set(t)}
    print(f"filers: {len(picked)}")
    print(f"rows -> silver: {ingest_adr_ratios(picked)}")
