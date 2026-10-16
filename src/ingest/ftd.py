"""SEC fails-to-deliver files — an authoritative, free CUSIP↔ticker map.

There is no free CUSIP↔ticker feed, which is why 13F holdings were being
resolved by matching issuer names. That does not work: a fund family files every
one of its products under one abbreviated name ("ISHARES TR" covers 339 distinct
CUSIPs), so name-matching hands them all whichever company shares the name, and
an issuer with CUSIP variants (Apple files under three) is unresolvable in the
other direction. Measured against our own 13F universe, name-matching resolves
~24% of CUSIPs and did so wrongly 42% of the time before it was tightened.

The SEC publishes the missing join for free. Twice a month it releases every
security with an open fails-to-deliver balance in NSCC's CNS system, as
`SETTLEMENT DATE|CUSIP|SYMBOL|QUANTITY|DESCRIPTION|PRICE`. Two half-month files
resolve ~72% of our CUSIPs, exactly — `464287200` is IVV, not Suncor. Public
domain, so it is redistributable like the rest of the EDGAR-derived lake.

Coverage is a side effect of trading activity rather than a register: a security
with no settlement fails in a period simply is not listed, so breadth grows by
ingesting more periods rather than by asking for more of one. Since Sept 2008
the files carry every security with any fails balance at all, which is most of
what anyone holds.

CLI:  python -m src.ingest.ftd 2026-08   # ingest both halves of a month
"""
from __future__ import annotations

import io
import os
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from src.ingest.base import BaseScraper

BASE = "https://www.sec.gov/files/data/fails-deliver-data"

#: Canonical silver columns.
COLUMNS = ("settlement_date", "cusip", "symbol", "quantity", "description", "price")


def file_names(month: str) -> list[str]:
    """The two half-month file stems for a `YYYY-MM` month, first half first."""
    ym = month.replace("-", "")[:6]
    return [f"cnsfails{ym}a", f"cnsfails{ym}b"]


def parse_pipe_file(text: str) -> list[dict]:
    """Parse one pipe-delimited FTD file into canonical rows.

    Tolerant by design: these are operational files, and a malformed line at the
    tail (the footer, a truncated record) must not cost the ~30k good rows above
    it. A row without both a 9-character CUSIP and a symbol carries no mapping
    and is dropped.
    """
    rows: list[dict] = []
    for line in text.splitlines():
        parts = line.split("|")
        if len(parts) < 5:
            continue
        settlement, cusip, symbol = parts[0].strip(), parts[1].strip(), parts[2].strip()
        if len(cusip) != 9 or not symbol or not settlement.isdigit() or len(settlement) != 8:
            continue  # header row, footer, or an incomplete record
        rows.append({
            "settlement_date": f"{settlement[:4]}-{settlement[4:6]}-{settlement[6:]}",
            "cusip": cusip,
            "symbol": symbol.upper(),
            "quantity": _int(parts[3]),
            "description": parts[4].strip()[:64],
            "price": _float(parts[5]) if len(parts) > 5 else None,
        })
    return rows


def _int(v: str) -> int:
    try:
        return int(v.strip() or 0)
    except ValueError:
        return 0


def _float(v: str) -> float | None:
    try:
        return float(v.strip())
    except ValueError:
        return None  # the files use "." for an unavailable price


def cusip_symbol_map(rows: list[dict]) -> dict[str, str]:
    """CUSIP → its most recent ticker.

    Tickers are reassigned and companies re-ticker, so a CUSIP can carry more
    than one symbol across a history. The newest settlement date wins, which is
    the symbol a holding should display today.
    """
    latest: dict[str, tuple[str, str]] = {}
    for r in rows:
        cusip, seen = r["cusip"], r["settlement_date"]
        prev = latest.get(cusip)
        if prev is None or seen >= prev[0]:
            latest[cusip] = (seen, r["symbol"])
    return {cusip: symbol for cusip, (_, symbol) in latest.items()}


def map_rows(rows: list[dict]) -> list[dict]:
    """Mapping rows shaped for `pg.upsert_cusip_map`.

    `confidence` is 0.99 rather than 1.0: the pairing is the SEC's own and is not
    a guess, but the file states which ticker a CUSIP traded under during one
    period, which is a fact about that period and not a permanent identity.
    """
    by_cusip = {r["cusip"]: r for r in rows}
    return [
        {"cusip": cusip, "ticker": symbol,
         "issuer": by_cusip[cusip]["description"],
         "source": "sec_ftd", "confidence": 0.99}
        for cusip, symbol in cusip_symbol_map(rows).items()
    ]


def align_tickers(rows: list[dict], master: set[str]) -> list[dict]:
    """Spell each ticker as the symbols master does. Pure.

    The fails-to-deliver file writes a class suffix without a separator —
    BRKB, BFB, LENB, HEIA — while every other table keys on BRK-B, BF-B,
    LEN-B, HEI-A. Mapped as filed, Berkshire's 13F holdings sat under BRKB and
    never met its share count, so it had no institutional ownership at all;
    30 such tickers, nearly all the second class of a dual-class company. A
    ticker the master lacks is respelled when exactly one master ticker is it
    with its separator restored.
    """
    squeezed: dict[str, list[str]] = {}
    for t in master:
        squeezed.setdefault(t.replace("-", "").replace(".", ""), []).append(t)
    out = []
    for r in rows:
        t = r["ticker"]
        if t not in master and len(squeezed.get(t, [])) == 1:
            r = {**r, "ticker": squeezed[t][0]}
        out.append(r)
    return out


INDEX_URL = "https://www.sec.gov/data-research/sec-markets-data/fails-deliver-data"


def archive_period(stem: str) -> str | None:
    """The first month an archive covers, as `YYYY-MM`, or `None` if unrecognised.

    Two naming schemes. Since July 2009 the SEC publishes half-months,
    `cnsfails200907a` (an occasional re-issue gains a `_2` suffix). Before
    that, the FOIA releases are quarterly, `cnsp_sec_fails_2004q3`, one zip
    holding a text file per month.
    """
    import re

    m = re.fullmatch(r"cnsfails(\d{4})(\d{2})[ab](?:_\d+)?", stem)
    if m:
        return f"{m.group(1)}-{m.group(2)}"
    m = re.fullmatch(r"cnsp_sec_fails_(\d{4})q([1-4])", stem)
    if m:
        return f"{m.group(1)}-{(int(m.group(2)) - 1) * 3 + 1:02d}"
    return None


def archive_paths(index_html: str, before: str | None = None) -> list[str]:
    """Every archive the SEC lists, oldest first, optionally only those before a month.

    Read from the index page rather than generated from the calendar: the
    pre-2009 archives live under a different directory and naming scheme,
    and the occasional re-issued half-month exists only under its new name.
    Any folder under /files/: Feb-Apr 2020 sit in /files/node/add/
    data_distribution/ and May 2026 in /files/data/other/, and read from one
    folder those months were missing.
    """
    import re

    out = []
    for path in dict.fromkeys(re.findall(r'href="(/files/[^"]+\.zip)"', index_html)):
        period = archive_period(path.rsplit("/", 1)[1][:-4])
        if period and (before is None or period < before):
            out.append((period, path))
    return [p for _, p in sorted(out)]


def paths_for_months(index_html: str, months: list[str]) -> list[str]:
    """The index's archive paths for the given YYYY-MM months, oldest first."""
    want = set(months)
    return [p for p in archive_paths(index_html)
            if archive_period(p.rsplit("/", 1)[1][:-4]) in want]


def ingest_ftd_months(months: list[str], data_dir: str | None = None) -> int:  # pragma: no cover - network
    """Backfill specific months from wherever the index lists them, as
    `backfill-` silver partitions (a dated name would make load:all re-load it)."""
    from datetime import UTC, datetime

    ua = os.environ.get("SEC_USER_AGENT", "findata/0.1 (contact: dev@example.com)")
    with urllib.request.urlopen(urllib.request.Request(INDEX_URL, headers={"User-Agent": ua}),
                                timeout=60) as resp:
        paths = paths_for_months(resp.read().decode("utf-8", "replace"), months)
    as_of = f"{datetime.now(UTC).date().isoformat()}-backfill-months"
    scraper = FtdScraper([], data_dir=data_dir, paths=paths)
    df = scraper.parse(scraper.fetch(as_of))
    scraper.write_silver(df, as_of)
    print(f"  {len(paths)} archives: {len(df):,} rows")
    return len(df)


class FtdScraper(BaseScraper):
    source = "sec"
    dataset = "ftd"

    def __init__(self, months: list[str], data_dir=None, paths: list[str] | None = None) -> None:
        super().__init__(data_dir)
        self.months = months
        #: Archive paths on sec.gov, for a backfill; overrides `months`.
        self.paths = paths or []

    def fetch(self, date: str) -> Path:
        bdir = self.bronze_dir(date)
        bdir.mkdir(parents=True, exist_ok=True)
        for path in self.paths:
            target = bdir / f"{path.rsplit('/', 1)[1][:-4]}.txt"
            if target.exists():
                continue
            payload = _download(f"https://www.sec.gov{path}")
            if payload is not None:
                target.write_text(payload, encoding="utf-8")
        for month in self.months:
            for stem in file_names(month):
                target = bdir / f"{stem}.txt"
                if target.exists():
                    continue  # bronze is immutable; a re-run re-reads it
                payload = _download(f"{BASE}/{stem}.zip")
                if payload is None:
                    # The current half-month is published mid-way through the
                    # next one, so a 404 here is a calendar fact, not a failure.
                    continue
                target.write_text(payload, encoding="utf-8")
        return bdir

    def parse(self, bronze_dir: Path) -> object:
        import polars as pl

        rows: list[dict] = []
        for f in sorted(bronze_dir.glob("*.txt")):
            rows += parse_pipe_file(f.read_text(encoding="utf-8"))
        return pl.DataFrame(rows, schema={
            "settlement_date": pl.Utf8, "cusip": pl.Utf8, "symbol": pl.Utf8,
            "quantity": pl.Int64, "description": pl.Utf8, "price": pl.Float64,
        })


def _download(url: str) -> str | None:
    """Fetch and unzip one FTD archive; `None` when it is not published yet."""
    ua = os.environ.get("SEC_USER_AGENT", "findata/0.1 (contact: dev@example.com)")
    req = urllib.request.Request(url, headers={"User-Agent": ua})
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            blob = resp.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        # One member per half-month archive, one per month in the quarterly
        # pre-2009 ones — joined, since the parser reads line by line and skips
        # each member's header. latin-1 because issuer names carry stray bytes
        # that are not valid UTF-8 and must not fail the whole file.
        return "\n".join(z.read(n).decode("latin-1") for n in sorted(z.namelist()))


def recent_months(count: int, today=None) -> list[str]:
    """The `count` most recent `YYYY-MM` months, newest first."""
    from datetime import UTC, datetime

    today = today or datetime.now(UTC).date()
    out, y, m = [], today.year, today.month
    for _ in range(count):
        out.append(f"{y:04d}-{m:02d}")
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return out


def ingest_ftd(months: list[str] | None = None, as_of: str | None = None,
               data_dir: str | None = None) -> int:  # pragma: no cover - network
    """Ingest FTD months to silver and return the row count."""
    from datetime import UTC, datetime

    as_of = as_of or datetime.now(UTC).date().isoformat()
    months = months or recent_months(2)
    # The index first: the SEC files some months outside the usual folder
    # (May 2026 sat in /files/data/other/ and was missed). A month the index
    # does not list yet is tried under its usual name.
    paths: list[str] = []
    try:
        ua = os.environ.get("SEC_USER_AGENT", "findata/0.1 (contact: dev@example.com)")
        with urllib.request.urlopen(urllib.request.Request(INDEX_URL, headers={"User-Agent": ua}),
                                    timeout=60) as resp:
            paths = paths_for_months(resp.read().decode("utf-8", "replace"), months)
    except (urllib.error.URLError, TimeoutError):
        paths = []
    listed = {archive_period(p.rsplit("/", 1)[1][:-4]) for p in paths}
    scraper = FtdScraper([m for m in months if m not in listed], data_dir=data_dir, paths=paths)
    df = scraper.parse(scraper.fetch(as_of))
    scraper.write_silver(df, as_of)
    return len(df)


def backfill_ftd(before: str | None = None, data_dir: str | None = None,
                 batch: int = 12) -> int:  # pragma: no cover - network
    """Ingest every archive the SEC lists before `before` (YYYY-MM).

    The fails files go back to 2004, and every year of them is another year of
    public-domain closes. Written in batches so a failure halfway costs one
    batch, and bronze is immutable so a re-run skips what it already has.
    Older tickers cannot displace current ones in the CUSIP map: the map keeps
    the newest settlement date per CUSIP.
    """
    from datetime import UTC, datetime

    ua = os.environ.get("SEC_USER_AGENT", "findata/0.1 (contact: dev@example.com)")
    with urllib.request.urlopen(urllib.request.Request(INDEX_URL, headers={"User-Agent": ua}),
                                timeout=60) as resp:
        paths = archive_paths(resp.read().decode("utf-8", "replace"), before)
    total = 0
    for i in range(0, len(paths), batch):
        chunk = paths[i:i + batch]
        as_of = f"{datetime.now(UTC).date().isoformat()}-backfill-{i // batch:03d}"
        scraper = FtdScraper([], data_dir=data_dir, paths=chunk)
        df = scraper.parse(scraper.fetch(as_of))
        scraper.write_silver(df, as_of)
        total += len(df)
        print(f"  {chunk[0].rsplit('/', 1)[1]} … {chunk[-1].rsplit('/', 1)[1]}: {len(df):,} rows")
    return total


if __name__ == "__main__":  # pragma: no cover - operator entry point
    import sys

    if sys.argv[1:2] == ["months"]:
        # python -m src.ingest.ftd months 2020-02 2020-03  — those months, from the index
        print(f"rows -> silver: {ingest_ftd_months(sys.argv[2:])}")
        raise SystemExit
    if sys.argv[1:2] == ["backfill"]:
        # python -m src.ingest.ftd backfill 2017-09  — every archive before that month
        print(f"rows -> silver: {backfill_ftd(sys.argv[2] if len(sys.argv) > 2 else None)}")
        raise SystemExit
    months = sys.argv[1:] or recent_months(2)
    print(f"ingesting FTD months: {months}")
    print(f"rows -> silver: {ingest_ftd(months)}")
