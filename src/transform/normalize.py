"""Normalize EDGAR `companyfacts` JSON into standardized `financials_std` rows.

This is the heart of the fundamentals product: raw us-gaap facts -> a stable set
of standardized fields, using the generated gaap_map (tag fallbacks + component
sums + sign). Point-in-time: each raw datum carries its `filed` date; we keep the
latest-filed value per (field, period_end, period_type) so restatements supersede.

Pure Python (no polars) so it unit-tests against a fixture; the scraper wraps it.

CLI:  python -m src.transform.normalize 0000320193   # live AAPL sample
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request
from datetime import date

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
GAAP_MAP = os.path.join(ROOT, "src", "transform", "gaap_map.yaml")

# standardized unit -> companyfacts `units` key
_UNIT_KEY = {"currency": "USD", "per_share": "USD/shares", "shares": "shares"}


def load_map(path: str = GAAP_MAP) -> list[dict]:
    return yaml.safe_load(open(path))


def _period_type(fp: str | None) -> str | None:
    if fp == "FY":
        return "annual"
    if fp in {"Q1", "Q2", "Q3", "Q4"}:
        return "quarterly"
    return None  # ignore cumulative/other frames


def _points(source: dict, tag: str, unit_key: str) -> list[dict]:
    return source.get(tag, {}).get("units", {}).get(unit_key, [])


def _duration_ok(p: dict, period_type: str) -> bool:
    """Keep only the right-length duration for flow facts: ~1 quarter for
    quarterly, ~1 year for annual. companyfacts reports a 3-month AND a
    year-to-date value for the same fp/end (e.g. Q2 has an Apr-Jun figure and a
    Jan-Jun figure) — without this they collide and the cumulative one can win.
    Instant facts (balance sheet: no `start`) have no duration to check."""
    start = p.get("start")
    if not start:
        return True
    try:
        days = (date.fromisoformat(p["end"]) - date.fromisoformat(start)).days
    except (ValueError, KeyError):
        return True
    if period_type == "quarterly":
        return days <= 120          # a single quarter (drops 6/9-month YTD)
    return 300 <= days <= 400       # a full year (drops partial-year)


def _component_sum(source: dict, comps: list[str], unit_key: str) -> list[dict]:
    """Sum component tags aligned on (end, fp); used when no combined tag exists."""
    per_key: dict[tuple[str, str], dict] = {}
    for i, tag in enumerate(comps):
        pts = _points(source, tag, unit_key)
        latest: dict[tuple[str, str], dict] = {}
        for p in pts:
            k = (p.get("end"), p.get("fp"))
            if k not in latest or p.get("filed", "") > latest[k].get("filed", ""):
                latest[k] = p
        for k, p in latest.items():
            if i == 0:
                per_key[k] = {"end": k[0], "fp": p.get("fp"), "fy": p.get("fy"),
                              "filed": p.get("filed", ""), "val": p["val"]}
            elif k in per_key:  # require the key in every component (intersection)
                per_key[k]["val"] += p["val"]
                per_key[k]["filed"] = max(per_key[k]["filed"], p.get("filed", ""))
        if i > 0:  # drop keys missing from this component
            per_key = {k: v for k, v in per_key.items() if k in latest}
    return list(per_key.values())


def standardize_company(cf: dict, gmap: list[dict] | None = None) -> list[dict]:
    gmap = gmap or load_map()
    cik = cf.get("cik", 0)
    facts = cf.get("facts", {})
    usgaap, dei = facts.get("us-gaap", {}), facts.get("dei", {})

    raw: list[dict] = []
    for field in gmap:
        source = dei if field.get("taxonomy") == "dei" else usgaap
        unit_key = _UNIT_KEY.get(field.get("unit", "currency"), "USD")

        # Union data points across ALL fallback tags (a filer may switch tags
        # mid-history, leaving the old tag with stale data). The PIT dedupe below
        # then picks the best value per period across tags.
        collected: list[tuple[str, dict]] = []
        for tag in field["tags"]:
            collected += [(tag, p) for p in _points(source, tag, unit_key)]
        if not collected and field.get("components"):
            label = "+".join(field["components"])
            collected = [(label, p) for p in _component_sum(source, field["components"], unit_key)]
        if not collected:
            continue

        for tag, p in collected:
            pt = _period_type(p.get("fp"))
            if pt is None or "end" not in p:
                continue
            if not _duration_ok(p, pt):  # drop YTD/partial durations for flows
                continue
            val = abs(p["val"]) if field.get("sign") == "abs" else p["val"]
            raw.append({
                "cik": cik,
                "field": field["field"],
                "statement": field.get("statement", "income"),
                "period_end": p["end"],
                "period_type": pt,
                "fy": p.get("fy"),
                "fp": p.get("fp"),
                "filed": p.get("filed", ""),
                "value": float(val),
                "tag": tag,
            })

    # PIT dedupe: keep the latest-filed value per (field, period_end, period_type).
    best: dict[tuple, dict] = {}
    for r in sorted(raw, key=lambda x: x["filed"]):
        best[(r["field"], r["period_end"], r["period_type"])] = r
    return sorted(best.values(), key=lambda r: (r["field"], r["period_end"]))


def _fetch(cik: str) -> dict:
    url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik.zfill(10)}.json"
    ua = os.environ.get("SEC_USER_AGENT", "findata/0.1 (contact: dev@example.com)")
    req = urllib.request.Request(url, headers={"User-Agent": ua})
    with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310
        return json.load(r)


if __name__ == "__main__":
    cik = sys.argv[1] if len(sys.argv) > 1 else "0000320193"
    rows = standardize_company(_fetch(cik))
    latest_annual = [r for r in rows if r["period_type"] == "annual"]
    latest_annual.sort(key=lambda r: r["period_end"])
    print(f"{len(rows)} standardized rows; latest annual by field:")
    seen = {}
    for r in latest_annual:
        seen[r["field"]] = r
    for field, r in sorted(seen.items()):
        print(f"  {field:24} {r['period_end']}  {r['value']:>18,.0f}  <- {r['tag']}")
