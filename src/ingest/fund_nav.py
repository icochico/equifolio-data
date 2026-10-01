"""A closed-end fund's net asset value per share, as the fund reports it.

A listed venture fund trades at a premium or discount to what it holds, and
that is the first thing to know about one. Computing it needs the fund's NAV
per share, which no market feed gets right: Destiny Tech100 sold 25.7 million
new shares in the first half of 2026, so a vendor's share count — and the NAV
per share it implies — was off by half.

The fund itself states it, in two places:

* its XBRL facts, `us-gaap:NetAssetValuePerShare`, tagged in shareholder
  reports and in shelf registrations (N-2ASR) — the freshest when present;
* the financial highlights of its shareholder report (N-CSR, N-CSRS):
  "Net Asset Value, End of Period $24.05".

Each observation is kept with its date and source. Where the newest reported
figure is older than the newest N-PORT, servers can estimate a later one from
the N-PORT's net assets and the share count implied at the reported date.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

DATASET = "fund_nav"
COLUMNS = ("fund_series_id", "as_of", "nav_per_share", "shares_outstanding", "source")

#: "Net Asset Value, End of Period $ 34.30 $ 19.93 …": the first figure is the
#: report's own period. PDF conversion can split it ("$ 18.9 7").
_NAV_END = re.compile(
    r"Net Asset Value,? (?:per Share,? )?End of (?:the )?(?:Period|Year)\s*\$?\s*(\d{1,4}\.\d ?\d?)", re.I)
_SHARES_END = re.compile(r"Shares outstanding,? end of (?:the )?(?:period|year)\s*([\d,]{5,})", re.I)


def from_report(text: str, as_of: str) -> dict | None:
    """NAV per share (and shares, where stated) from a shareholder report's
    text, as `report_text` gives it. Pure."""
    m = _NAV_END.search(text)
    if not m:
        return None
    shares = _SHARES_END.search(text)
    return {"as_of": as_of, "nav_per_share": float(m[1].replace(" ", "")),
            "shares_outstanding": float(shares[1].replace(",", "")) if shares else None}


def from_facts(facts: dict) -> list[dict]:
    """Every dated `NetAssetValuePerShare` in a companyfacts payload. Pure."""
    out = []
    concept = facts.get("facts", {}).get("us-gaap", {}).get("NetAssetValuePerShare", {})
    for unit, obs in concept.get("units", {}).items():
        if unit != "USD/shares":
            continue
        for o in obs:
            if o.get("end") and o.get("val"):
                out.append({"as_of": o["end"], "nav_per_share": float(o["val"]),
                            "shares_outstanding": None, "source": f"xbrl:{o.get('form', '')}"})
    return out


def ingest(ch, as_of: str, data_dir: str | None = None) -> int:  # pragma: no cover - network
    """Collect reported NAV per share for every private-markets fund."""
    import json

    import polars as pl

    from src.ingest import fund_vehicles, nport_edgar, sec

    data_dir = data_dir or os.environ.get("DATA_DIR", "./data")
    rows: dict[tuple, dict] = {}
    funds = nport_edgar.private_funds(ch)
    # A trust's series share one CIK and its facts; per-share NAV is per
    # series, so only single-fund registrants are read.
    ciks = [c for c in {c for _, c, _ in funds} if sum(1 for _, x, _ in funds if x == c) == 1]
    for series, cik, _ in funds:
        if cik not in ciks:
            continue
        try:
            try:
                facts = json.loads(sec._get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik.zfill(10)}.json"))
                for r in from_facts(facts):
                    rows[(series, r["as_of"], r["source"])] = {"fund_series_id": series, **r}
            except Exception:  # noqa: BLE001 - many funds tag nothing
                pass
            reports = [f for form in ("N-CSR", "N-CSRS") for f in sec.recent_filings(cik, form, limit=1)]
            for f in reports:
                text = fund_vehicles.report_text(sec.get_text(sec.doc_url(cik, f["accession"], f["primary_doc"])))
                if r := from_report(text, f["report_date"]):
                    rows[(series, r["as_of"], "report")] = {"fund_series_id": series, **r, "source": "report"}
            print(f"[fund-nav] {series}: {sum(1 for k in rows if k[0] == series)} observations", flush=True)
        except Exception as exc:  # noqa: BLE001 - one fund is not the run
            print(f"[fund-nav] {series} (CIK {cik}): {str(exc)[:120]}", flush=True)
    out = Path(data_dir) / "silver" / DATASET / f"dt={as_of}" / "data.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".parquet.tmp")
    pl.DataFrame(list(rows.values()), schema={
        "fund_series_id": pl.Utf8, "as_of": pl.Utf8, "nav_per_share": pl.Float64,
        "shares_outstanding": pl.Float64, "source": pl.Utf8}).write_parquet(tmp)
    os.replace(tmp, out)
    return len(rows)
