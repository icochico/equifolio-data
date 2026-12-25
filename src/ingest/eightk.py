"""Material events from EDGAR Form 8-K.

The dashboard's news card is a licensed vendor feed. This is not a replacement
for news — it is the other thing a fundamentals product can use, and arguably
the better one: the set of events a company was *legally obliged* to announce,
with no editorial layer and no licence.

An 8-K is discovered from the daily index and described by its own filing
header, which names the items triggering it in plain words — "Results of
Operations and Financial Condition", "Departure of Directors or Certain
Officers". That wording is the SEC's, so the feed says what happened without
anyone paraphrasing it.

Two requests per event's worth of data: one daily index covering every filer,
then one header per 8-K (~200 a day). Cheap enough to run daily and keep a
rolling window.

CLI:  python -m src.ingest.eightk 2026-09-02 2026-09-01
"""
from __future__ import annotations

import os
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from src.ingest import sec
from src.ingest.base import BaseScraper, reuse, write_atomic
from src.ingest.daily_index import fetch_daily_index

SILVER_COLUMNS = ("symbol", "cik", "company", "accession", "filed", "period",
                  "accepted_at", "items", "url", "fetched_at")

#: The header repeats this line once per triggering item, already in words.
_ITEM = re.compile(r"ITEM INFORMATION:\s*(.+)")
_PERIOD = re.compile(r"CONFORMED PERIOD OF REPORT:\s*(\d{8})")
_ACCEPTED = re.compile(r"ACCEPTANCE-DATETIME[^\d]*(\d{14})")
_COMPANY = re.compile(r"COMPANY CONFORMED NAME:\s*(.+)")


def _iso(yyyymmdd: str) -> str:
    return f"{yyyymmdd[:4]}-{yyyymmdd[4:6]}-{yyyymmdd[6:8]}" if len(yyyymmdd) == 8 else ""


def parse_header(text: str) -> dict:
    """A filing's index-header page → the fields an event feed needs. Pure.

    The page is HTML wrapping a plain-text SEC header, so tags come off first;
    entity-escaped angle brackets around `<ACCEPTANCE-DATETIME>` survive that
    and are matched loosely rather than decoded.
    """
    plain = re.sub(r"<[^>]+>", "", text)
    items = [m.group(1).strip() for m in _ITEM.finditer(plain)]
    period = _PERIOD.search(plain)
    accepted = _ACCEPTED.search(plain)
    company = _COMPANY.search(plain)
    stamp = accepted.group(1) if accepted else ""
    return {
        # Deduplicated in order: a filing may repeat an item line per exhibit.
        "items": list(dict.fromkeys(items)),
        "period": _iso(period.group(1)) if period else "",
        "accepted_at": (f"{_iso(stamp[:8])} {stamp[8:10]}:{stamp[10:12]}:{stamp[12:14]}"
                        if len(stamp) == 14 else ""),
        "company": company.group(1).strip() if company else "",
    }


def index_url(year: int, quarter: int, day: date) -> str:
    return (f"https://www.sec.gov/Archives/edgar/daily-index/{year}/QTR{quarter}/"
            f"form.{day:%Y%m%d}.idx")


def header_url(cik: str, accession: str) -> str:
    return (f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/"
            f"{accession.replace('-', '')}/{accession}-index-headers.html")


def filing_url(cik: str, accession: str) -> str:
    """The human-facing filing page, for the card to link to."""
    return (f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/"
            f"{accession.replace('-', '')}/{accession}-index.htm")


def recent_days(count: int, today: date | None = None) -> list[date]:
    """The `count` most recent weekdays, newest first.

    Weekends have no index at all, so asking for them is a guaranteed 404 rather
    than a quiet empty result.
    """
    today = today or datetime.now(UTC).date()
    out: list[date] = []
    d = today
    while len(out) < count:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return out


class EightKScraper(BaseScraper):
    source = "sec"
    dataset = "eightk_events"

    def __init__(self, days: list[date], cik_to_symbol: dict[str, str | list[str]] | None = None,
                 data_dir=None) -> None:
        super().__init__(data_dir)
        self.days = days
        #: CIK (as an int-like string) -> its tickers. A filer we cannot name
        #: by ticker is skipped: an event card needs a symbol to attach to.
        #: Every ticker, not one: a CIK lists its share classes, warrants and
        #: notes, and keeping one per CIK kept whichever came last — Alphabet's
        #: 8-Ks were filed under GOOGN and CleanSpark's under its warrant,
        #: CLSKW, so GOOG, GOOGL and CLSK showed no events at all.
        self.cik_to_symbol = {k: ([v] if isinstance(v, str) else list(v))
                              for k, v in (cik_to_symbol or {}).items()}
        self.fetch_errors = 0

    def _on_disk(self, bdir: Path) -> dict[str, Path]:
        """{accession: header} from the earlier days' folders. A filing's header
        never changes, and each day re-reads ten days of them: 1,590 of the
        1,769 fetched on 24 December 2026 were already here."""
        return {f.stem: f for d in sorted(bdir.parent.glob("dt=*"))
                if d.is_dir() and d != bdir for f in d.glob("*.html")}

    def fetch(self, date_str: str) -> Path:
        bdir = self.bronze_dir(date_str)
        bdir.mkdir(parents=True, exist_ok=True)
        have = self._on_disk(bdir)
        errors = 0
        for day in self.days:
            # With the quarter's full index behind it, for a day whose daily
            # file is missing (none came out from 7 December 2026 on).
            for r in fetch_daily_index(day):
                if r["form"] != "8-K":
                    continue
                if self.cik_to_symbol and str(int(r["cik"])) not in self.cik_to_symbol:
                    continue
                out = bdir / f"{r['accession']}.html"
                if out.exists():          # bronze is immutable; a re-run resumes
                    continue
                if (old := have.get(r["accession"])) is not None:
                    reuse(old, out)
                    continue
                try:
                    header = sec.get_text(header_url(r["cik"], r["accession"]))
                except Exception:  # noqa: BLE001 - one filing must not stop the day
                    errors += 1
                    continue
                write_atomic(out, f"{r['cik']}\t{r['date']}\n{header}")
        self.fetch_errors = errors
        return bdir

    def parse(self, bronze_dir: Path) -> object:
        import polars as pl

        ts = datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="seconds")
        rows = []
        for f in sorted(bronze_dir.glob("*.html")):
            head, _, body = f.read_text(encoding="utf-8").partition("\n")
            parts = head.split("\t")
            if len(parts) != 2:
                continue
            cik, filed = parts
            info = parse_header(body)
            if not info["items"]:
                # An 8-K with no item lines says nothing happened that we can
                # name, and a card with an empty body is worse than no card.
                continue
            accession = f.stem
            for symbol in self.cik_to_symbol.get(str(int(cik)), [""]):
                rows.append({
                    "symbol": symbol,
                    "cik": int(cik),
                    "company": info["company"],
                    "accession": accession,
                    "filed": _iso(filed),
                    "period": info["period"],
                    "accepted_at": info["accepted_at"],
                    # One row per filing, items joined: an 8-K is one event with
                    # several triggers, not several events.
                    "items": " · ".join(info["items"]),
                    "url": filing_url(cik, accession),
                    "fetched_at": ts,
                })
        schema = {"symbol": pl.Utf8, "cik": pl.Int64, "company": pl.Utf8,
                  "accession": pl.Utf8, "filed": pl.Utf8, "period": pl.Utf8,
                  "accepted_at": pl.Utf8, "items": pl.Utf8, "url": pl.Utf8,
                  "fetched_at": pl.Utf8}
        return pl.DataFrame(rows, schema=schema) if rows else pl.DataFrame(schema=schema)


def ingest_eightk(days: int = 10, as_of: str | None = None,
                  data_dir: str | None = None, day_list: list[date] | None = None) -> int:  # pragma: no cover - network
    from src.ingest.symbols import fetch_symbols

    as_of = as_of or datetime.now(UTC).date().isoformat()
    cik_to_symbol: dict[str, list[str]] = {}
    for r in fetch_symbols():
        if r.get("ticker") and r.get("cik"):
            cik_to_symbol.setdefault(str(int(r["cik"])), []).append(r["ticker"].upper())
    scraper = EightKScraper(day_list or recent_days(days), cik_to_symbol=cik_to_symbol,
                            data_dir=data_dir or os.environ.get("DATA_DIR", "./data"))
    df = scraper.parse(scraper.fetch(as_of))
    scraper.write_silver(df, as_of)
    return len(df)


if __name__ == "__main__":  # pragma: no cover - operator entry point
    import sys

    days = int(sys.argv[1]) if len(sys.argv) > 1 else 5
    print(f"8-K events -> silver: {ingest_eightk(days)}")
