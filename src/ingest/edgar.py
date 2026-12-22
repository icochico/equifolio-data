"""EDGAR fundamentals scraper: companyfacts -> bronze (raw JSON) -> silver
(standardized financials_std rows via the normalization core).

companyfacts is full-history, so `date` is just the run/partition date; the raw
payload is stored immutably in bronze and re-parsed from there if the map changes.
polars is imported lazily (only at parse/write) so the module stays import-light.
"""
from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path
from statistics import median
from typing import TYPE_CHECKING

from src.ingest.base import BaseScraper
from src.transform import normalize, proforma_revenue

if TYPE_CHECKING:
    import polars as pl


class EdgarFundamentalsScraper(BaseScraper):
    source = "edgar"
    dataset = "financials_std"

    def __init__(self, cik: str, symbol: str | None = None, data_dir=None) -> None:
        super().__init__(data_dir)
        self.cik = str(cik).zfill(10)
        self.symbol = (symbol or "").upper()

    def fetch(self, date: str) -> Path:
        bdir = self.bronze_dir(date)
        bdir.mkdir(parents=True, exist_ok=True)
        cf = normalize._fetch(self.cik)
        (bdir / f"CIK{self.cik}.json").write_text(json.dumps(cf))
        return bdir

    def parse(self, bronze_dir: Path) -> "pl.DataFrame":
        # read THIS company's file — the bronze dir accumulates all CIKs in a batch,
        # so globbing the first would read another company's facts.
        raw = json.loads((bronze_dir / f"CIK{self.cik}.json").read_text())
        rows = normalize.standardize_company(raw)
        for r in rows:  # stamp the ticker + CIK so metrics key on symbol
            r["symbol"] = self.symbol
            r["cik"] = int(self.cik)
        import polars as pl  # lazy

        return pl.DataFrame(rows)


#: Forms whose filing can change a company's XBRL companyfacts: periodic
#: reports, their amendments, and registration statements that carry audited
#: financials. 8-K is left out: its XBRL is the cover page, and earnings
#: releases are ingested separately (`earnings_release`).
XBRL_FORMS = frozenset(
    f"{base}{amend}"
    for base in ("10-K", "10-Q", "10-KT", "10-QT", "20-F", "40-F", "6-K",
                 "S-1", "S-4", "F-1", "F-4")
    for amend in ("", "/A")
)


#: The periodic reports whose statements companyfacts carries, and so the ones
#: worth backstopping from the filing itself when it does not.
PERIODIC_FORMS = frozenset(f"{b}{a}" for b in ("10-K", "10-Q", "10-KT", "10-QT", "20-F", "40-F")
                           for a in ("", "/A"))


def periodic_filings(since: date, until: date, fetch=None,
                     forms: frozenset[str] = XBRL_FORMS) -> dict[str, list[dict]] | None:
    """Filings of `forms` in [since, until] from the EDGAR daily index, by CIK
    (zero-padded): `{cik: [{accession, filed, form}]}`. `None` when any day's
    index cannot be read, so a caller never mistakes an outage for a quiet day."""
    from datetime import timedelta

    from src.ingest import daily_index

    fetch = fetch or daily_index.fetch_daily_index_strict
    out: dict[str, list[dict]] = {}
    d = since
    while d <= until:
        rows = fetch(d)
        if rows is None:
            return None
        for r in rows:
            if r["form"].upper() in forms:
                ymd = r.get("date", "")
                filed = f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:8]}" if len(ymd) == 8 else d.isoformat()
                out.setdefault(r["cik"].zfill(10), []).append(
                    {"accession": r["accession"], "filed": filed, "form": r["form"].upper()})
        d += timedelta(days=1)
    return out


def changed_ciks(since: date, until: date, fetch=None) -> set[str] | None:
    """CIKs (zero-padded) that filed an XBRL-bearing form in [since, until].

    One daily-index request per day instead of one companyfacts request per
    company: a nightly run then fetches the few hundred filers that changed
    rather than all ~10,000. Returns `None` when any day's index cannot be read,
    so the caller falls back to the full scan instead of skipping filers."""
    filings = periodic_filings(since, until, fetch)
    return None if filings is None else set(filings)


BULK_COMPANYFACTS_URL = "https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip"


#: Drops in a row that receive nothing before the bulk download gives up. A
#: resume that received bytes resets the count.
BULK_RESUME_ATTEMPTS = 5


def _download_resuming(tmp: Path, user_agent: str) -> tuple[int, int | None]:
    """Fetch the bulk archive to `tmp`, resuming each drop with a Range request
    from the bytes already written. Returns (bytes written, expected size)."""
    import shutil
    import time
    import urllib.request

    from src.ingest import sec

    expected: int | None = None
    stalls = 0
    with open(tmp, "ab") as out:
        while expected is None or out.tell() < expected:
            have = out.tell()
            headers = {"User-Agent": user_agent, **({"Range": f"bytes={have}-"} if have else {})}
            sec._throttle()
            try:
                req = urllib.request.Request(BULK_COMPANYFACTS_URL, headers=headers)
                with urllib.request.urlopen(req, timeout=600) as r:  # noqa: S310
                    if have and getattr(r, "status", 200) != 206:
                        # The range was ignored: the body is the whole file again.
                        out.seek(0)
                        out.truncate()
                        have = 0
                    length = r.headers.get("Content-Length")
                    if expected is None and length:
                        expected = have + int(length)
                    shutil.copyfileobj(r, out, length=1 << 20)
            except OSError as e:
                print(f"[edgar] bulk companyfacts dropped at {out.tell():,} bytes ({e})",
                      flush=True)
            out.flush()
            if expected is None:
                break
            if out.tell() >= expected:
                break
            stalls = 0 if out.tell() > have else stalls + 1
            if stalls > BULK_RESUME_ATTEMPTS:
                break
            print(f"[edgar] bulk companyfacts short at {out.tell():,} of {expected:,} bytes; "
                  "resuming", flush=True)
            if stalls:
                time.sleep(min(60, 2 ** stalls))
        return out.tell(), expected


def bulk_companyfacts(data_dir=None, max_age_hours: float = 20.0):
    """The SEC's nightly companyfacts archive, downloaded once and reused.

    Every company's companyfacts in one file (~1.3 GB): one request where the
    per-company API takes ~10,000. Streamed to disk rather than read into memory.
    Returns a `fetch(cik) -> dict` reading members from the archive, raising
    KeyError for a CIK the archive does not carry (the caller skips it, exactly
    as it skips a failed API fetch)."""
    import os
    import time
    import zipfile

    from src.ingest import sec

    root = Path(data_dir or os.environ.get("DATA_DIR", "./data")) / "bulk"
    root.mkdir(parents=True, exist_ok=True)
    path = root / "companyfacts.zip"
    # A file that is not a whole archive is never fresh, however new.
    fresh = (path.exists() and time.time() - path.stat().st_mtime < max_age_hours * 3600
             and zipfile.is_zipfile(path))
    if not fresh:
        tmp = path.with_suffix(".zip.part")
        tmp.unlink(missing_ok=True)
        got, expected = _download_resuming(tmp, os.environ.get("SEC_USER_AGENT", sec.UA))
        # A connection SEC closes early ends a read without an error: on 9
        # December 2026 218 MB of the 1.4 GB archive replaced the good one,
        # and the next try stopped at 1.27 GB. Each drop is resumed; a file
        # still short, or not an archive, never replaces the one there.
        if (expected and got != expected) or not zipfile.is_zipfile(tmp):
            tmp.unlink(missing_ok=True)
            raise OSError(f"bulk companyfacts download incomplete: "
                          f"{got:,} of {expected or '?'} bytes")
        tmp.replace(path)
        print(f"[edgar] bulk companyfacts downloaded ({path.stat().st_size / 1e9:.2f} GB)", flush=True)
    archive = zipfile.ZipFile(path)
    members = set(archive.namelist())

    def fetch(cik: str) -> dict:
        name = f"CIK{str(cik).zfill(10)}.json"
        if name not in members:
            raise KeyError(name)
        return json.loads(archive.read(name))

    return fetch


#: Former CIKs of a filer that re-registered — a redomicile or a new holding
#: company — whose filings are the same business's history. Marvell
#: Technology, Inc. (1835632) took over from Marvell Technology Group Ltd
#: (1058057) in April 2021; read alone, the new CIK's history began with the
#: comparatives in its first 10-K; Exxon's, from June 2026, at two quarters,
#: with no trailing year and so no P/E. Curated: a CIK change is just as often a
#: different business (a spin-off, an acquirer), where splicing would be wrong.
#: Found by scripts/find_successors.py, which matches the figures themselves.
PREDECESSORS: dict[str, list[str]] = {
    "0001835632": ["0001058057"],  # Marvell
    "0001902733": ["0001566895"],  # nCino
    "0001915657": ["0000048039"],  # HF Sinclair
    "0001930419": ["0001087022"],  # ALR Technologies SG
    "0001937653": ["0001403752"],  # Zymeworks
    "0001943802": ["0001769267"],  # First Seacoast Bancorp
    "0001946746": ["0001586495"],  # LEET
    "0001953021": ["0001036848"],  # Mega Matrix
    "0001958086": ["0001000229"],  # Core Laboratories
    "0001958713": ["0001491487"],  # NFT Ltd, once Takung Art
    "0001962738": ["0000895051"],  # CASI Pharmaceuticals
    "0001971213": ["0000912752"],  # Sinclair
    "0001973832": ["0001067428"],  # AngloGold Ashanti
    "0001981535": ["0001025561"],  # SharpLink
    "0001981792": ["0001498828"],  # Howard Hughes
    "0001992243": ["0001844224"],  # T1 Energy
    "0001993004": ["0000073088"],  # NorthWestern Energy Group
    "0001993727": ["0000896494"],  # Senstar Technologies
    "0001996862": ["0001144519"],  # Bunge
    "0001999001": ["0000811532"],  # Six Flags, from Cedar Fair
    "0002007919": ["0001739614"],  # Inhibrx Biosciences
    "0002011641": ["0001832433"],  # Ferguson Enterprises
    "0002012383": ["0001364742"],  # BlackRock
    "0002013745": ["0001340122"],  # Calumet
    "0002020795": ["0001620280"],  # Uniti Group
    "0002024218": ["0001549922"],  # Summit Midstream
    "0002037400": ["0001157762"],  # China Automotive Systems
    "0002041610": ["0000813828"],  # Paramount Skydance
    "0002059653": ["0001341318"],  # Lake Shore Bancorp
    "0002064307": ["0001822250"],  # ContextLogic Holdings
    "0002074176": ["0001602065"],  # Viper Energy
    "0002081043": ["0001840904"],  # AtaiBeckley
    "0002110423": ["0001631282"],  # Datasea Intelligent Technology
    "0002115119": ["0001723596"],  # Columbia Financial
    "0002115436": ["0000034088"],  # ExxonMobil Holdings
    "0002119322": ["0001438231"],  # Digimarc
    "0002124478": ["0001978528"],  # Smart Kreate Group
    "0002126198": ["0001575828"],  # Expro
    "0002136387": ["0001862461"],  # Real REMAX Group
    "0002152623": ["0001593538"],  # Navient
}

#: A former CIK's companyfacts in bronze. Not `CIK*.json`, which a reparse
#: reads as a filer of its own.
FORMER_PREFIX = "FORMER-CIK"


def _with_predecessors(std: list[dict], cik: str, fetch, fx=None) -> list[dict]:
    """`std` plus the former CIKs' periods it does not report itself.

    The current filer's figure stands wherever both report a period: its
    comparatives are the restated ones. A former CIK that cannot be fetched
    costs nothing but its own years.

    A former filer often lives on as a subsidiary that still reports, its shares
    all held by the new parent, so nothing of it counts from the current filer's
    first cover page on. And where the shares were exchanged at some other rate
    than one for one, as when a mutual holding company converts, its per-share
    figures and counts are on a basis of their own and are left out."""
    have = {(r["field"], r["period_end"], r["period_type"]): r["value"] for r in std}
    taken_over = min((r["period_end"] for r in std if r["field"] == "shares_outstanding"), default="9999")
    out = list(std)
    for old in PREDECESSORS.get(cik, []):
        try:
            rows = normalize.standardize_company(fetch(old), fx=fx)
        except Exception:  # noqa: BLE001 - the current filer's rows still stand
            continue
        by_share = normalize._PER_SHARE_FIELDS | {"shares_outstanding"}
        both = [(r["value"], have[k]) for r in rows if r["field"] in ("shares_basic", "shares_diluted")
                and (k := (r["field"], r["period_end"], r["period_type"])) in have]
        other_basis = bool(both) and not 0.95 <= median(a / b if b else 1.0 for a, b in both) <= 1.05
        for r in rows:
            key = (r["field"], r["period_end"], r["period_type"])
            if r["period_end"] >= taken_over or (other_basis and r["field"] in by_share):
                continue
            if key not in have:
                have[key] = r["value"]
                out.append({**r, "tag": f"{r.get('tag', '')} [CIK {int(old)}]"})
    return out


def ingest_fundamentals(symbols: list[dict], as_of: str, state: dict[str, str] | None = None,
                        data_dir=None, chunk_size: int = 250, keep_bronze: bool = True,
                        full_rebuild: bool = False, fx=None,
                        fetch=None,
                        supplements: dict[str, list[dict]] | None = None) -> tuple[int, list[str], dict[str, str]]:
    """Batch EDGAR ingest -> financials_std silver partition.

    `fx` translates foreign filers into USD; without it they are skipped rather
    than recorded in the wrong currency (see transform/fx.py).

    `symbols` is [{cik, ticker}]. For each, fetch companyfacts and standardize;
    include a company ONLY if its latest filing is newer than `state[ticker]`
    (change detection -> incremental load + compute).

    Rows are flushed to `part-NNNN.parquet` every `chunk_size` companies so memory
    stays bounded — a full ~10k-symbol universe would otherwise hold millions of
    row dicts (multiple GB) before the single write. `keep_bronze=False` skips
    persisting the raw companyfacts JSON (~1.7MB/company, ~17GB per universe run)
    for disk-constrained hosts.

    Returns (row_count, changed_symbols, new_state {ticker: latest_filed})."""
    import os

    import polars as pl

    state = state or {}
    root = Path(data_dir or os.environ.get("DATA_DIR", "./data"))
    bronze = root / "bronze" / "edgar" / "financials_std" / f"dt={as_of}"
    if keep_bronze:
        bronze.mkdir(parents=True, exist_ok=True)
    outdir = root / "silver" / "financials_std" / f"dt={as_of}"
    outdir.mkdir(parents=True, exist_ok=True)
    # Only an EXPLICIT full rebuild may clear the partition. This must not be
    # inferred from `state` being empty: the real-time poller passes state={} to
    # force a re-fetch of a handful of filers, and treating that as a full rebuild
    # wiped the whole partition every 5 minutes. A partial run only ever ADDS parts.
    if full_rebuild:
        for stale in outdir.glob("*.parquet"):
            stale.unlink()
    run_tag = "full" if full_rebuild else datetime.now(UTC).strftime("%H%M%S")

    rows: list[dict] = []
    changed: list[str] = []
    new_state: dict[str, str] = {}
    pf_rows: list[dict] = []
    total = 0
    parts = 0

    def flush() -> None:
        nonlocal rows, total, parts
        if not rows:
            return
        pl.DataFrame(rows).write_parquet(outdir / f"part-{run_tag}-{parts:04d}.parquet")
        total += len(rows)
        parts += 1
        rows = []

    for i, s in enumerate(symbols, 1):
        cik = str(s["cik"]).zfill(10)
        tkr = str(s["ticker"]).upper()
        try:
            cf = (fetch or normalize._fetch)(cik)
        except Exception:  # noqa: BLE001 - one company's fetch failure isn't fatal
            continue
        # Periodic filings companyfacts has not taken in (see filing_xbrl):
        # read from the filing itself rather than wait for, or never get, them.
        wanted = [f for f in (supplements or {}).get(cik, []) if f["form"] in PERIODIC_FORMS]
        if wanted:
            from src.ingest import filing_xbrl

            added = filing_xbrl.supplement(cf, cik, wanted)
            if added:
                print(f"[edgar] {tkr}: {len(added)} filing(s) read from the instance "
                      f"(not in companyfacts): {', '.join(added)}", flush=True)
            # A new periodic filing whose cover share count companyfacts left
            # out (it drops the per-class counts of a multi-class filer).
            if filing_xbrl.add_cover_shares(cf, cik):
                print(f"[edgar] {tkr}: cover share count read from the filing", flush=True)
        # Balance-sheet debt stated only per kind of debt (TeraWulf from June
        # 2026), which companyfacts drops. Every run, not only for new filings:
        # companyfacts is fetched afresh, and the per-filing result is kept.
        # A filing read afresh (first run, a read that failed before, a new
        # extraction version) is a change even with nothing newly filed:
        # TeraWulf's June and September 10-Qs were in the watermark, and the
        # lines read from them were dropped as "unchanged". A per-kind failure
        # only costs the per-kind lines: a truncated cache file had raised out
        # of the loop and stopped every later company, on every run.
        from src.ingest import filing_xbrl

        fresh_debt = 0
        try:
            by_type = filing_xbrl.add_debt_by_type(
                cf, cik, root / "bronze" / "edgar" / "debt_by_type")
            fresh_debt = by_type.fresh
            if by_type.points:
                print(f"[edgar] {tkr}: debt stated per kind read from the filing "
                      f"({by_type.fresh} of {by_type.points} points new)", flush=True)
        except Exception as e:  # noqa: BLE001 - never blocks normalization
            print(f"[edgar] {tkr}: per-kind debt skipped ({type(e).__name__}: {e})", flush=True)
        std = normalize.standardize_company(cf, fx=fx)
        if not std:
            del cf
            continue
        # Change detection reads the current filer's own filings only.
        max_filed = max((r["filed"] for r in std if r.get("filed")), default="")
        unchanged = bool(max_filed) and max_filed <= state.get(tkr, "") and not fresh_debt
        if not unchanged and cik in PREDECESSORS:
            def fetch_former(old: str) -> dict:
                former = (fetch or normalize._fetch)(old)
                if keep_bronze:  # beside the filer's own, for a reparse to read
                    (bronze / f"{FORMER_PREFIX}{old}.json").write_text(json.dumps(former))
                return former
            std = _with_predecessors(std, cik, fetch_former, fx)

        # Bronze is written only for a company that actually filed something.
        #
        # This used to happen before the check below, so a full-universe run
        # stored all ~7,000 companyfacts payloads again whether or not anything
        # had changed — companyfacts is cumulative, so each copy was a near
        # superset of the last. Nine such runs left 52,252 files and 86 GB of
        # duplicates against 12 GB of distinct content. The change detection
        # already existed; it simply ran one step too late.
        if keep_bronze and not unchanged:
            (bronze / f"CIK{cik}.json").write_text(json.dumps(cf))
        if not unchanged:
            # Read from the raw payload: normalisation keeps one filing per
            # period, and a pro forma pair must come from a single filing.
            pf_rows += [{"symbol": tkr, "cik": int(cik), **p} for p in proforma_revenue.pairs(cf)]
        del cf                                  # release the (large) raw payload
        if unchanged:
            continue  # nothing filed since we last ingested this company
        for r in std:
            r["symbol"], r["cik"] = tkr, int(cik)
        rows += std
        changed.append(tkr)
        if max_filed:
            new_state[tkr] = max_filed
        if i % chunk_size == 0:
            flush()

    flush()
    proforma_revenue.write_silver(pf_rows, root, as_of, tag=run_tag)
    if parts == 0 and full_rebuild:
        # a full rebuild with nothing to emit still needs an (empty) partition
        pl.DataFrame(rows).write_parquet(outdir / "part-full-0000.parquet")
    return total, changed, new_state
