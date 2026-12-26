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
#: Where the SEC has put new windows since June 2026; the older stay under
#: `BASE`. The 404 there read as "not published yet", and two quarters of
#: option positions never arrived.
NEW_BASE = "https://www.sec.gov/files/datastandardsinnovation/data/form-13f-data-sets"
#: A window is published within days of closing; one still missing this long
#: after has moved again.
OVERDUE_DAYS = 30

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


def window_end(year: int, quarter: int):
    """The last day of a window's filing dates."""
    from datetime import date, timedelta

    first_after = {1: (0, 6), 2: (0, 9), 3: (0, 12), 4: (1, 3)}[quarter]
    return date(year + first_after[0], first_after[1], 1) - timedelta(days=1)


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


def _filing_tables(submission, coverpage):
    """The per-filing metadata both frames join onto."""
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
    return subs, names


def window_filings(submission, coverpage, summary, infotable,
                   foreign: list[dict] | None = None) -> list[dict]:
    """A window's filings as `thirteenf.resolve_amendments` takes them, less any
    whose table is several times its own cover page
    (`thirteenf.table_matches_cover`), which are appended to `foreign`. Pure."""
    import polars as pl

    from src.ingest.thirteenf import table_matches_cover

    sizes = {a: (n, v) for a, n, v in infotable.group_by("ACCESSION_NUMBER").agg(
        pl.len(), pl.col("VALUE").cast(pl.Float64, strict=False).sum()).rows()}
    declared = {a: (e, v) for a, e, v in summary.select(
        "ACCESSION_NUMBER",
        pl.col("TABLEENTRYTOTAL").cast(pl.Float64, strict=False),
        pl.col("TABLEVALUETOTAL").cast(pl.Float64, strict=False)).rows()}
    amend = {a: ((t or "").strip().upper() if (i or "").strip().upper() == "Y" else "")
             for a, i, t in coverpage.select(
                 "ACCESSION_NUMBER", "ISAMENDMENT", "AMENDMENTTYPE").rows()}
    subs, _ = _filing_tables(submission, coverpage.select("ACCESSION_NUMBER", "FILINGMANAGER_NAME"))
    filings = []
    for acc, cik, filed, period in subs.select(
            "accession", "holder_cik", "filed", "period_end").rows():
        n, v = sizes.get(acc, (0, 0.0))
        e, dv = declared.get(acc, (None, None))
        filing = {"cik": cik, "period_end": period, "filed": filed, "accession": acc,
                  "amendment": amend.get(acc, "")}
        if not table_matches_cover(n, v or 0.0, {"entries": e, "value": dv}):
            if foreign is not None:
                foreign.append(filing)
            continue
        filings.append(filing)
    return filings


def standing_accessions(submission, coverpage, summary, infotable) -> set[str]:
    """The filings of a window that stand, as `thirteenf.resolve_amendments`
    decides: per manager and quarter the latest original or restatement with
    the NEW HOLDINGS amendments after it. Pure."""
    from src.ingest.thirteenf import resolve_amendments

    kept, _ = resolve_amendments(window_filings(submission, coverpage, summary, infotable))
    return {f["accession"] for f in kept}


def _aggregate(rows, subs, names, cusip_map: dict[str, str], extra_keys: list[str]):
    """Join to the filing metadata and collapse the discretion split.

    `extra_keys` widens the grouping beyond one row per manager per security
    per quarter. Options need `put_call` there: a manager holding both puts and
    calls on one issuer has two positions, and grouping without it would sum a
    bearish and a bullish bet into a single meaningless number.
    """
    import polars as pl

    joined = rows.join(subs, on="accession", how="inner").join(
        names, on="accession", how="left")
    return (
        joined
        # One row per manager per security per quarter: the discretion split is
        # an artefact of the form, not of the position.
        .group_by(["holder_cik", "cusip", "period_end", "filed", *extra_keys])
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
                 "period_end", *extra_keys, "shares", "value", "filed"])
    )


def holdings_frame(submission, coverpage, infotable, cusip_map: dict[str, str]):
    """Join the three tables into `institutional_holdings` silver rows. Pure.

    Takes and returns polars frames so the 400 MB INFOTABLE is never realised as
    Python objects.
    """
    import polars as pl

    subs, names = _filing_tables(submission, coverpage)
    holdings = (
        infotable
        # An option position and a principal amount are both real, and neither is
        # a share count; summing them into one would misstate every holding.
        # Options are not discarded — `options_frame` takes them.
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
    return _aggregate(_normalise_units(holdings), subs, names, cusip_map, [])


#: A correction is applied to a filing when it prices at least this share of
#: the filing's rows within `_FIT_TOLERANCE` of what the other filers' rows
#: imply for the same securities — and the filing as filed does not.
_FIT_SHARE = 0.6
_FIT_TOLERANCE = 0.1


def _normalise_units(holdings, key: str | list[str] = "accession"):
    """Put right the two ways a 13F's value column arrives wrong, per filing.

    * **Transposed:** CalSTRS's 13F for June 2026 swapped shares and value on
      every row — 6.4 billion Apple shares worth $22M. Summed into holder
      totals, the swapped counts gave each of the ~3,000 securities it holds
      phantom shares: Viavi 12.8M against a true 0.27M, Apple ownership
      inflated by 43 points. Four filings since 2023.
    * **Thousands:** the SEC has required whole dollars since 2023, and 1,828
      filings since still report value in thousands — T. Rowe Price's $1T book
      read as $1.0B.

    Each correction must price most of the filing's rows at the market, and
    the filing as filed must not, so a filing is never corrected on one odd
    row. A median is not enough: a transposed filing's median price can sit
    near 1/1000 of the market too, and would read as a thousands filer.
    """
    import polars as pl

    priced = holdings.filter((pl.col("value") > 0) & (pl.col("shares") > 0))
    market = priced.group_by("cusip").agg(
        (pl.col("value") / pl.col("shares")).median().alias("px"))

    def fits(ratio):
        return ((ratio - 1).abs() < _FIT_TOLERANCE).mean()

    keys = [key] if isinstance(key, str) else list(key)
    per_filing = (
        priced.join(market, on="cusip")
        .group_by(keys)
        .agg(
            fits(pl.col("value") / pl.col("shares") / pl.col("px")).alias("dollars"),
            fits(pl.col("shares") / pl.col("value") / pl.col("px")).alias("swapped"),
            fits(pl.col("value") * 1000 / pl.col("shares") / pl.col("px")).alias("thousands"),
            pl.len().alias("n"),
        )
        .filter((pl.col("n") >= 2) & (pl.col("dollars") < _FIT_SHARE))
    )
    swap = per_filing.filter(pl.col("swapped") >= _FIT_SHARE).select(keys)
    scale = per_filing.filter(
        (pl.col("thousands") >= _FIT_SHARE) & (pl.col("swapped") < _FIT_SHARE)).select(keys)
    if swap.is_empty() and scale.is_empty():
        return holdings
    # A row already in dollars stays: after a reload a thousands filer's table
    # holds fresh rows beside corrected ones under a ticker since respelled
    # (BRKB, now BRK-B), and scaling the filing whole made Pacer's Berkshire
    # $68bn on 25 December 2026.
    marked = (holdings
              .join(market, on="cusip", how="left")
              .join(swap.with_columns(pl.lit(True).alias("_flip")), on=keys, how="left")
              .join(scale.with_columns(pl.lit(True).alias("_grow")), on=keys, how="left"))
    flip = pl.col("_flip").fill_null(False)
    in_dollars = (pl.col("value") / pl.col("shares") / pl.col("px")).is_between(0.2, 5)
    grow = pl.col("_grow").fill_null(False) & ~in_dollars.fill_null(False)
    return marked.with_columns(
        pl.when(flip).then(pl.col("shares"))
          .when(grow).then(pl.col("value") * 1000)
          .otherwise(pl.col("value")).alias("value"),
        pl.when(flip).then(pl.col("value")).otherwise(pl.col("shares")).alias("shares"),
    ).drop("_flip", "_grow", "px")


def options_frame(submission, coverpage, infotable, cusip_map: dict[str, str]):
    """The `putCall` rows, for `institutional_option_positions`. Pure.

    The mirror image of `holdings_frame`'s filter. These are kept out of the
    holdings table — a put is not a holding, and counting one would put a
    manager betting against a company into that company's holder list — but
    they are the closest US filings come to naming who is positioned against an
    issuer, since 13F covers long positions only and Form SHO keeps
    manager-level shorts confidential until 2028.

    `shares` here is the number of underlying shares the contracts cover, as
    filed. It is not a holding and must never be summed with one.
    """
    import polars as pl

    subs, names = _filing_tables(submission, coverpage)
    options = (
        infotable
        .with_columns(pl.col("PUTCALL").fill_null("").str.strip_chars().alias("put_call"))
        .filter(
            (pl.col("put_call") != "")
            & (pl.col("SSHPRNAMTTYPE").fill_null("").str.strip_chars() == "SH")
        )
        .select(
            pl.col("ACCESSION_NUMBER").alias("accession"),
            pl.col("CUSIP").str.strip_chars().alias("cusip"),
            pl.col("NAMEOFISSUER").alias("issuer"),
            # As filed: "Put"/"Call" in some windows, "PUT"/"CALL" in others.
            pl.col("put_call").str.to_titlecase(),
            pl.col("VALUE").cast(pl.Float64, strict=False).alias("value"),
            pl.col("SSHPRNAMT").cast(pl.Float64, strict=False).alias("shares"),
        )
        .filter((pl.col("cusip").str.len_chars() == 9) & (pl.col("shares") > 0))
    )
    return _aggregate(options, subs, names, cusip_map, ["put_call"])


class ThirteenFBulkScraper(BaseScraper):
    source = "sec"
    dataset = "institutional_holdings"

    #: Which half of the INFOTABLE to emit. The two are a partition of the same
    #: rows — share positions and option positions — written to different
    #: tables because a put is not a holding and the holdings table's sort key
    #: cannot tell them apart.
    KINDS = {"holdings": ("institutional_holdings", "holdings_frame"),
             "options": ("institutional_option_positions", "options_frame")}

    def __init__(self, quarters: list[tuple[int, int]], cusip_map: dict[str, str] | None = None,
                 data_dir=None, kind: str = "holdings") -> None:
        super().__init__(data_dir)
        if kind not in self.KINDS:
            raise ValueError(f"unknown kind {kind!r} (holdings, options)")
        self.quarters = quarters
        self.cusip_map = cusip_map or {}
        self.kind = kind
        self.dataset = self.KINDS[kind][0]
        #: Windows asked for and not found.
        self.missing: list[tuple[int, int]] = []

    def bronze_dir(self, date: str) -> Path:
        # Kept apart from the per-filer crawl's bronze: same dataset, different
        # lineage, and one must not overwrite the other. Not keyed on `kind` —
        # both kinds read the same downloaded archives, and keying it would
        # download several GB twice.
        return self.data_dir / "bronze" / self.source / "13f_bulk" / f"dt={date}"

    def fetch(self, date: str) -> Path:
        bdir = self.bronze_dir(date)
        bdir.mkdir(parents=True, exist_ok=True)
        for year, quarter in self.quarters:
            name = window_name(year, quarter)
            target = bdir / name
            if target.exists():
                continue  # bronze is immutable; a re-run re-reads it
            blob = _download(f"{NEW_BASE}/{name}") or _download(f"{BASE}/{name}")
            if blob is None:
                self.missing.append((year, quarter))
                continue  # window not published yet
            target.write_bytes(blob)
        return bdir

    def parse(self, bronze_dir: Path) -> object:
        import zipfile

        import polars as pl

        from src.ingest import thirteenf_standing
        from src.ingest.thirteenf import resolve_amendments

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

                frame_fn = globals()[self.KINDS[self.kind][1]]
                submission = _tsv("SUBMISSION.tsv",
                                  ["ACCESSION_NUMBER", "FILING_DATE", "SUBMISSIONTYPE", "CIK",
                                   "PERIODOFREPORT"])
                coverpage = _tsv("COVERPAGE.tsv", ["ACCESSION_NUMBER", "FILINGMANAGER_NAME",
                                                   "ISAMENDMENT", "AMENDMENTTYPE"])
                infotable = _tsv("INFOTABLE.tsv",
                                 ["ACCESSION_NUMBER", "NAMEOFISSUER", "CUSIP", "VALUE",
                                  "SSHPRNAMT", "SSHPRNAMTTYPE", "PUTCALL"])
                # Restatements replace, NEW HOLDINGS amendments add, and a
                # table that is not the filer's own is dropped — before the
                # rows are summed, or an original and its restatement add up.
                foreign: list[dict] = []
                filings = window_filings(
                    submission, coverpage,
                    _tsv("SUMMARYPAGE.tsv",
                         ["ACCESSION_NUMBER", "TABLEENTRYTOTAL", "TABLEVALUETOTAL"]),
                    infotable, foreign)
                standing = {f["accession"] for f in resolve_amendments(filings)[0]}
                # Across windows too: the load leaves out what a later one replaced.
                thirteenf_standing.record(self.data_dir, filings)
                thirteenf_standing.record_same_day(self.data_dir, filings + foreign)
                frames.append(frame_fn(
                    submission.filter(pl.col("ACCESSION_NUMBER").is_in(list(standing))),
                    coverpage.select("ACCESSION_NUMBER", "FILINGMANAGER_NAME"),
                    infotable,
                    self.cusip_map,
                ))
        if not frames:
            return pl.DataFrame(schema=_SILVER_SCHEMA(self.kind))
        return pl.concat(frames)


def _SILVER_SCHEMA(kind: str = "holdings"):
    import polars as pl

    schema = {"holder_cik": pl.Int64, "holder_name": pl.Utf8, "symbol": pl.Utf8,
              "cusip": pl.Utf8, "issuer": pl.Utf8, "period_end": pl.Utf8}
    if kind == "options":
        schema["put_call"] = pl.Utf8
    schema |= {"shares": pl.Float64, "value": pl.Float64, "filed": pl.Utf8}
    return schema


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
                    data_dir=None, kind: str = "holdings") -> int:  # pragma: no cover - network + GBs
    from datetime import UTC, datetime

    as_of = as_of or datetime.now(UTC).date().isoformat()
    quarters = quarters or recent_quarters(4)
    scraper = ThirteenFBulkScraper(quarters, cusip_map=cusip_map, data_dir=data_dir,
                                   kind=kind)
    # `fetch` is a no-op when bronze already holds the window, so running both
    # kinds costs one download.
    bronze = scraper.fetch(as_of)
    df = scraper.parse(bronze)
    scraper.write_silver(df, as_of)
    n = len(df)
    if kind == "holdings":
        # The option positions, from the same archives: nothing scheduled read
        # them, so they moved only when someone ran this by hand.
        del df
        options = ThirteenFBulkScraper(quarters, cusip_map=cusip_map, data_dir=data_dir, kind="options")
        options.write_silver(options.parse(bronze), as_of)
    today = datetime.now(UTC).date()
    if late := [q for q in scraper.missing if (today - window_end(*q)).days > OVERDUE_DAYS]:
        # After the write, so what was found is kept.
        raise RuntimeError(f"13F windows closed over {OVERDUE_DAYS} days ago and not found: {late}")
    return n


if __name__ == "__main__":  # pragma: no cover - operator entry point
    import sys

    from src.db import pg

    args = sys.argv[1:]
    quarters = [(int(a[:4]), int(a[-1])) for a in args] if args else recent_quarters(4)
    with pg.connect() as conn:
        cmap = pg.cusip_map(conn)
    print(f"quarters: {quarters} | cusip_map: {len(cmap)}")
    print(f"rows -> silver: {ingest_bulk_13f(quarters, cusip_map=cmap)}")
