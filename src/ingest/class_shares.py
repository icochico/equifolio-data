"""Shares outstanding per class of stock, read from a 10-Q / 10-K cover page.

The cover-page count the filings' company facts carry is the total across
classes. For a company with more than one, a 13F position is a holding of one
class, and dividing it by the total understates ownership: Fluence's 184.6M
covers 143.2M Class A shares, which trade as FLNC, and 41.4M Class B-1 shares
held by AES and Siemens, which do not. Its institutions held 88% of FLNC, not
68%.

The per-class counts are on the cover too, tagged by class of stock, but the
company-facts API leaves dimensional facts out. The filing's rendered cover
sheet (`R1.htm` in the XBRL viewer, ~50 KB) shows them, one section per class,
each with its trading symbol where it is listed. Single-class covers are
skipped: their total is already right.
"""
from __future__ import annotations

import html
import re
from datetime import datetime

_ROW = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S | re.I)
_CELL = re.compile(r"<t[hd][^>]*>(.*?)</t[hd]>", re.S | re.I)
_TAG = re.compile(r"<[^>]+>")
#: A section header that names a class of stock, as against the generic ones
#: ("Document Information [Line Items]", "Entity Information") and the notes and
#: depositary shares listed under 12(b).
_CLASS = re.compile(r"\bclass\b|common|ordinary|capital stock|\bunits?\b", re.I)
_NOT_CLASS = re.compile(r"\[(line items|abstract|table|axis|domain)\]|notes? due|debentures|"
                        r"preferred|depositary|warrants?\b|rights?\b", re.I)
_SCALE = {"thousands": 1e3, "millions": 1e6, "billions": 1e9}
#: A ticker as exchanges print them. Unlisted classes are sometimes given a
#: symbol of "None" or "N/A", and BlackRock's exchangeable units "BLK 35".
_TICKER = re.compile(r"[A-Z][A-Z0-9]{0,5}(?:[.-][A-Z0-9]{1,3})?")
_NOT_A_TICKER = {"NONE", "NA", "N-A", "TBD"}


def _cells(row: str) -> list[str]:
    return [html.unescape(_TAG.sub("", c)).replace("\xa0", " ").strip() for c in _CELL.findall(row)]


def _date(s: str) -> str | None:
    s = re.sub(r"\s+", " ", s.replace(".", "")).strip()
    for fmt in ("%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _count(s: str) -> float | None:
    s = s.replace(",", "").strip()
    return float(s) if re.fullmatch(r"\d+(\.\d+)?", s) else None


def _norm(s: str) -> str:
    s = s.lower().replace("[member]", "")
    s = re.sub(r"common stock|common shares|ordinary shares|shares|stock|par value.*|\$[\d.]+.*",
               "", s)
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def parse_cover(page: str) -> list[dict]:
    """[{symbol, class_name, shares, total_shares, as_of}] for each listed class of a
    multi-class cover; [] for a single-class one. Pure.

    A section starts at a row naming a class with no values beside it. The
    trading symbol is in the class's own section, or — when the company lists
    one class — in the cover's main section beside its 12(b) title, which
    names the class the same way the section does ("Class A common stock").
    A class with no symbol is not listed, and gets no row.
    """
    rows = [_cells(r) for r in _ROW.findall(page)]
    scale = 1.0
    if rows:
        m = re.search(r"shares in (thousands|millions|billions)", rows[0][0], re.I)
        scale = _SCALE[m.group(1).lower()] if m else 1.0
    rows = [r for r in rows if r and not r[0].startswith("- Definition") and r[0] not in ("X",)]
    dates: list[str | None] = []
    for r in rows[:3]:
        parsed = [_date(c) for c in r]
        if any(parsed) and all(p or not c for p, c in zip(parsed, r, strict=True)):
            dates = parsed
            break
    sections: dict[str, dict] = {}
    current = ""
    for r in rows:
        label, values = r[0], r[1:]
        if label.startswith("Namespace Prefix") or label.startswith("Data Type"):
            break  # the definitions follow the table
        if values and not any(values):
            if _CLASS.search(label) and not _NOT_CLASS.search(label):
                current = label
                sections.setdefault(current, {})
            continue
        sec = sections.setdefault(current, {})
        filled = [(i, v) for i, v in enumerate(values) if v]
        if not filled:
            continue
        low = label.lower()
        if low.startswith("trading symbol"):
            sec.setdefault("symbols", []).append(filled[0][1])
        elif low.startswith("title of 12(b) security"):
            sec.setdefault("titles", []).append(filled[0][1])
        elif low.startswith("entity common stock, shares outstanding"):
            i, v = filled[-1]
            n = _count(v)
            n = n * scale if n else None
            if n:
                sec["shares"] = n
                sec["as_of"] = dates[i] if i < len(dates) else None
    classes = {k: v for k, v in sections.items() if k and "shares" in v}
    if len(classes) < 2:
        return []
    # As filed, one for one: what a class is worth in another is applied where
    # the count is priced (share_classes).
    total = sum(v["shares"] for v in classes.values())
    main = sections.get("", {})
    main_pairs = list(zip(main.get("titles", []), main.get("symbols", []), strict=False))
    out = []
    for name, sec in classes.items():
        symbol = (sec.get("symbols") or [None])[0]
        if symbol is None:
            matches = [s for t, s in main_pairs
                       if _norm(t) and (_norm(t) in _norm(name) or _norm(name) in _norm(t))]
            symbol = matches[0] if len(matches) == 1 else None
        symbol = (symbol or "").strip().upper().replace(".", "-").replace("/", "-")
        if not _TICKER.fullmatch(symbol) or symbol in _NOT_A_TICKER:
            continue
        out.append({"symbol": symbol,
                    "class_name": name, "shares": sec["shares"], "total_shares": total,
                    "as_of": sec.get("as_of")})
    return out


# ── Ingest ───────────────────────────────────────────────────────────────────

FORMS = ("10-Q", "10-K")
SCHEMA = {"symbol": "Utf8", "cik": "Int64", "class_name": "Utf8", "shares": "Float64",
          "total_shares": "Float64", "as_of": "Utf8", "accession": "Utf8", "filed": "Utf8"}


def reports_filed(start, end) -> list[dict]:  # pragma: no cover - network
    """Every 10-Q and 10-K in EDGAR's daily indexes over [start, end]."""
    from datetime import timedelta

    from src.ingest import daily_index

    out, d = [], start
    while d <= end:
        if d.weekday() < 5:
            try:
                out += [{"cik": r["cik"], "accession": r["accession"], "filed": str(r["date"])[:10]}
                        for r in daily_index.fetch_daily_index(d) if r["form"].upper() in FORMS]
            except Exception as exc:  # noqa: BLE001 - one day's index must not stop the run
                print(f"[class-shares] {d}: index unavailable ({str(exc)[:60]})", flush=True)
        d += timedelta(days=1)
    return out


def ingest_class_shares(filings: list[dict], as_of: str, data_dir=None,
                        master: set[str] | None = None) -> int:  # pragma: no cover
    """Read each filing's cover sheet; keep the multi-class ones. The pages
    of multi-class covers are kept in bronze so the parse can be audited.

    Symbols are spelled as the symbols `master` does: Brown-Forman's own
    cover prints BFA and BFB for BF-A and BF-B (`ftd.align_tickers`)."""
    import os
    import time
    from pathlib import Path

    import polars as pl

    from src.ingest import sec

    root = Path(data_dir or os.environ.get("DATA_DIR", "./data"))
    bronze = root / "bronze" / "sec" / "cover_r1" / f"dt={as_of}"
    rows: list[dict] = []
    for f in filings:
        cik, acc = int(f["cik"]), f["accession"]
        try:
            page = sec.get_text(sec.doc_url(str(cik), acc, "R1.htm"))
        except OSError:
            continue  # no rendered cover (a paper or pre-XBRL filing): nothing to read
        got = parse_cover(page)
        if not got:
            continue
        bronze.mkdir(parents=True, exist_ok=True)
        (bronze / f"{cik}__{acc}.htm").write_text(page)
        rows += [{**r, "cik": cik, "accession": acc, "filed": f["filed"],
                  "as_of": r["as_of"] or f["filed"]} for r in got]
    if master:
        from src.ingest.ftd import align_tickers

        rows = [{**r, "symbol": a["ticker"]} for r, a in zip(
            rows, align_tickers([{"ticker": r["symbol"]} for r in rows], master), strict=True)]
    out = root / "silver" / "class_shares" / f"dt={as_of}" / f"part-{time.time_ns()}.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(rows, schema={k: getattr(pl, v) for k, v in SCHEMA.items()}).write_parquet(out)
    print(f"[class-shares] {len(filings)} covers read, {len({r['cik'] for r in rows})} multi-class "
          f"companies, {len(rows)} listed classes", flush=True)
    return len(rows)


if __name__ == "__main__":  # pragma: no cover - operator entry point
    import sys
    from datetime import UTC, date, datetime

    start, end = (date.fromisoformat(a) for a in sys.argv[1:3])
    as_of = sys.argv[3] if len(sys.argv) > 3 else datetime.now(UTC).date().isoformat()
    print(ingest_class_shares(reports_filed(start, end), as_of))
