"""13F holdings from SEC's quarterly bulk data sets.

`thirteenf.py` crawls filers one at a time from the EDGAR daily index, which is
right for keeping current but cannot build a universe: it had reached 342 of the
~5,000 managers who file, and the three largest holders of nearly every US
equity — Vanguard, BlackRock, State Street — were not among them. An ownership
percentage computed from that sample reported Apple at 5.6% against a true ~62%.

The SEC publishes the whole thing instead: one ZIP per three-month filing window
holding every 13F-HR submitted in it, flattened to TSV. ~95 MB compressed, ~400 MB
of INFOTABLE, and it is the same public-domain data — just complete.

Three details the flattened form gets wrong if taken naively:

- **The manager's CIK is in SUBMISSION.tsv.** The accession number's prefix is
  whoever *transmitted* the filing, which for most managers is a service bureau,
  so deriving a holder from it attributes positions to the filing agent.
- **A position is spread over several INFOTABLE rows**, split by investment
  discretion and by other managers. They must be summed; see `thirteenf.
  consolidate_positions` for the same problem on the per-filer path.
- **Not every row is a share position.** `PUTCALL` marks options and
  `SSHPRNAMTTYPE` distinguishes shares (SH) from principal amounts (PRN); both
  belong to a different question than "how many shares does this manager hold".

CLI:  python -m src.ingest.thirteenf_bulk 2026Q1
"""
from __future__ import annotations

import os
import urllib.error
import urllib.request
from pathlib import Path

from src.ingest.base import BaseScraper

BASE = "https://www.sec.gov/files/structureddata/data/form-13f-data-sets"

#: A fiscal quarter's filings arrive in the three months after it ends (13F-HR is
#: due 45 days out), and SEC names each ZIP for that filing window.
_WINDOWS = {
    1: ("mar", "31may", 0),
    2: ("jun", "31aug", 0),
    3: ("sep", "30nov", 0),
    4: ("dec", "28feb", 1),  # the Q4 window runs into the next year
}

_MONTHS = {"JAN": "01", "FEB": "02", "MAR": "03", "APR": "04", "MAY": "05", "JUN": "06",
           "JUL": "07", "AUG": "08", "SEP": "09", "OCT": "10", "NOV": "11", "DEC": "12"}


def window_name(year: int, quarter: int) -> str:
    """The ZIP filename for a fiscal quarter's filing window."""
    if quarter not in _WINDOWS:
        raise ValueError(f"quarter must be 1-4, got {quarter}")
    start_month, end, year_carry = _WINDOWS[quarter]
    return f"01{start_month}{year}-{end}{year + year_carry}_form13f.zip"


def parse_sec_date(value: str) -> str:
    """`31-MAR-2026` → `2026-03-31`. Empty for anything unrecognised."""
    parts = (value or "").strip().upper().split("-")
    if len(parts) != 3 or parts[1] not in _MONTHS:
        return ""
    day, month, year = parts
    if not (day.isdigit() and year.isdigit() and len(year) == 4):
        return ""
    return f"{year}-{_MONTHS[month]}-{int(day):02d}"


def recent_quarters(count: int, today=None) -> list[tuple[int, int]]:
    """The `count` most recently *published* windows, newest first.

    A window is only published after it closes, so the quarter that just ended
    is not available yet — starting from the one before it avoids asking for a
    file the SEC has not written.
    """
    from datetime import UTC, datetime

    today = today or datetime.now(UTC).date()
    q = (today.month - 1) // 3 + 1
    year = today.year
    # step back one: the current quarter's window is still open
    q -= 1
    if q == 0:
        year, q = year - 1, 4
    out = []
    for _ in range(count):
        out.append((year, q))
        q -= 1
        if q == 0:
            year, q = year - 1, 4
    return out


def holdings_frame(submission, coverpage, infotable, cusip_map: dict[str, str]):
    """Join the three tables into `institutional_holdings` silver rows. Pure.

    Takes and returns polars frames so the 400 MB INFOTABLE is never realised as
    Python objects.
    """
    import polars as pl

    subs = (
        submission
        .filter(pl.col("SUBMISSIONTYPE").str.starts_with("13F-HR"))
        .select(
            pl.col("ACCESSION_NUMBER").alias("accession"),
            pl.col("CIK").cast(pl.Int64).alias("holder_cik"),
            pl.col("FILING_DATE").map_elements(parse_sec_date, return_dtype=pl.Utf8).alias("filed"),
            pl.col("PERIODOFREPORT")
              .map_elements(parse_sec_date, return_dtype=pl.Utf8).alias("period_end"),
        )
        .filter((pl.col("period_end") != "") & (pl.col("filed") != ""))
    )
    names = coverpage.select(
        pl.col("ACCESSION_NUMBER").alias("accession"),
        pl.col("FILINGMANAGER_NAME").alias("holder_name"),
    ).unique(subset=["accession"])

    holdings = (
        infotable
        # An option position and a principal amount are both real, and neither is
        # a share count; summing them into one would misstate every holding.
        .filter(
            (pl.col("PUTCALL").fill_null("").str.strip_chars() == "")
            & (pl.col("SSHPRNAMTTYPE").fill_null("").str.strip_chars() == "SH")
        )
        .select(
            pl.col("ACCESSION_NUMBER").alias("accession"),
            pl.col("CUSIP").str.strip_chars().alias("cusip"),
            pl.col("NAMEOFISSUER").alias("issuer"),
            pl.col("VALUE").cast(pl.Float64, strict=False).alias("value"),
            pl.col("SSHPRNAMT").cast(pl.Float64, strict=False).alias("shares"),
        )
        .filter((pl.col("cusip").str.len_chars() == 9) & (pl.col("shares") > 0))
    )

    joined = holdings.join(subs, on="accession", how="inner").join(
        names, on="accession", how="left")

    return (
        joined
        # One row per manager per security per quarter: the discretion split is
        # an artefact of the form, not of the position.
        .group_by(["holder_cik", "cusip", "period_end", "filed"])
        .agg(
            pl.col("holder_name").first(),
            pl.col("issuer").first(),
            pl.col("shares").sum(),
            pl.col("value").sum(),
        )
        .with_columns(
            pl.col("cusip").replace_strict(cusip_map, default="").alias("symbol"),
            pl.col("holder_name").fill_null(""),
        )
        .select(["holder_cik", "holder_name", "symbol", "cusip", "issuer",
                 "period_end", "shares", "value", "filed"])
    )


class ThirteenFBulkScraper(BaseScraper):
    source = "sec"
    dataset = "institutional_holdings"

    def __init__(self, quarters: list[tuple[int, int]], cusip_map: dict[str, str] | None = None,
                 data_dir=None) -> None:
        super().__init__(data_dir)
        self.quarters = quarters
        self.cusip_map = cusip_map or {}

    def bronze_dir(self, date: str) -> Path:
        # Kept apart from the per-filer crawl's bronze: same dataset, different
        # lineage, and one must not overwrite the other.
        return self.data_dir / "bronze" / self.source / "13f_bulk" / f"dt={date}"

    def fetch(self, date: str) -> Path:
        bdir = self.bronze_dir(date)
        bdir.mkdir(parents=True, exist_ok=True)
        for year, quarter in self.quarters:
            name = window_name(year, quarter)
            target = bdir / name
            if target.exists():
                continue  # bronze is immutable; a re-run re-reads it
            blob = _download(f"{BASE}/{name}")
            if blob is None:
                continue  # window not published yet
            target.write_bytes(blob)
        return bdir

    def parse(self, bronze_dir: Path) -> object:
        import zipfile

        import polars as pl

        frames = []
        for zpath in sorted(bronze_dir.glob("*_form13f.zip")):
            with zipfile.ZipFile(zpath) as z:
                # Some windows put the TSVs at the archive root, others inside a
                # directory named after the window. Match on the trailing name
                # rather than assuming either shape.
                members = {Path(n).name.upper(): n for n in z.namelist()}

                def _tsv(member: str, columns: list[str], z=z, members=members,
                         label=zpath.name):
                    name = members.get(member.upper())
                    if name is None:
                        raise KeyError(f"{member} missing from {label}")
                    with z.open(name) as fh:
                        return pl.read_csv(fh, separator="\t", columns=columns,
                                           schema_overrides={c: pl.Utf8 for c in columns},
                                           quote_char=None, truncate_ragged_lines=True)

                frames.append(holdings_frame(
                    _tsv("SUBMISSION.tsv",
                         ["ACCESSION_NUMBER", "FILING_DATE", "SUBMISSIONTYPE", "CIK",
                          "PERIODOFREPORT"]),
                    _tsv("COVERPAGE.tsv", ["ACCESSION_NUMBER", "FILINGMANAGER_NAME"]),
                    _tsv("INFOTABLE.tsv",
                         ["ACCESSION_NUMBER", "NAMEOFISSUER", "CUSIP", "VALUE",
                          "SSHPRNAMT", "SSHPRNAMTTYPE", "PUTCALL"]),
                    self.cusip_map,
                ))
        if not frames:
            return pl.DataFrame(schema=_SILVER_SCHEMA())
        return pl.concat(frames)


def _SILVER_SCHEMA():
    import polars as pl

    return {"holder_cik": pl.Int64, "holder_name": pl.Utf8, "symbol": pl.Utf8,
            "cusip": pl.Utf8, "issuer": pl.Utf8, "period_end": pl.Utf8,
            "shares": pl.Float64, "value": pl.Float64, "filed": pl.Utf8}


def _download(url: str) -> bytes | None:
    ua = os.environ.get("SEC_USER_AGENT", "findata/0.1 (contact: dev@example.com)")
    req = urllib.request.Request(url, headers={"User-Agent": ua})
    try:
        with urllib.request.urlopen(req, timeout=900) as resp:
            return resp.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None  # the window has not been published yet
        raise


def ingest_bulk_13f(quarters=None, cusip_map=None, as_of=None,
                    data_dir=None) -> int:  # pragma: no cover - network + GBs
    from datetime import UTC, datetime

    as_of = as_of or datetime.now(UTC).date().isoformat()
    quarters = quarters or recent_quarters(4)
    scraper = ThirteenFBulkScraper(quarters, cusip_map=cusip_map, data_dir=data_dir)
    df = scraper.parse(scraper.fetch(as_of))
    scraper.write_silver(df, as_of)
    return len(df)


if __name__ == "__main__":  # pragma: no cover - operator entry point
    import sys

    from src.db import pg

    args = sys.argv[1:]
    quarters = [(int(a[:4]), int(a[-1])) for a in args] if args else recent_quarters(4)
    with pg.connect() as conn:
        cmap = pg.cusip_map(conn)
    print(f"quarters: {quarters} | cusip_map: {len(cmap)}")
    print(f"rows -> silver: {ingest_bulk_13f(quarters, cusip_map=cmap)}")
