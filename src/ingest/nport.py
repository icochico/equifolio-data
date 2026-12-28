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

Holdings are filtered to equity: `EC` (common), `EP` (preferred) and `OTHER`
positions the filer describes as a portfolio company. A fund's bond, repo and
derivative positions are real, but they are not what "what does this fund own"
means, and mixing them would make the weights unreadable. Short-term investment
vehicles (`STIV`, money-market funds) are kept as well, tagged, because a fund's
cash is part of the answer for a new fund still deploying it; servers filter
them out of holdings lists.

Private holdings — the venture funds that list on an exchange, like Robinhood
Ventures Fund I or the Fundrise Innovation Fund — have no CUSIP: the filing
carries "N/A". Keyed on the CUSIP, every one of a fund's private positions would
collapse into one row, so they are keyed on a synthetic id derived from the
security's title instead (Databricks Series K and Series L stay two rows).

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
#: Ticker by CIK, for the trusts that have no series id. `company_tickers_mf`
#: is keyed on series and so cannot carry them: SPY is in this file and not in
#: that one.
COMPANY_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"

#: Equity-common holdings. The other categories (DBT, LON, ABS-*, DFE…) are real
#: positions but answer a different question.
EQUITY_CAT = "EC"
#: Every category kept: equity, preferred equity, and cash-like vehicles.
KEPT_CATS = (EQUITY_CAT, "EP", "STIV")
#: An `OTHER` position is kept when the filer's free-text description says it is
#: a private company the fund owns, directly or through a vehicle: Fundrise
#: writes "Other-Portfolio Company", Destiny Tech100 "Special Purpose Vehicle".
PRIVATE_OTHER = r"(?i)portfolio company|special purpose vehicle|\bspv\b|co-investment"
#: A short-term investment vehicle: a money-market fund, i.e. the fund's cash.
CASH_CAT = "STIV"

COLUMNS = ("fund_series_id", "fund_name", "period_end",
           "holding_ticker", "holding_cusip", "issuer", "shares", "value", "pct",
           "asset_cat", "title", "fair_value_level", "restricted", "country")


def private_id(title: str) -> str:
    """A stable 9-character key for a position with no CUSIP.

    "~" cannot begin a real CUSIP, so the two never collide. Derived from the
    security's title, which names the class ("Series L Preferred Stock") and so
    keeps a company's separate securities apart.
    """
    import hashlib

    return "~" + hashlib.sha1(title.strip().upper().encode()).hexdigest()[:8]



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


#: The key a fund without a series id is filed under. A unit investment trust
#: has no series: SPY's FUND_REPORTED_INFO carries SERIES_NAME "N/A" and a blank
#: SERIES_ID, and filtering those away dropped the largest ETF in existence
#: ($652bn of net assets) along with ~730 filings a quarter. Its registrant CIK
#: is the identity it does have, and `company_tickers.json` maps that to SPY.
def cik_series_id(cik: str) -> str:
    return f"CIK{str(cik).strip().lstrip('0').zfill(10)}"


def _periods(submission):
    """accession -> the date the holdings were valued."""
    import polars as pl

    from src.ingest.thirteenf_bulk import parse_sec_date

    return submission.select(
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


def _standing(submission, funds, holdings=None):
    """The filings that stand: per fund and report date the latest filed (an
    amendment before an original of the same day), with any earlier one it does
    not repeat. The archive carries both a report and its amendment, and
    summing the two doubled the Monetta Fund's holdings to 199.9% of its net
    assets, with 40 funds' in 2026 Q3.

    Without `holdings` the latest alone stands (each part states the whole
    fund's net assets). With them, an earlier filing stands too when a later
    one holds less than half of its lines: Stone Ridge's and AIP's lending
    funds split 200,000 loans over several reports, and file some of the parts
    twice. A trust without series ids is told apart by fund name as well."""
    import polars as pl

    names = submission.collect_schema().names()
    if "FILING_DATE" not in names:
        return funds
    from src.ingest.thirteenf_bulk import parse_sec_date

    filed = submission.select(
        pl.col("ACCESSION_NUMBER").alias("accession"),
        pl.col("FILING_DATE").map_elements(parse_sec_date, return_dtype=pl.Utf8).alias("_filed"),
        (pl.col("SUB_TYPE").fill_null("").str.ends_with("/A") if "SUB_TYPE" in names
         else pl.lit(False)).alias("_amends"),
    )
    ranked = (funds.join(_periods(submission), on="accession", how="inner")
              .join(filed, on="accession", how="left")
              .with_columns(pl.when(pl.col("fund_series_id").str.starts_with("CIK"))
                            .then(pl.col("fund_name")).otherwise(pl.lit("")).alias("_name"))
              .sort(["_filed", "_amends", "accession"], descending=True, nulls_last=True))
    key = ["fund_series_id", "_name", "period_end"]
    # The quarterly archive is scanned lazily; reading `.height` off that
    # failed every run from 27 December 2026.
    repeats = ranked.filter(pl.len().over(key) > 1).lazy().collect()
    dropped: set[str] = set()
    lines: dict[str, set] = {}
    if holdings is not None and repeats.height:
        cols = [c for c in ("ISSUER_NAME", "ISSUER_TITLE", "ISSUER_CUSIP") if c in holdings.collect_schema().names()]
        rows = holdings.filter(pl.col("ACCESSION_NUMBER").is_in(repeats["accession"].to_list()))
        for acc, *line in rows.select("ACCESSION_NUMBER", *cols).lazy().collect().iter_rows():
            lines.setdefault(acc, set()).add(tuple(line))
    for group in repeats.partition_by(key, maintain_order=True):
        kept: list[str] = []
        for acc in group["accession"]:
            mine = lines.get(acc, set())
            if kept and (not mine or any(2 * len(mine & lines.get(k, set())) >= len(mine) for k in kept)):
                dropped.add(acc)
            else:
                kept.append(acc)
    return funds.filter(~pl.col("accession").is_in(list(dropped)))


def _funds(fund_info, registrant=None):
    """accession -> which fund (series id, or CIK for a trust), its name, and
    its net and total assets."""
    import polars as pl

    names = fund_info.collect_schema().names()

    def money(name: str):
        return (pl.col(name).cast(pl.Float64, strict=False) if name in names
                else pl.lit(None, pl.Float64)).alias(name.lower())

    funds = fund_info.select(
        pl.col("ACCESSION_NUMBER").alias("accession"),
        pl.col("SERIES_ID").str.strip_chars().alias("series_id"),
        pl.col("SERIES_NAME").str.strip_chars().alias("series_name"),
        money("NET_ASSETS"),
        money("TOTAL_ASSETS"),
    )
    if registrant is not None:
        # A trust with no series is identified by its registrant CIK instead of
        # being discarded. Its SERIES_NAME is the literal string "N/A", so the
        # registrant's own name is the only one it has.
        reg = registrant.select(
            pl.col("ACCESSION_NUMBER").alias("accession"),
            pl.col("CIK").str.strip_chars().alias("cik"),
            pl.col("REGISTRANT_NAME").str.strip_chars().alias("registrant_name"),
        ).unique(subset=["accession"])
        funds = funds.join(reg, on="accession", how="left")
    else:
        funds = funds.with_columns(
            pl.lit("").alias("cik"), pl.lit("").alias("registrant_name"))

    funds = funds.with_columns(
        pl.when(pl.col("series_id") != "")
        .then(pl.col("series_id"))
        .otherwise(
            pl.when(pl.col("cik").fill_null("") != "")
            .then(
                pl.lit("CIK")
                + pl.col("cik").str.strip_chars_start("0").str.pad_start(10, "0")
            )
            .otherwise(pl.lit(""))
        )
        .alias("fund_series_id"),
        pl.when((pl.col("series_name") != "") & (pl.col("series_name") != "N/A"))
        .then(pl.col("series_name"))
        .otherwise(pl.col("registrant_name").fill_null(""))
        .alias("fund_name"),
    ).select("accession", "fund_series_id", "fund_name", "net_assets", "total_assets").filter(
        pl.col("fund_series_id") != ""
    )
    return funds


#: Columns of the fund-level table (`fund_filings`).
FILING_COLUMNS = ("fund_series_id", "fund_name", "period_end", "net_assets", "total_assets")


def filings_frame(submission, fund_info, registrant=None):
    """One row per fund per period: its net and total assets as filed. Pure.

    A closed-end fund's net asset value per share is its net assets over its
    shares outstanding. The shares come from the fund's reports (`fund_nav`);
    the net assets, as of every month end it files, from here.
    """
    return (
        _standing(submission, _funds(fund_info, registrant))
        .join(_periods(submission), on="accession", how="inner")
        .unique(subset=["fund_series_id", "period_end"], keep="last")
        .select(list(FILING_COLUMNS))
    )


def holdings_frame(submission, fund_info, holdings, identifiers,
                   cusip_map: dict[str, str] | None = None, registrant=None):
    """Join the four N-PORT tables into `etf_holdings` rows. Pure.

    Takes and returns polars frames; the holdings table is ~900 MB of TSV and is
    never realised as Python objects.
    """
    import polars as pl

    periods = _periods(submission)
    funds = _standing(submission, _funds(fund_info, registrant), holdings).select("accession", "fund_series_id", "fund_name")

    def col(name: str):
        # Older test frames and archives may lack the descriptive columns.
        return pl.col(name) if name in holdings.collect_schema().names() else pl.lit("")

    other_asset = col("OTHER_ASSET").fill_null("")
    positions = (
        holdings.filter(
            pl.col("ASSET_CAT").is_in(KEPT_CATS)
            | ((pl.col("ASSET_CAT") == "OTHER") & other_asset.str.contains(PRIVATE_OTHER))
        )
        .select(
            pl.col("ACCESSION_NUMBER").alias("accession"),
            pl.col("HOLDING_ID").alias("holding_id"),
            pl.col("ISSUER_NAME").alias("issuer"),
            pl.col("ISSUER_CUSIP").fill_null("").str.strip_chars().alias("holding_cusip"),
            pl.col("BALANCE").cast(pl.Float64, strict=False).alias("shares"),
            pl.col("CURRENCY_VALUE").cast(pl.Float64, strict=False).alias("value"),
            pl.col("PERCENTAGE").cast(pl.Float64, strict=False).alias("pct"),
            pl.col("ASSET_CAT").alias("asset_cat"),
            col("ISSUER_TITLE").fill_null("").str.strip_chars().alias("title"),
            col("FAIR_VALUE_LEVEL").fill_null("").str.strip_chars().alias("fair_value_level"),
            (col("IS_RESTRICTED_SECURITY").fill_null("") == "Y").cast(pl.UInt8).alias("restricted"),
            col("INVESTMENT_COUNTRY").fill_null("").str.strip_chars().alias("country"),
        )
        .filter(pl.col("shares") > 0)
    )
    # A position with no CUSIP gets one derived from its title (or, failing
    # that, its issuer), so private positions do not overwrite each other.
    # Split rather than one when/then, so Python hashes only the few rows that
    # need it and not all five million.
    real = pl.col("holding_cusip").str.contains(r"^[A-Za-z0-9]{9}$") & (pl.col("holding_cusip") != "000000000")
    positions = pl.concat([
        positions.filter(real),
        positions.filter(~real).with_columns(
            pl.when(pl.col("title") != "").then(pl.col("title")).otherwise(pl.col("issuer"))
            .map_elements(private_id, return_dtype=pl.Utf8)
            .alias("holding_cusip")
        ),
    ])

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
            pl.col("asset_cat").first(),
            pl.col("title").first(),
            pl.col("fair_value_level").first(),
            pl.col("restricted").max(),
            pl.col("country").first(),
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
               "FUND_REPORTED_HOLDING.tsv", "IDENTIFIERS.tsv", "REGISTRANT.tsv")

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
        for name, url in (("company_tickers_mf.json", FUND_TICKERS_URL),
                          ("company_tickers.json", COMPANY_TICKERS_URL)):
            path = bdir / name
            if not path.exists():
                payload = _download(url)
                if payload is not None:
                    path.write_bytes(payload)
        return bdir

    def parse(self, bronze_dir: Path) -> object:
        import tempfile
        import zipfile

        import polars as pl

        frames = []
        #: Fund-level rows, written by `ingest_nport` as `fund_filings`.
        self.filings = []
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
                        self.cusip_map, registrant=scan("REGISTRANT.tsv"),
                    ).collect())
                    self.filings.append(filings_frame(
                        scan("SUBMISSION.tsv"), scan("FUND_REPORTED_INFO.tsv"),
                        registrant=scan("REGISTRANT.tsv")).collect())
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


def parse_trust_tickers(payload: str, ciks: set[str]) -> list[dict]:
    """`company_tickers.json` → a row per fund that files without a series id.

    Only the CIKs that actually filed an N-PORT as a trust are taken; the file
    is mostly operating companies, and mapping those would put a ticker against
    a fund key that can never match a holding.
    """
    try:
        data = json.loads(payload)
    except ValueError:
        return []
    wanted = {str(int(c)) for c in ciks if str(c).strip().isdigit()}
    out = []
    for row in (data.values() if isinstance(data, dict) else data):
        cik, ticker = row.get("cik_str"), (row.get("ticker") or "").strip().upper()
        if not ticker or cik is None or str(int(cik)) not in wanted:
            continue
        out.append({"ticker": ticker, "series_id": cik_series_id(str(cik)),
                    "class_id": "", "cik": int(cik)})
    return out


def trust_ciks(bronze_dir: Path) -> set[str]:
    """CIKs whose N-PORT filings carry no series id, from the quarter archives."""
    import csv as _csv
    import io as _io
    import zipfile

    out: set[str] = set()
    for zpath in sorted(bronze_dir.glob("*_nport.zip")):
        with zipfile.ZipFile(zpath) as z:
            members = {Path(n).name.upper(): n for n in z.namelist()}
            if "FUND_REPORTED_INFO.TSV" not in members or "REGISTRANT.TSV" not in members:
                continue
            blank = set()
            with z.open(members["FUND_REPORTED_INFO.TSV"]) as f:
                for row in _csv.DictReader(
                        _io.TextIOWrapper(f, encoding="utf-8", errors="replace"), delimiter="\t"):
                    if not (row.get("SERIES_ID") or "").strip():
                        blank.add(row["ACCESSION_NUMBER"])
            with z.open(members["REGISTRANT.TSV"]) as f:
                for row in _csv.DictReader(
                        _io.TextIOWrapper(f, encoding="utf-8", errors="replace"), delimiter="\t"):
                    if row.get("ACCESSION_NUMBER") in blank and (row.get("CIK") or "").strip():
                        out.add(row["CIK"].strip())
    return out


def write_fund_tickers(bronze_dir: Path, data_dir: str, as_of: str) -> int:
    """Write the share-class ticker table to its own silver dataset."""
    import polars as pl

    src = bronze_dir / "company_tickers_mf.json"
    if not src.exists():
        return 0
    rows = parse_fund_tickers(src.read_text(encoding="utf-8", errors="replace"))

    trusts = bronze_dir / "company_tickers.json"
    if trusts.exists():
        rows += parse_trust_tickers(
            trusts.read_text(encoding="utf-8", errors="replace"), trust_ciks(bronze_dir))

    if not rows:
        return 0
    out = Path(data_dir) / "silver" / "fund_tickers" / f"dt={as_of}" / "data.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".parquet.tmp")
    pl.DataFrame(rows, schema={"ticker": pl.Utf8, "series_id": pl.Utf8,
                               "class_id": pl.Utf8, "cik": pl.Int64}).write_parquet(tmp)
    os.replace(tmp, out)
    return len(rows)


def write_filings(frames: list, data_dir: str, as_of: str, dataset: str = "fund_filings") -> int:
    """Write fund-level rows (`filings_frame`) to their silver dataset."""
    import polars as pl

    if not frames:
        return 0
    df = pl.concat(frames)
    out = Path(data_dir) / "silver" / dataset / f"dt={as_of}" / "data.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".parquet.tmp")
    df.write_parquet(tmp)
    os.replace(tmp, out)
    return df.height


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
    write_filings(scraper.filings, data_dir, as_of)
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
