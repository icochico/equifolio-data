"""Validate gaap_map coverage against live EDGAR companyfacts.

For each company, checks whether every standardized field resolves to at least one
tag actually present in that filer's XBRL facts. Coverage % is THE product-quality
KPI for the normalization layer; missing fields are candidates for extra fallback
tags in facts.yaml. Uses stdlib only (urllib) + pyyaml.

Run:  python src/transform/check_coverage.py            # AAPL, MSFT, JPM
      python src/transform/check_coverage.py 0000320193 0000019617
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.request

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FACTS = os.path.join(ROOT, "metrics", "registry", "facts.yaml")
UA = os.environ.get("SEC_USER_AGENT", "findata/0.1 (contact: dev@example.com)")

# CIK: label
DEFAULT = {"0000320193": "AAPL", "0000789019": "MSFT", "0000019617": "JPM (bank)"}


def companyfacts(cik: str) -> dict:
    cik = cik.zfill(10)
    url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310 (trusted host)
        return json.load(r)


def present_tags(cf: dict) -> dict[str, set[str]]:
    facts = cf.get("facts", {})
    return {tax: set(tags.keys()) for tax, tags in facts.items()}


def main() -> None:
    ciks = sys.argv[1:] or list(DEFAULT)
    fields = yaml.safe_load(open(FACTS))
    globally_missing: dict[str, int] = {}

    for cik in ciks:
        label = DEFAULT.get(cik.zfill(10), cik)
        try:
            cf = companyfacts(cik)
        except Exception as e:  # noqa: BLE001
            print(f"{label}: fetch failed ({e})")
            continue
        present = present_tags(cf)
        hit = miss = 0
        missing_fields = []
        for f in fields:
            tax = "dei" if f.get("statement") == "dei" else "us-gaap"
            avail = present.get(tax, set())
            # Covered if a primary tag is present, OR (fallback) all component
            # tags are present and can be summed.
            comps = f.get("components", [])
            covered = any(tag in avail for tag in f["xbrl"]) or (
                bool(comps) and all(c in avail for c in comps)
            )
            if covered:
                hit += 1
            else:
                miss += 1
                missing_fields.append(f["id"])
                globally_missing[f["id"]] = globally_missing.get(f["id"], 0) + 1
        pct = 100 * hit / (hit + miss)
        print(f"{label:14} coverage {pct:5.1f}%  ({hit}/{hit + miss})"
              + (f"   missing: {', '.join(missing_fields)}" if missing_fields else ""))
        time.sleep(0.2)  # be polite to SEC

    if globally_missing:
        print("\nfields missing across companies (add fallback tags?):")
        for fid, n in sorted(globally_missing.items(), key=lambda kv: -kv[1]):
            print(f"  {fid}: missing in {n}/{len(ciks)}")


if __name__ == "__main__":
    main()
