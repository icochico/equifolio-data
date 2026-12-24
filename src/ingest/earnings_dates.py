"""Earnings dates from SEC filings: when each quarter's results came out, and
when the next are expected.

The dashboard's earnings calendar came from Finnhub and Yahoo — neither
licensed for resale — and was wrong where it mattered: Micron carried two
dates nine days apart, and Microsoft, Alphabet, Meta and AMD had no upcoming
date at all. The facts it needs are filed with the SEC:

* **Reported.** A company announcing results furnishes the press release on
  Form 8-K under Item 2.02, "Results of Operations and Financial Condition",
  minutes after it crosses the wire. EDGAR stamps the acceptance to the second,
  which dates the release and says whether it came before the open, during
  the session or after the close. A company that issues no release makes its
  results public in the 10-Q or 10-K itself, and that filing is the date.
* **Expected.** Companies keep to a rhythm: the same quarter a year ago, the
  same number of days after the period end, on the same weekday. A projected
  date carries that basis. It is an estimate, labelled as one — a confirmed
  date is announced by press release, which is not a filing, and no
  public-domain source carries it.

Both are derived from public-domain filings, so both may be resold.

History comes from the SEC's nightly bulk submissions archive (one download,
every filer); between those, the companies due to report are refreshed one
submissions document each.

CLI:
    python -m src.ingest.earnings_dates bulk        # full rebuild from the archive
    python -m src.ingest.earnings_dates due         # refresh companies due now
    python -m src.ingest.earnings_dates backtest    # projection accuracy
"""
from __future__ import annotations

import json
import os
import re
import zipfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
BULK_URL = "https://www.sec.gov/Archives/edgar/daily-index/bulkdata/submissions.zip"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"

#: Forms that report a fiscal period. Amendments are left out: an amended
#: 10-Q restates a quarter whose results were public months earlier.
PERIODIC = {"10-Q", "10-K", "10-KT", "20-F", "40-F"}
ANNUAL = {"10-K", "10-KT", "20-F", "40-F"}
#: How long after a period end its results can still be the release for it.
RELEASE_WINDOW_DAYS = 120
#: A company silent for longer than this has stopped reporting (acquired,
#: delisted, deregistered) and gets no projection.
DORMANT_DAYS = 400
#: How long after a period end a foreign filer's results 6-K can still be its
#: release: a smaller one publishes its annual results four months on.
SIXK_WINDOW_DAYS = 150
#: How far back a foreign filer's 6-Ks are classified: enough for its last
#: four releases and the same quarter a year before them.
SIXK_SINCE_DAYS = 520

_OPEN = 9 * 60 + 30
_CLOSE = 16 * 60
_BULK_NAME = re.compile(r"CIK(\d{10})(?:-submissions-\d+)?\.json$")


# ---------------------------------------------------------------------------
# Parsing (pure)

def accepted_et(stamp: str) -> datetime | None:
    """EDGAR's acceptanceDateTime, which is UTC, as naive US Eastern time."""
    if not stamp:
        return None
    try:
        t = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=UTC)
    return t.astimezone(ET).replace(tzinfo=None)


def session(t: datetime) -> str:
    """Before the open, during market hours, or after the close (Eastern)."""
    m = t.hour * 60 + t.minute
    return "bmo" if m < _OPEN else "amc" if m >= _CLOSE else "dmh"


def filings(cols: dict) -> list[dict]:
    """The filings that matter here, from one columnar submissions block.

    `cols` is `filings.recent` of a submissions document, or a whole
    `-submissions-NNN.json` page, which has the same columns at top level.
    """
    n = len(cols.get("form") or [])

    def col(k):
        v = cols.get(k) or []
        return v if len(v) == n else [""] * n

    form, filed, report = col("form"), col("filingDate"), col("reportDate")
    accepted, items, acc = col("acceptanceDateTime"), col("items"), col("accessionNumber")
    out = []
    for i in range(n):
        f = form[i]
        if f in PERIODIC or f == "6-K" or (f == "8-K" and "2.02" in str(items[i] or "").split(",")):
            out.append({"form": f, "filed": filed[i], "report": report[i],
                        "accepted": accepted[i], "accession": acc[i]})
    return out


# ---------------------------------------------------------------------------
# Pairing releases with periods (pure)

def _when(r: dict) -> datetime | None:
    t = accepted_et(r.get("accepted") or "")
    if t is None and r.get("filed"):
        t = datetime.fromisoformat(r["filed"])
    return t


def _replace_year(d: date, year: int) -> date:
    try:
        return d.replace(year=year)
    except ValueError:        # 29 February
        return d.replace(year=year, day=28)


def _month_end(d: date) -> bool:
    return (d + timedelta(days=1)).day == 1


def _add_months_end(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    first_next = date(d.year + y + (m + 1) // 12, (m + 1) % 12 + 1, 1)
    return first_next - timedelta(days=1)


def same_quarter(a: date, b: date, tolerance: int = 12) -> bool:
    """Whether two period ends are the same fiscal quarter in different years."""
    diff = abs((a - _replace_year(b, a.year)).days)
    return min(diff, 365 - diff) <= tolerance


def next_year_period(p: date, history: list[date]) -> date:
    """The period end one fiscal year after `p`.

    Calendar filers end on a month end. A 52/53-week filer ends on a fixed
    weekday nearest a fixed date, so a year is 364 days, or 371 once every five
    or six years. Which one is read from the history of the same quarter: its
    period ends straddle the anchor date, and the candidate nearer the middle
    of that spread is the one the company's rule picks. Micron's fiscal year
    ends on the Thursday nearest 31 August — 28 August 2025, then 3 September
    2026, not 27 August.
    """
    same = [d for d in history if same_quarter(d, p)] or [p]
    # The latest two decide: a 52/53-week year end moves a weekday each year, so
    # it never falls on the month end twice running. Older years may predate a
    # change of calendar (TransMedics' 2019 Saturdays).
    if all(_month_end(d) for d in sorted(same)[-2:]):
        return _add_months_end(p, 12)
    offsets = [(d - _replace_year(p, d.year)).days for d in same]
    centre = _replace_year(p, p.year + 1) + timedelta(days=(min(offsets) + max(offsets)) / 2)
    short, long_ = p + timedelta(days=364), p + timedelta(days=371)
    return long_ if abs((long_ - centre).days) < abs((short - centre).days) else short


def _next_period(periods: list[date]) -> date:
    """The quarter after the last one, for a release whose report is not filed."""
    last = periods[-1]
    year_ago = [p for p in periods if 350 <= (last - p).days <= 380]
    if len(periods) >= 4 and year_ago:
        # Three quarters before the last, a year on: keeps 52/53-week rhythm.
        base = periods[-4]
        if 250 <= (last - base).days <= 290:
            return next_year_period(base, periods)
    return _add_months_end(last, 3) if _month_end(last) else last + timedelta(days=91)


def releases(rows: list[dict], six_k: dict[str, date] | None = None) -> list[dict]:
    """One release per reported period, oldest first.

    For each period a 10-Q or 10-K reports, the release is the Item 2.02 8-K
    accepted after the period ended and no later than the day after the report
    itself. When there are several — a preliminary announcement in January,
    full results in February — the last one is the results. With none, the
    periodic report is the release.

    `six_k` maps a foreign filer's results 6-Ks to the period each reports
    (`sixk_releases`). Its quarters and half years have no periodic report, so
    each is a release of its own; its year's release is the results 6-K, not
    the 20-F filed months later.
    """
    periodic: dict[date, dict] = {}
    for r in rows:
        if r["form"] not in PERIODIC or not r.get("report"):
            continue
        try:
            p = date.fromisoformat(r["report"][:10])
        except ValueError:
            continue
        t = _when(r)
        if t is None:
            continue
        if p not in periodic or t < periodic[p]["_t"]:
            periodic[p] = {**r, "_t": t}
    eightks = sorted((t, r) for r in rows if r["form"] == "8-K" and (t := _when(r)) is not None)
    used: set[str] = set()
    out: list[dict] = []
    for p in sorted(periodic):
        f = periodic[p]
        cands = [(t, r) for t, r in eightks
                 if r["accession"] not in used
                 and p < t.date() <= f["_t"].date() + timedelta(days=1)
                 and (t.date() - p).days <= RELEASE_WINDOW_DAYS]
        t, r = cands[-1] if cands else (f["_t"], f)
        used.add(r["accession"])
        out.append({"period_end": p, "annual": f["form"] in ANNUAL, "released_at": t,
                    "session": session(t), "accession": r["accession"], "form": r["form"],
                    "inferred_period": False})
    # Results out, report not yet filed: the newest quarter.
    if out:
        periods = [r["period_end"] for r in out]
        nxt = _next_period(periods)
        late = [(t, r) for t, r in eightks
                if r["accession"] not in used and t > out[-1]["released_at"]
                and 0 < (t.date() - nxt).days <= RELEASE_WINDOW_DAYS]
        if late:
            t, r = late[-1]
            year_ago = [x for x in out if same_quarter(x["period_end"], nxt)]
            out.append({"period_end": nxt, "annual": bool(year_ago and year_ago[-1]["annual"]),
                        "released_at": t, "session": session(t), "accession": r["accession"],
                        "form": r["form"], "inferred_period": True})
    if six_k:
        out = _with_six_k(out, rows, six_k)
    return out


def _with_six_k(out: list[dict], rows: list[dict], six_k: dict[str, date]) -> list[dict]:
    """`releases` with a foreign filer's results 6-Ks: the first one for each
    period is its release (a later 6-K for the same period is the interim
    report or annual accounts that follow the announcement)."""
    first: dict[date, tuple[datetime, dict]] = {}
    for r in rows:
        p = six_k.get(r["accession"]) if r["form"] == "6-K" else None
        t = _when(r) if p else None
        if t is None or not 0 < (t.date() - p).days <= SIXK_WINDOW_DAYS:
            continue
        if p not in first or t < first[p][0]:
            first[p] = (t, r)
    annual_ends = [x["period_end"] for x in out if x["annual"]]
    for p, (t, r) in sorted(first.items()):
        row = {"released_at": t, "session": session(t), "accession": r["accession"],
               "form": "6-K", "inferred_period": False}
        same = [x for x in out if abs((x["period_end"] - p).days) <= 12]
        if same:
            if t < same[0]["released_at"]:
                same[0].update(row)
            continue
        out.append({"period_end": p, "annual": any(same_quarter(a, p) for a in annual_ends), **row})
    return sorted(out, key=lambda x: x["period_end"])


# ---------------------------------------------------------------------------
# Projection (pure)

def _on_weekday(d: date, weekday: int) -> date:
    """The date nearest `d` that falls on `weekday` (ties go later)."""
    ahead = (weekday - d.weekday()) % 7
    return d + timedelta(days=ahead) if ahead <= 3 else d - timedelta(days=7 - ahead)


def _expected(prev: dict, period: date) -> date:
    lag = (prev["released_at"].date() - prev["period_end"]).days
    return _on_weekday(period + timedelta(days=lag), prev["released_at"].weekday())


def project(rels: list[dict], today: date, horizon_days: int = 200) -> list[dict]:
    """Expected releases for the periods not yet reported, soonest first.

    Each is the same quarter a year earlier carried forward: its period end one
    fiscal year on, released the same number of days after, on the same
    weekday, in the same session. A company with less than a year of history
    gets its next quarter at its latest reporting lag instead.
    """
    if not rels:
        return []
    last = rels[-1]
    if (today - last["released_at"].date()).days > DORMANT_DAYS:
        return []
    history = [r["period_end"] for r in rels]
    out = []
    for prev in rels[-4:]:
        p = next_year_period(prev["period_end"], history)
        if p <= last["period_end"] + timedelta(days=20):
            continue
        exp = _expected(prev, p)
        if (exp - today).days > horizon_days:
            continue
        out.append({"period_end": p, "annual": prev["annual"], "expected": exp,
                    "session": prev["session"], "method": "same_quarter",
                    "basis_period_end": prev["period_end"],
                    "basis_released": prev["released_at"].date()})
    if not out and len(rels) < 4:
        # Under a year of history: the next quarter at the latest quarterly
        # lag. Not the median — a new listing's first release trails its IPO
        # (Cerebras reported its March quarter 83 days out, its June quarter
        # 43), and the median of the two put its September quarter in December.
        p = _next_period(history)
        quarterly = [r for r in rels if not r["annual"]] or rels
        lag = (quarterly[-1]["released_at"].date() - quarterly[-1]["period_end"]).days
        exp = _on_weekday(p + timedelta(days=lag), last["released_at"].weekday())
        if (exp - today).days <= horizon_days:
            out.append({"period_end": p, "annual": False, "expected": exp,
                        "session": last["session"],
                        "method": "latest_lag", "basis_period_end": last["period_end"],
                        "basis_released": last["released_at"].date()})
    return sorted(out, key=lambda r: r["expected"])


def backtest(rels: list[dict]) -> list[int]:
    """Days by which each release missed the projection a year earlier would
    have made (positive: later than projected). Uses only what was known then."""
    errors = []
    for i, r in enumerate(rels):
        if r["inferred_period"]:
            continue
        prior = rels[:i]
        prev = [x for x in prior if same_quarter(x["period_end"], r["period_end"])
                and 350 <= (r["period_end"] - x["period_end"]).days <= 380]
        if not prev:
            continue
        p = next_year_period(prev[-1]["period_end"], [x["period_end"] for x in prior])
        errors.append((r["released_at"].date() - _expected(prev[-1], p)).days)
    return errors


# ---------------------------------------------------------------------------
# Rows (pure)

def rows_for(cik: int, symbols: list[str], filing_rows: list[dict], today: date,
             computed_at: str, six_k: dict[str, date] | None = None,
             ) -> tuple[list[dict], list[dict]]:
    """(release rows, projection rows) for one filer, one per ticker."""
    rels = releases(filing_rows, six_k)
    proj = project(rels, today)
    rel_rows, proj_rows = [], []
    for sym in symbols:
        for r in rels:
            rel_rows.append({
                "symbol": sym, "cik": cik, "period_end": r["period_end"].isoformat(),
                "fiscal_period": "FY" if r["annual"] else "Q",
                "released_at": r["released_at"].isoformat(sep=" ", timespec="seconds"),
                "release_date": r["released_at"].date().isoformat(), "session": r["session"],
                "form": r["form"], "accession": r["accession"],
                "inferred_period": int(r["inferred_period"]), "computed_at": computed_at})
        for p in proj:
            proj_rows.append({
                "symbol": sym, "cik": cik, "period_end": p["period_end"].isoformat(),
                "fiscal_period": "FY" if p["annual"] else "Q",
                "expected_date": p["expected"].isoformat(), "session": p["session"],
                "method": p["method"], "basis_period_end": p["basis_period_end"].isoformat(),
                "basis_released": p["basis_released"].isoformat(), "computed_at": computed_at})
    return rel_rows, proj_rows


# ---------------------------------------------------------------------------
# Sources (network)

def read_bulk(zip_path: Path, ciks: set[int],
              names: dict[int, str] | None = None) -> dict[int, list[dict]]:
    """Filing rows per filer from the bulk submissions archive; with `names`,
    each filer's company name too, from its main document."""
    out: dict[int, list[dict]] = {}
    with zipfile.ZipFile(zip_path) as zf:
        for name in zf.namelist():
            m = _BULK_NAME.search(name)
            if not m or int(m.group(1)) not in ciks:
                continue
            doc = json.loads(zf.read(name))
            cols = doc.get("filings", {}).get("recent", {}) if "filings" in doc else doc
            if names is not None and "filings" in doc and doc.get("name"):
                names[int(m.group(1))] = doc["name"]
            out.setdefault(int(m.group(1)), []).extend(filings(cols))
    return out


def _complete_zip(path: Path) -> bool:
    """Whether `path` is a whole zip: its central directory, at the very end of
    the file, reads. A download cut short fails this however large it is."""
    if not path.exists():
        return False
    try:
        with zipfile.ZipFile(path) as zf:
            return bool(zf.namelist())
    except (zipfile.BadZipFile, OSError):
        return False


def download_bulk(dest: Path, attempts: int = 3) -> Path:  # pragma: no cover - network
    """Stream the ~1.5 GB archive to disk (never into memory).

    A dropped connection does not always raise: the stream simply ends, and
    the first scheduled run saved 21 MB of 1.5 GB as the archive and failed
    reading it ("File is not a zip file"). The byte count is checked against
    Content-Length and the zip against its own directory before the file is
    kept; anything short is discarded and fetched again.
    """
    import shutil
    import time
    import urllib.request

    from src.ingest import sec

    dest.parent.mkdir(parents=True, exist_ok=True)
    if _complete_zip(dest):
        return dest
    dest.unlink(missing_ok=True)
    tmp = dest.with_suffix(".part")
    ua = os.environ.get("SEC_USER_AGENT", sec.UA)
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            req = urllib.request.Request(BULK_URL, headers={"User-Agent": ua})
            with urllib.request.urlopen(req, timeout=120) as resp, open(tmp, "wb") as fh:
                expected = int(resp.headers.get("Content-Length") or 0)
                shutil.copyfileobj(resp, fh, length=1 << 20)
            got = tmp.stat().st_size
            if expected and got != expected:
                raise OSError(f"archive cut short: {got:,} of {expected:,} bytes")
            if not _complete_zip(tmp):
                raise OSError("archive is not a complete zip")
            tmp.rename(dest)
            return dest
        except Exception as exc:  # noqa: BLE001 - retried, then raised
            last = exc
            tmp.unlink(missing_ok=True)
            time.sleep(30 * (attempt + 1))
    raise OSError(f"submissions archive download failed after {attempts} attempts: {last}")


def fetch_one(cik: int) -> tuple[str, list[dict]]:  # pragma: no cover - network
    """(company name, filing rows) from a filer's submissions document."""
    from src.ingest import sec

    doc = json.loads(sec.get_text(SUBMISSIONS_URL.format(cik=cik)))
    return doc.get("name", ""), filings(doc.get("filings", {}).get("recent", {}))


def _cik_symbols() -> dict[int, list[str]]:  # pragma: no cover - network
    from src.ingest.symbols import fetch_symbols

    out: dict[int, list[str]] = {}
    for r in fetch_symbols():
        if r.get("ticker") and r.get("cik"):
            out.setdefault(int(r["cik"]), []).append(r["ticker"].upper())
    return out


def _write(rel_rows: list[dict], proj_rows: list[dict], part: str, data_dir: str) -> None:
    import polars as pl

    for dataset, rows in (("earnings_releases", rel_rows), ("earnings_projections", proj_rows)):
        path = Path(data_dir) / "silver" / dataset / f"dt={part}" / "data.parquet"
        path.parent.mkdir(parents=True, exist_ok=True)
        pl.DataFrame(rows).write_parquet(path)


def build(by_cik: dict[int, list[dict]], cik_symbols: dict[int, list[str]], today: date,
          six_k: dict[int, dict[str, date]] | None = None) -> tuple[list[dict], list[dict]]:
    ts = datetime.now(UTC).replace(tzinfo=None).isoformat(sep=" ", timespec="seconds")
    rel_rows, proj_rows = [], []
    for cik, rows in by_cik.items():
        r, p = rows_for(cik, cik_symbols.get(cik, []), rows, today, ts, (six_k or {}).get(cik))
        rel_rows += r
        proj_rows += p
    return rel_rows, proj_rows


def prune_archives(root: Path, as_of: str) -> None:
    """Keep only the newest loose archive: each is the whole history again.

    A folder ops:archive-bronze has packed is a `.tar.zst` file beside them;
    taken for a folder, one failed every run from 16 November 2026, after the
    download and before the load. Those are left alone."""
    for old in root.glob("dt=*"):
        if old.is_dir() and old.name != f"dt={as_of}":
            for f in old.iterdir():
                f.unlink()
            old.rmdir()


def ingest_bulk(as_of: str, data_dir: str | None = None,
                ch=None) -> int:  # pragma: no cover - network
    """Every filer's release history and projections, from the nightly archive."""
    data_dir = data_dir or os.environ.get("DATA_DIR", "./data")
    root = Path(data_dir) / "bronze" / "sec" / "submissions"
    zip_path = download_bulk(root / f"dt={as_of}" / "submissions.zip")
    cik_symbols = _cik_symbols()
    names: dict[int, str] = {}
    by_cik = read_bulk(zip_path, set(cik_symbols), names=names)
    # The week's new 6-Ks are classified here, so a foreign filer not yet due
    # (its first quarter on file, or one reporting early) is still picked up.
    # With the filer's name: the classifier is told whose filing it reads.
    rel_rows, proj_rows = build(by_cik, cik_symbols, date.fromisoformat(as_of),
                                classify_six_k(by_cik, names, data_dir, date.fromisoformat(as_of)))
    _write(rel_rows, proj_rows, as_of, data_dir)
    prune_archives(root, as_of)
    if ch is not None:
        _load(ch, as_of)
    return len(rel_rows)


def classify_six_k(by_cik: dict[int, list[dict]], names: dict[int, str], data_dir: str,
                   today: date, workers: int = 6) -> dict[int, dict[str, date]]:  # pragma: no cover
    """Each foreign filer's results 6-Ks, asking Jev about the ones not yet
    cached. Without a TypeSafe key, the cached answers alone. Filers run side
    by side: Jev's answer, not the SEC's rate, is the slow part."""
    from concurrent.futures import ThreadPoolExecutor

    from src.ingest import sixk_releases

    client = sixk_releases.client()
    todo = [(cik, rows) for cik, rows in by_cik.items()
            if sixk_releases.fye_month(rows) is not None and any(r["form"] == "6-K" for r in rows)]

    def one(item):
        cik, rows = item
        try:
            answers = (sixk_releases.classify(cik, names.get(cik, ""), rows, data_dir, client,
                                              since=today - timedelta(days=SIXK_SINCE_DAYS))
                       if client else sixk_releases.cached(data_dir, cik))
        except Exception as exc:  # noqa: BLE001 - one filer must not stop the run
            print(f"[sixk-dates] {cik}: {str(exc)[:120]}", flush=True)
            answers = sixk_releases.cached(data_dir, cik)
        return cik, sixk_releases.releases_of(rows, answers)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return dict(pool.map(one, todo))


def due_ciks(ch, today: date) -> list[int]:  # pragma: no cover - needs ClickHouse
    """Filers expected to have reported by now and not yet seen to.

    Read as the calendar reads projections (`api.queries`): each symbol's
    newest run only, and no period already released. Every older run's
    projection, and the projection of a quarter since reported, stays on
    file, and each sent the evening refresh to fetch a filer with nothing due.
    """
    rows = ch.query(
        "SELECT DISTINCT p.cik FROM earnings_projections AS p FINAL "
        "INNER JOIN (SELECT symbol, max(computed_at) AS run "
        "            FROM earnings_projections GROUP BY symbol) AS n "
        "    ON n.symbol = p.symbol AND n.run = p.computed_at "
        "LEFT JOIN (SELECT symbol, max(period_end) AS last_p "
        "           FROM earnings_releases FINAL GROUP BY symbol) AS r "
        "    ON r.symbol = p.symbol "
        "WHERE p.expected_date BETWEEN {lo:Date} AND {hi:Date} "
        "  AND p.period_end > r.last_p + 20 "
        "ORDER BY p.cik",
        parameters={"lo": today - timedelta(days=30), "hi": today + timedelta(days=1)},
    ).result_rows
    return [int(r[0]) for r in rows]


def ingest_due(as_of: str, data_dir: str | None = None,
               ch=None) -> int:  # pragma: no cover - network
    """Refresh the filers due to report, one submissions document each.

    Run in the evening, after the after-close releases: a company that reported
    today moves from projected to reported the same night, and its next quarter
    is projected from the release just seen.
    """
    from src.cli import _ch_client

    data_dir = data_dir or os.environ.get("DATA_DIR", "./data")
    ch = ch or _ch_client()
    today = date.fromisoformat(as_of)
    cik_symbols = _cik_symbols()
    by_cik: dict[int, list[dict]] = {}
    names: dict[int, str] = {}
    for cik in due_ciks(ch, today):
        try:
            names[cik], by_cik[cik] = fetch_one(cik)
        except Exception:  # noqa: BLE001 - one filer must not stop the run
            continue
    rel_rows, proj_rows = build(by_cik, cik_symbols, today,
                                classify_six_k(by_cik, names, data_dir, today))
    part = f"{as_of}-due"
    _write(rel_rows, proj_rows, part, data_dir)
    _load(ch, part)
    return len(by_cik)


def ingest_foreign(as_of: str, data_dir: str | None = None,
                   ch=None) -> int:  # pragma: no cover - network
    """Rebuild every foreign filer's releases and projections with its 6-Ks."""
    from src.cli import _ch_client
    from src.ingest import sixk_releases

    data_dir = data_dir or os.environ.get("DATA_DIR", "./data")
    ch = ch or _ch_client()
    today = date.fromisoformat(as_of)
    root = Path(data_dir) / "bronze" / "sec" / "submissions"
    zips = sorted(root.glob("dt=*/submissions.zip"))
    cik_symbols = _cik_symbols()
    names: dict[int, str] = {}  # the archive's, until a fresh document replaces it
    archived = read_bulk(zips[-1], set(cik_symbols), names=names)
    foreign = [cik for cik, rows in archived.items()
               if sixk_releases.fye_month(rows) is not None
               and any(r["form"] == "6-K" for r in rows)]
    by_cik: dict[int, list[dict]] = {}
    for cik in foreign:
        try:
            names[cik], by_cik[cik] = fetch_one(cik)
        except Exception:  # noqa: BLE001 - one filer must not stop the run
            by_cik[cik] = archived[cik]
    rel_rows, proj_rows = build(by_cik, cik_symbols, today,
                                classify_six_k(by_cik, names, data_dir, today))
    part = f"{as_of}-foreign"
    _write(rel_rows, proj_rows, part, data_dir)
    _load(ch, part)
    return len(by_cik)


def refresh_one(ch, cik: int, as_of: str, data_dir: str) -> int:  # pragma: no cover - network
    """One foreign filer's releases, its unread 6-Ks put to Jev; 0 for any other."""
    from src.ingest import sixk_releases

    today = date.fromisoformat(as_of)
    name, rows = fetch_one(cik)
    if sixk_releases.fye_month(rows) is None or not any(r["form"] == "6-K" for r in rows):
        return 0
    by_cik = {cik: rows}
    rel_rows, proj_rows = build(by_cik, _cik_symbols(), today,
                                classify_six_k(by_cik, {cik: name}, data_dir, today))
    part = f"{as_of}-{cik}"
    _write(rel_rows, proj_rows, part, data_dir)
    _load(ch, part)
    return len(rel_rows)


def _load(ch, part: str) -> None:  # pragma: no cover - needs ClickHouse
    from src.load import clickhouse

    for dataset in ("earnings_releases", "earnings_projections"):
        try:
            clickhouse.load(ch, dataset, part)
        except FileNotFoundError:
            pass


def main() -> int:  # pragma: no cover - operator entry point
    import sys
    from collections import Counter

    from src.cli import _ch_client

    mode = sys.argv[1] if len(sys.argv) > 1 else "due"
    as_of = datetime.now(UTC).date().isoformat()
    if mode == "bulk":
        print("releases:", ingest_bulk(as_of, ch=_ch_client()))
    elif mode == "due":
        print("filers refreshed:", ingest_due(as_of))
    elif mode == "sixk":
        # One-off: every foreign filer's recent 6-Ks classified (filers taken
        # from the newest archive), then its releases and projections rebuilt
        # from a fresh submissions document and loaded.
        print("foreign filers refreshed:", ingest_foreign(as_of))
    elif mode == "backtest":
        data_dir = os.environ.get("DATA_DIR", "./data")
        root = Path(data_dir) / "bronze" / "sec" / "submissions"
        zips = sorted(root.glob("dt=*/submissions.zip"))
        cik_symbols = _cik_symbols()
        errs = []
        for rows in read_bulk(zips[-1], set(cik_symbols)).values():
            errs += [e for e in backtest(releases(rows))]
        n = len(errs)
        c = Counter(abs(e) for e in errs)
        within = lambda k: sum(v for d, v in c.items() if d <= k) / n  # noqa: E731
        print(f"{n} releases  exact {within(0):.1%}  ±1d {within(1):.1%}  ±3d {within(3):.1%}  "
              f"±7d {within(7):.1%}  ±14d {within(14):.1%}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
