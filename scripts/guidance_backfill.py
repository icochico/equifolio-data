"""Backfill company guidance from every earnings release since a date.

The daily and weekly jobs read a company's last few releases. A point-in-time
backtest needs the history: what each company had guided as of each quarter
end since 2018. EDGAR's submissions document lists only a company's latest
thousand filings in `recent`; older ones sit in the `files` pages, which are
read here too, or a company with many Form 4s would lose its early years.

Resumable: each finished company is appended to `<out>/done.txt` and its rows
to `<out>/rows.jsonl`; a rerun skips what is done. Release text is cached in
bronze, so a rerun after a parser change refetches nothing.

  python scripts/guidance_backfill.py <out_dir> <symbols_file> [since=2017-07-01]
  python scripts/guidance_backfill.py --load <out_dir>
"""
from __future__ import annotations

import json
import os
import sys
from datetime import UTC, date, datetime
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.ingest import company_guidance as g  # noqa: E402
from src.ingest import sec  # noqa: E402
from src.ingest.eightk import filing_url  # noqa: E402


def _client():
    import clickhouse_connect

    return clickhouse_connect.get_client(
        host=os.environ.get("CLICKHOUSE_HOST", "localhost"),
        port=int(os.environ.get("CLICKHOUSE_PORT", "8123")),
        username=os.environ["CLICKHOUSE_USER"], password=os.environ["CLICKHOUSE_PASSWORD"],
        database=os.environ.get("CLICKHOUSE_DB", "findata"))


def results_filings(cik: int, since: str) -> tuple[list[dict], str]:
    """Every Item 2.02 8-K since `since`, from `recent` and the older pages."""
    sub = sec.submissions(str(cik))
    blocks = [sub.get("filings", {}).get("recent", {})]
    for page in sub.get("filings", {}).get("files", []):
        if page.get("filingTo", "") >= since:
            blocks.append(json.loads(sec._get(f"https://data.sec.gov/submissions/{page['name']}")))
    out = []
    for b in blocks:
        forms = b.get("form", [])
        items = b.get("items", [""] * len(forms))
        for i, form in enumerate(forms):
            if form in ("8-K", "8-K/A") and "2.02" in (items[i] or "") \
                    and b["filingDate"][i] >= since:
                out.append({"accession": b["accessionNumber"][i], "filed": b["filingDate"][i]})
    return out, sub.get("fiscalYearEnd") or "1231"


def backfill(out_dir: str, symbols_file: str, since: str = "2017-07-01") -> None:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    done = set((out / "done.txt").read_text().split()) if (out / "done.txt").exists() else set()
    wanted = [s for s in Path(symbols_file).read_text().split() if s not in done]
    ch = _client()
    ciks = {s: int(c) for s, c in ch.query(
        "SELECT symbol, any(cik) FROM company_profiles FINAL WHERE cik > 0 GROUP BY symbol"
    ).result_rows}
    sizes = g.quarterly_revenue(ch, wanted)
    offsets = g.fiscal_year_offsets(ch, wanted)
    bronze = Path(os.environ.get("DATA_DIR", "./data")) / "bronze" / "release_text"
    ts = datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="seconds")
    for n, sym in enumerate(wanted, 1):
        cik = ciks.get(sym)
        rows: list[dict] = []
        if cik:
            try:
                filings, fye = results_filings(cik, since)
            except Exception as e:  # noqa: BLE001 - one company must not stop the run
                print(f"{sym}: submissions failed: {e}", flush=True)
                filings, fye = [], "1231"
            for f in filings:
                text = g.release_text(cik, f["accession"], bronze)
                if not text:
                    continue
                filed = date.fromisoformat(f["filed"])
                got, _ = g.extract(text, filed=filed, fye=fye, fy_offset=offsets.get(sym, 0),
                                   last_quarter_revenue=g.quarter_before(sizes.get(sym, []), filed))
                rows += [{"symbol": sym, "cik": cik, "accession": f["accession"],
                          "filed": f["filed"], **r, "url": filing_url(str(cik), f["accession"]),
                          "ingested_at": ts} for r in got]
            print(f"[{n}/{len(wanted)}] {sym}: {len(filings)} releases, {len(rows)} figures",
                  flush=True)
        with open(out / "rows.jsonl", "a") as fh:
            for r in rows:
                fh.write(json.dumps(r) + "\n")
        with open(out / "done.txt", "a") as fh:
            fh.write(sym + "\n")


def load_rows(out_dir: str) -> int:
    """Write the backfilled rows as a silver partition and load it."""
    import polars as pl

    from src.load.clickhouse import load

    rows = [json.loads(line) for line in open(Path(out_dir) / "rows.jsonl")]
    root = Path(os.environ.get("DATA_DIR", "./data"))
    part = root / "silver" / "company_guidance" / "dt=backfill"
    part.mkdir(parents=True, exist_ok=True)
    schema = {c: pl.Utf8 for c in g.SILVER_COLUMNS}
    schema.update({"cik": pl.Int64, "fiscal_year": pl.Int64, "fiscal_quarter": pl.Int64,
                   "low": pl.Float64, "high": pl.Float64, "prior_low": pl.Float64,
                   "prior_high": pl.Float64})
    pl.DataFrame(rows, schema=schema).write_parquet(part / "data.parquet")
    return load(_client(), "company_guidance", "backfill", data_dir=str(root))


if __name__ == "__main__":
    if sys.argv[1] == "--load":
        print(load_rows(sys.argv[2]))
    else:
        backfill(sys.argv[1], sys.argv[2], *(sys.argv[3:4]))
