"""ETF and mutual-fund portfolio holdings from SEC Form N-PORT.

The dashboard resolves a fund's constituents through a five-provider fallback
chain — Finnhub, then FMP, then iShares' CSV, then Vanguard's, then Yahoo —
none of which may be redistributed. Every registered fund already files the same
information with the SEC every quarter, and that is public domain.

The join is four tables deep, because N-PORT normalises hard:

    SUBMISSION            accession -> the date the holdings were valued
    FUND_REPORTED_INFO    accession -> which fund (series id, name, net assets)
    FUND_REPORTED_HOLDING accession -> each position (issuer, CUSIP, balance, value)
    IDENTIFIERS           holding   -> the held security's ticker and ISIN

A fund is identified by a *series* id, never by its own ticker.
`company_tickers_mf.json` supplies the last hop, and it is deliberately kept in
its own table rather than folded into each holding: a series has many share
classes, so series -> ticker has no single right answer, while ticker -> series
does. Resolving at query time also means asking for a mutual-fund ticker works
as well as an ETF one — a series is a portfolio, and share classes are just ways
to buy it.

Tickers come from the CUSIP, not from N-PORT's own `IDENTIFIER_TICKER`: that
column is populated on only ~29% of rows — iShares, among others, files ISIN and
CUSIP and leaves the ticker blank — while `ISSUER_CUSIP` is present on every
single one. The CUSIP map built from SEC fails-to-deliver resolves them, and
N-PORT's own ticker is kept as the fallback for anything the map has not seen.

Holdings are filtered to `ASSET_CAT = 'EC'` (equity common). A fund's bond,
repo and derivative positions are real, but they are not what "which stocks does
this ETF hold" means, and mixing them would make the weights unreadable.

CLI:  python -m src.ingest.nport 2026q2
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

from src.ingest.base import BaseScraper

BASE = "https://www.sec.gov/files/dera/data/form-n-port-data-sets"
FUND_TICKERS_URL = "https://www.sec.gov/files/company_tickers_mf.json"

#: Equity-common holdings. The other categories (DBT, LON, ABS-*, DFE…) are real
#: positions but answer a different question.
EQUITY_CAT = "EC"

COLUMNS = ("fund_series_id", "fund_name", "period_end",
           "holding_ticker", "holding_cusip", "issuer", "shares", "value", "pct")

#: Columns of the companion ticker table (`fund_tickers`).
TICKER_COLUMNS = ("ticker", "series_id", "class_id", "cik")


def quarter_name(year: int, quarter: int) -> str:
    """The ZIP filename for a calendar quarter."""
    if quarter not in (1, 2, 3, 4):
        raise ValueError(f"quarter must be 1-4, got {quarter}")
    return f"{year}q{quarter}_nport.zip"


def recent_quarters(count: int, today=None) -> list[tuple[int, int]]:
    """The `count` most recently published quarters, newest first.

    N-PORT is published a quarter in arrears, so the quarter we are inside has
    not been released; starting one back avoids requesting a file that is not
    written yet.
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


def parse_fund_tickers(payload: str) -> list[dict]:
    """`company_tickers_mf.json` → one row per share class.

    Every class is kept. Collapsing to one ticker per series would have to pick
    a winner among a fund's A/C/I/ETF classes, and there is no basis for the
    choice — they all hold the same portfolio, which is the whole point.
    """
    doc = json.loads(payload)
    fields = {name: i for i, name in enumerate(doc.get("fields", []))}
    ti, si = fields.get("symbol"), fields.get("seriesId")
    ci, ki = fields.get("classId"), fields.get("cik")
    if ti is None or si is None:
        return []
    rows: list[dict] = []
    for row in doc.get("data", []):
        ticker = (row[ti] or "").strip().upper()
        series = (row[si] or "").strip()
        if not ticker or not series:
            continue
        rows.append({
            "ticker": ticker,
            "series_id": series,
            "class_id": (row[ci] or "").strip() if ci is not None else "",
            "cik": int(row[ki]) if ki is not None and row[ki] else 0,
        })
    return rows


def holdings_frame(submission, fund_info, holdings, identifiers,
                   cusip_map: dict[str, str] | None = None):
    """Join the four N-PORT tables into `etf_holdings` rows. Pure.

    Takes and returns polars frames; the holdings table is ~900 MB of TSV and is
    never realised as Python objects.
    """
    import polars as pl

    from src.ingest.thirteenf_bulk import parse_sec_date

    periods = submission.select(
        pl.col("ACCESSION_NUMBER").alias("accession"),
        # REPORT_DATE, not REPORT_ENDING_PERIOD. The latter is the fund's fiscal
        # period end and is routinely *after* the filing date — a filing made in
        # April 2026 carries an ending period of 30-NOV-2026 — so it cannot be
        # when the holdings were valued. REPORT_DATE is the as-of date, always a
        # past month end. Getting this wrong dates every position by a fiscal
        # label instead of the day it was worth what it says.
        pl.col("REPORT_DATE")
        .map_elements(parse_sec_date, return_dtype=pl.Utf8).alias("period_end"),
    ).filter(pl.col("period_end") != "")

    funds = (
        fund_info.select(
            pl.col("ACCESSION_NUMBER").alias("accession"),
            pl.col("SERIES_ID").str.strip_chars().alias("fund_series_id"),
            pl.col("SERIES_NAME").alias("fund_name"),
        )
        .filter(pl.col("fund_series_id") != "")
    )

    positions = (
        holdings.filter(pl.col("ASSET_CAT") == EQUITY_CAT)
        .select(
            pl.col("ACCESSION_NUMBER").alias("accession"),
            pl.col("HOLDING_ID").alias("holding_id"),
            pl.col("ISSUER_NAME").alias("issuer"),
            pl.col("ISSUER_CUSIP").str.strip_chars().alias("holding_cusip"),
            pl.col("BALANCE").cast(pl.Float64, strict=False).alias("shares"),
            pl.col("CURRENCY_VALUE").cast(pl.Float64, strict=False).alias("value"),
            pl.col("PERCENTAGE").cast(pl.Float64, strict=False).alias("pct"),
        )
        .filter(pl.col("shares") > 0)
    )

    cusip_map = cusip_map or {}
    tickers = (
        identifiers.select(
            pl.col("HOLDING_ID").alias("holding_id"),
            pl.col("IDENTIFIER_TICKER").str.strip_chars().str.to_uppercase()
            .alias("holding_ticker"),
        )
        .filter(pl.col("holding_ticker").is_not_null() & (pl.col("holding_ticker") != ""))
        .unique(subset=["holding_id"])
    )

    return (
        positions
        .join(periods, on="accession", how="inner")
        .join(funds, on="accession", how="inner")
        .join(tickers, on="holding_id", how="left")
        # The CUSIP resolves first because it is always present; N-PORT's own
        # ticker column fills the tail the map has not seen.
        .with_columns(
            pl.coalesce(
                pl.col("holding_cusip").replace_strict(cusip_map, default=None),
                pl.col("holding_ticker"),
                pl.lit(""),
            ).alias("holding_ticker")
        )
        # One row per fund per security: a fund can report the same issuer on
        # several lines (different lots or sub-advisers), and the position is
        # their sum — the same shape as a 13F info table.
        .group_by(["fund_series_id", "period_end", "holding_cusip"])
        .agg(
            pl.col("fund_name").first(),
            pl.col("issuer").first(),
            pl.col("holding_ticker").max(),   # "" sorts below a real ticker
            pl.col("shares").sum(),
            pl.col("value").sum(),
            pl.col("pct").sum(),
        )
        .select(list(COLUMNS))
        .sort(["fund_series_id", "period_end", "value"], descending=[False, False, True])
    )


class NportScraper(BaseScraper):
    source = "sec"
    dataset = "etf_holdings"

    #: Only these members are extracted; the archive also carries debt,
    #: derivative and repo detail an equity holdings table has no use for.
    MEMBERS = ("SUBMISSION.tsv", "FUND_REPORTED_INFO.tsv",
               "FUND_REPORTED_HOLDING.tsv", "IDENTIFIERS.tsv")

    def __init__(self, quarters: list[tuple[int, int]], cusip_map=None,
                 data_dir=None) -> None:
        super().__init__(data_dir)
        self.quarters = quarters
        self.cusip_map = cusip_map or {}

    def bronze_dir(self, date: str) -> Path:
        return self.data_dir / "bronze" / self.source / "nport" / f"dt={date}"

    def fetch(self, date: str) -> Path:
        bdir = self.bronze_dir(date)
        bdir.mkdir(parents=True, exist_ok=True)
        for year, quarter in self.quarters:
            name = quarter_name(year, quarter)
            target = bdir / name
            if target.exists():
                continue
            blob = _download(f"{BASE}/{name}")
            if blob is None:
                continue  # not published yet
            target.write_bytes(blob)
        tickers = bdir / "company_tickers_mf.json"
        if not tickers.exists():
            payload = _download(FUND_TICKERS_URL)
            if payload is not None:
                tickers.write_bytes(payload)
        return bdir

    def parse(self, bronze_dir: Path) -> object:
        import tempfile
        import zipfile

        import polars as pl

        frames = []
        for zpath in sorted(bronze_dir.glob("*_nport.zip")):
            with zipfile.ZipFile(zpath) as z:
                members = {Path(n).name.upper(): n for n in z.namelist()}
                with tempfile.TemporaryDirectory() as tmp:
                    # Extracted to disk and scanned lazily rather than read into
                    # memory: FUND_REPORTED_HOLDING alone is ~900 MB of TSV.
                    paths = {}
                    for want in self.MEMBERS:
                        name = members.get(want.upper())
                        if name is None:
                            break
                        out = Path(tmp) / want
                        with z.open(name) as src, open(out, "wb") as dst:
                            while chunk := src.read(1 << 22):
                                dst.write(chunk)
                        paths[want] = out
                    if len(paths) != len(self.MEMBERS):
                        continue  # an archive missing a table cannot be joined

                    def scan(member: str, paths=paths):
                        return pl.scan_csv(
                            paths[member], separator="\t", quote_char=None,
                            infer_schema_length=0, truncate_ragged_lines=True)

                    frames.append(holdings_frame(
                        scan("SUBMISSION.tsv"), scan("FUND_REPORTED_INFO.tsv"),
                        scan("FUND_REPORTED_HOLDING.tsv"), scan("IDENTIFIERS.tsv"),
                        self.cusip_map,
                    ).collect())
        if not frames:
            return pl.DataFrame(schema={c: pl.Utf8 for c in COLUMNS})
        return pl.concat(frames)


def _download(url: str) -> bytes | None:
    ua = os.environ.get("SEC_USER_AGENT", "findata/0.1 (contact: dev@example.com)")
    req = urllib.request.Request(url, headers={"User-Agent": ua})
    try:
        with urllib.request.urlopen(req, timeout=1800) as resp:
            return resp.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def write_fund_tickers(bronze_dir: Path, data_dir: str, as_of: str) -> int:
    """Write the share-class ticker table to its own silver dataset."""
    import polars as pl

    src = bronze_dir / "company_tickers_mf.json"
    if not src.exists():
        return 0
    rows = parse_fund_tickers(src.read_text(encoding="utf-8", errors="replace"))
    if not rows:
        return 0
    out = Path(data_dir) / "silver" / "fund_tickers" / f"dt={as_of}" / "data.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".parquet.tmp")
    pl.DataFrame(rows, schema={"ticker": pl.Utf8, "series_id": pl.Utf8,
                               "class_id": pl.Utf8, "cik": pl.Int64}).write_parquet(tmp)
    os.replace(tmp, out)
    return len(rows)


def ingest_nport(quarters=None, cusip_map=None, as_of: str | None = None,
                 data_dir: str | None = None) -> int:  # pragma: no cover - GBs
    from datetime import UTC, datetime

    as_of = as_of or datetime.now(UTC).date().isoformat()
    data_dir = data_dir or os.environ.get("DATA_DIR", "./data")
    scraper = NportScraper(quarters or recent_quarters(1), cusip_map=cusip_map,
                           data_dir=data_dir)
    bronze = scraper.fetch(as_of)
    write_fund_tickers(bronze, data_dir, as_of)
    df = scraper.parse(bronze)
    scraper.write_silver(df, as_of)
    return len(df)


if __name__ == "__main__":  # pragma: no cover - operator entry point
    import sys

    from src.db import pg

    args = sys.argv[1:]
    quarters = [(int(a[:4]), int(a[-1])) for a in args] if args else recent_quarters(1)
    with pg.connect() as conn:
        cmap = pg.cusip_map(conn)
    print(f"quarters: {quarters} | cusip_map: {len(cmap):,}")
    print(f"rows -> silver: {ingest_nport(quarters, cusip_map=cmap)}")
