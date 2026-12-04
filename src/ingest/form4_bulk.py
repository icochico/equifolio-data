"""Insider transactions from SEC's quarterly Form 3/4/5 data sets.

`form4.py` crawls the EDGAR daily index filing by filing, which keeps the recent
tail current but cannot build a universe: it had reached 90 symbols. The SEC
publishes every Section 16 filing of a quarter as one ~14 MB ZIP, flattened to
TSV, and it is the same public-domain data.

Unlike 13F and N-PORT, no identifier resolution is needed — `SUBMISSION.tsv`
carries `ISSUERTRADINGSYMBOL` directly, because a Form 4 is filed *about* a
named issuer rather than about a portfolio of them.

Rows match `form4.py`'s silver schema exactly, including its convention that
`shares` is the unsigned quantity and direction lives in `code`: the metric
executors read `sumIf(shares, code = 'P')` against `code = 'S'`, so signing the
quantity here would double-count every sale.

CLI:  python -m src.ingest.form4_bulk 2026q1
"""
from __future__ import annotations

import logging
import os
import urllib.error
import urllib.request
from pathlib import Path

from src.ingest.base import BaseScraper
from src.ingest.thirteenf_bulk import parse_sec_date

log = logging.getLogger(__name__)

BASE = "https://www.sec.gov/files/structureddata/data/insider-transactions-data-sets"

COLUMNS = ("symbol", "insider_name", "insider_role", "txn_date", "code",
           "shares", "price", "value", "filed", "ownership", "accession")

#: What issuers without a listed security put in ISSUERTRADINGSYMBOL. A private
#: company's officers still file Section 16 reports, and "NONE" is not a ticker —
#: left in, it becomes a company with 1,556 insider transactions.
PLACEHOLDER_SYMBOLS = frozenset({"NONE", "N/A", "NA", "NULL", "-", "--", "N.A."})

#: Above this, the field is not a share price. Berkshire's A shares are the most
#: expensive US listing at a few hundred thousand dollars, so a million is a wide
#: margin — and it catches the real failure, which is a filer entering the whole
#: position's value in the per-share box: one filing reported $24,035,774.40 per
#: share for a stock trading at $0.24, and it outweighed every other company in
#: the net-insider-value ranking by six orders of magnitude.
MAX_PLAUSIBLE_PRICE = 1_000_000.0


def quarter_name(year: int, quarter: int) -> str:
    if quarter not in (1, 2, 3, 4):
        raise ValueError(f"quarter must be 1-4, got {quarter}")
    return f"{year}q{quarter}_form345.zip"


def recent_quarters(count: int, today=None) -> list[tuple[int, int]]:
    """The `count` most recently published quarters, newest first.

    Published after the quarter closes, so the one we are inside is skipped
    rather than requested and 404'd.
    """
    from datetime import UTC, datetime

    today = today or datetime.now(UTC).date()
    year, q = today.year, (today.month - 1) // 3 + 1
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


def transactions_frame(submission, owners, trans):
    """Join the three tables into `insider_transactions` rows. Pure."""
    import polars as pl

    if "DIRECT_INDIRECT_OWNERSHIP" not in trans.columns:
        # Every data set since 2006 has the column. Without it each row is blank
        # and would sit beside the same trade the crawl stored as D or I.
        log.warning("NONDERIV_TRANS has no DIRECT_INDIRECT_OWNERSHIP column; "
                    "ownership is left blank for %d rows", len(trans))

    issuers = (
        submission
        # Form 4 reports transactions; Form 3 is an initial holdings statement
        # and Form 5 an annual catch-up. Amendments (4/A) restate a 4 and are
        # kept — `filed` orders them.
        .filter(pl.col("DOCUMENT_TYPE").str.starts_with("4"))
        .select(
            pl.col("ACCESSION_NUMBER").alias("accession"),
            pl.col("ISSUERTRADINGSYMBOL").str.strip_chars().str.to_uppercase()
            .alias("symbol"),
            pl.col("FILING_DATE").map_elements(parse_sec_date, return_dtype=pl.Utf8)
            .alias("filed"),
        )
        .filter(
            (pl.col("symbol") != "")
            & (pl.col("filed") != "")
            & ~pl.col("symbol").is_in(list(PLACEHOLDER_SYMBOLS))
        )
    )

    # A joint filing lists several reporting owners against one set of
    # transactions. Attributing the shares to each would multiply them, so one
    # owner names the filing — the same choice the per-filing parser makes.
    reporters = (
        owners.select(
            pl.col("ACCESSION_NUMBER").alias("accession"),
            pl.col("RPTOWNERNAME").alias("insider_name"),
            pl.coalesce(
                pl.col("RPTOWNER_TITLE").str.strip_chars(),
                pl.col("RPTOWNER_RELATIONSHIP").str.strip_chars(),
                pl.lit(""),
            ).alias("insider_role"),
        )
        .unique(subset=["accession"], keep="first")
    )

    return (
        trans.select(
            pl.col("ACCESSION_NUMBER").alias("accession"),
            pl.col("TRANS_DATE").map_elements(parse_sec_date, return_dtype=pl.Utf8)
            .alias("txn_date"),
            pl.col("TRANS_CODE").str.strip_chars().alias("code"),
            pl.col("TRANS_SHARES").cast(pl.Float64, strict=False).abs().alias("shares"),
            pl.col("TRANS_PRICEPERSHARE").cast(pl.Float64, strict=False).alias("price"),
            # D or I. Older data sets may lack the column; blank then.
            (pl.col("DIRECT_INDIRECT_OWNERSHIP").str.strip_chars().str.to_uppercase()
             if "DIRECT_INDIRECT_OWNERSHIP" in trans.columns else pl.lit(""))
            .fill_null("").alias("ownership"),
        )
        .filter((pl.col("txn_date") != "") & (pl.col("shares") > 0))
        .join(issuers, on="accession", how="inner")
        # Filings carry mistyped dates — a year of 0025 for 2025, or a date in
        # the future. The minimal rule that catches them without discarding
        # genuinely late reports (a 2019 transaction disclosed in 2025 is a real
        # Form 5 catch-up) is that a transaction cannot postdate the filing that
        # discloses it, nor predate electronic Section 16 reporting.
        .filter((pl.col("txn_date") <= pl.col("filed"))
                & (pl.col("txn_date") >= "2000-01-01"))
        .join(reporters, on="accession", how="left")
        .with_columns(
            pl.col("insider_name").fill_null(""),
            pl.col("insider_role").fill_null(""),
            # An implausible price is dropped rather than the whole row: the
            # transaction did happen and its share count is usable, we just do
            # not know what it traded at. Keeping the number would corrupt every
            # value-weighted metric; dropping the row would lose a real trade.
            pl.when(pl.col("price") <= MAX_PLAUSIBLE_PRICE)
            .then(pl.col("price"))
            .otherwise(None)
            .alias("price"),
        )
        .with_columns((pl.col("shares") * pl.col("price")).alias("value"))
        .select(list(COLUMNS))
        .sort(["symbol", "txn_date"])
    )


class Form4BulkScraper(BaseScraper):
    source = "sec"
    dataset = "insider_transactions"

    MEMBERS = ("SUBMISSION.tsv", "REPORTINGOWNER.tsv", "NONDERIV_TRANS.tsv")

    def __init__(self, quarters: list[tuple[int, int]], data_dir=None) -> None:
        super().__init__(data_dir)
        self.quarters = quarters

    def bronze_dir(self, date: str) -> Path:
        # Its own lineage: the daily-index crawl writes the same dataset, and one
        # must not overwrite the other.
        return self.data_dir / "bronze" / self.source / "form345_bulk" / f"dt={date}"

    def fetch(self, date: str) -> Path:
        bdir = self.bronze_dir(date)
        bdir.mkdir(parents=True, exist_ok=True)
        for year, quarter in self.quarters:
            name = quarter_name(year, quarter)
            target = bdir / name
            if target.exists():
                continue
            blob = _download(f"{BASE}/{name}")
            if blob is not None:
                target.write_bytes(blob)
        return bdir

    def parse(self, bronze_dir: Path) -> object:
        import zipfile

        import polars as pl

        frames = []
        for zpath in sorted(bronze_dir.glob("*_form345.zip")):
            with zipfile.ZipFile(zpath) as z:
                members = {Path(n).name.upper(): n for n in z.namelist()}
                if not all(m.upper() in members for m in self.MEMBERS):
                    continue

                def read(member: str, z=z, members=members):
                    with z.open(members[member.upper()]) as fh:
                        return pl.read_csv(fh, separator="\t", quote_char=None,
                                           infer_schema_length=0,
                                           truncate_ragged_lines=True)

                frames.append(transactions_frame(
                    read("SUBMISSION.tsv"), read("REPORTINGOWNER.tsv"),
                    read("NONDERIV_TRANS.tsv")))
        if not frames:
            return pl.DataFrame(schema={c: pl.Utf8 for c in COLUMNS})
        return pl.concat(frames)


def _download(url: str) -> bytes | None:
    ua = os.environ.get("SEC_USER_AGENT", "findata/0.1 (contact: dev@example.com)")
    req = urllib.request.Request(url, headers={"User-Agent": ua})
    try:
        with urllib.request.urlopen(req, timeout=900) as resp:
            return resp.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def ingest_bulk_form4(quarters=None, as_of: str | None = None,
                      data_dir: str | None = None) -> int:  # pragma: no cover - network
    from datetime import UTC, datetime

    as_of = as_of or datetime.now(UTC).date().isoformat()
    scraper = Form4BulkScraper(quarters or recent_quarters(4), data_dir=data_dir)
    df = scraper.parse(scraper.fetch(as_of))
    scraper.write_silver(df, as_of)
    return len(df)


if __name__ == "__main__":  # pragma: no cover - operator entry point
    import sys

    args = sys.argv[1:]
    quarters = [(int(a[:4]), int(a[-1])) for a in args] if args else recent_quarters(4)
    print(f"quarters: {quarters}")
    print(f"rows -> silver: {ingest_bulk_form4(quarters)}")
