"""Pro forma revenue pairs: the revenue a 10-K says the company would have had
if the businesses it bought had been owned all along, for the year reported
and the year before, from the same filing.

ASC 805 asks an acquirer to disclose it (BusinessAcquisitionsProFormaRevenue).
It is read one filing at a time. `financials_std` keeps the newest filing's
value per period, and a later 10-K's "prior year" pro forma describes a
different acquisition, so pairing across filings would mix two hypotheticals.
Growth on the pair is like-for-like growth for the acquisitions the filing
covers, which is the convention. US GAAP in USD only: IFRS filers rarely tag
it, and none is guessed.

CLI:  python -m src.transform.proforma_revenue backfill [partition]
"""
from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

TAG = "BusinessAcquisitionsProFormaRevenue"
ANNUAL_FORMS = frozenset({"10-K", "10-K/A", "10-KT", "10-KT/A", "20-F", "20-F/A", "40-F", "40-F/A"})
#: A fiscal year, 52/53-week calendars included.
YEAR_DAYS = (330, 380)
#: How far apart the two years' ends may be.
APART_DAYS = (330, 400)


def _days(a: str, b: str) -> int:
    return (date.fromisoformat(b) - date.fromisoformat(a)).days


def pairs(cf: dict) -> list[dict]:
    """(current year, prior year) pro forma revenue per annual filing, oldest first.

    A filing with two different figures for one year (two acquisitions
    disclosed apart, which companyfacts flattens) is ambiguous and skipped."""
    pts = (cf.get("facts", {}).get("us-gaap", {}).get(TAG, {})
           .get("units", {}).get("USD", []))
    by_acc: dict[str, dict[str, set[float]]] = {}
    filed_of: dict[str, str] = {}
    for p in pts:
        if p.get("form") not in ANNUAL_FORMS or not p.get("start") or not p.get("end") \
                or not p.get("accn") or p.get("val") is None:
            continue
        if not YEAR_DAYS[0] <= _days(p["start"], p["end"]) <= YEAR_DAYS[1]:
            continue
        by_acc.setdefault(p["accn"], {}).setdefault(p["end"], set()).add(float(p["val"]))
        filed_of[p["accn"]] = p.get("filed", "")
    out: list[dict] = []
    for acc, ends in by_acc.items():
        ordered = sorted(ends)
        if len(ordered) < 2:
            continue
        cur_end, prior_end = ordered[-1], ordered[-2]
        if not APART_DAYS[0] <= _days(prior_end, cur_end) <= APART_DAYS[1]:
            continue
        cur, prior = ends[cur_end], ends[prior_end]
        if len(cur) != 1 or len(prior) != 1:
            continue
        (c,), (pr,) = cur, prior
        if c <= 0 or pr <= 0:
            continue
        out.append({"accession": acc, "filed": filed_of[acc], "fy_end": cur_end,
                    "pf_current": c, "pf_prior": pr})
    return sorted(out, key=lambda r: (r["fy_end"], r["filed"]))


def write_silver(rows: list[dict], root: Path, partition: str, tag: str = "data") -> Path | None:
    """One Parquet part under silver/proforma_revenue/dt=<partition>; nothing when empty."""
    if not rows:
        return None
    import polars as pl

    ts = datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="seconds")
    out = Path(root) / "silver" / "proforma_revenue" / f"dt={partition}"
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"part-{tag}.parquet"
    schema = {"symbol": pl.Utf8, "cik": pl.Int64, "accession": pl.Utf8, "filed": pl.Utf8,
              "fy_end": pl.Utf8, "pf_current": pl.Float64, "pf_prior": pl.Float64,
              "ingested_at": pl.Utf8}
    pl.DataFrame([{**r, "ingested_at": ts} for r in rows], schema=schema).write_parquet(path)
    return path


def backfill(partition: str, data_dir: str | None = None) -> int:  # pragma: no cover - disk
    """Every company's pairs from its newest stored companyfacts (companyfacts is
    cumulative, so the newest file holds every filing's facts)."""
    import json
    import os

    from src.ingest.symbols import fetch_symbols

    root = Path(data_dir or os.environ.get("DATA_DIR", "./data"))
    newest: dict[str, Path] = {}
    for f in sorted((root / "bronze" / "edgar" / "financials_std").glob("dt=*/CIK*.json")):
        newest[f.name] = f                          # later dt= sorts later
    tickers: dict[int, str] = {}
    for r in fetch_symbols():
        if r.get("ticker") and r.get("cik"):
            tickers.setdefault(int(r["cik"]), r["ticker"].upper())
    rows: list[dict] = []
    for name, path in sorted(newest.items()):
        cik = int(name[3:13])
        try:
            cf = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        rows += [{"symbol": tickers.get(cik, ""), "cik": cik, **p} for p in pairs(cf)]
    write_silver(rows, root, partition)
    print(f"[proforma-revenue] {len(rows)} pair(s) from {len(newest)} companies", flush=True)
    return len(rows)


if __name__ == "__main__":  # pragma: no cover - operator entry point
    import sys

    if sys.argv[1:2] == ["backfill"]:
        part = sys.argv[2] if len(sys.argv) > 2 else \
            f"backfill-proforma-{datetime.now(UTC).strftime('%Y%m%d')}"
        print(backfill(part))
