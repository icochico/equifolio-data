"""Find filers that took over another CIK's business: `edgar.PREDECESSORS`.

A company that reorganises under a new holding company gets a new CIK, and its
history stays under the old one. The name cannot tell (Toro Corp. is a shipping
company, The Toro Company makes mowers; Exxon Mobil became ExxonMobil
Holdings), but the figures can: a successor's comparatives repeat what the old
filer reported for the same dates.

    python scripts/find_successors.py companyfacts.zip symbols.tsv

`symbols.tsv` has one `symbol<TAB>cik` per line. Prints, for each recent CIK,
the older ones whose figures it repeats: the share of the periods both report
that agree within 1%. Review each before adding it: a former blank-check
company's own accounts match too, and are not the business's history.
"""
from __future__ import annotations

import collections
import csv
import json
import sys
import zipfile
from functools import partial
from multiprocessing import Pool

CONCEPTS = ("Assets", "NetIncomeLoss", "ProfitLoss", "StockholdersEquity", "Liabilities", "Equity",
            "NetCashProvidedByUsedInOperatingActivities", "IncomeTaxExpenseBenefit",
            "CashAndCashEquivalentsAtCarryingValue")
#: CIKs are handed out in order; 1,900,000 was reached in late 2021.
RECENT_CIK = 1_900_000
MIN_SHARED, MIN_AGREEING = 6, 0.6


def figures(path: str, cik: int) -> tuple[int, str, dict]:
    try:
        facts = json.loads(zipfile.ZipFile(path).read(f"CIK{cik:010d}.json"))
    except (KeyError, ValueError):
        return cik, "", {}
    out = {}
    for taxonomy in ("us-gaap", "ifrs-full"):
        for concept in CONCEPTS:
            for points in facts.get("facts", {}).get(taxonomy, {}).get(concept, {}).get("units", {}).values():
                for p in points:
                    if abs(p["val"]) >= 100_000:
                        out[(concept, p.get("start"), p["end"])] = p["val"]
    return cik, facts.get("entityName", ""), out


def agree(a: float, b: float) -> bool:
    return abs(a - b) <= 0.01 * max(abs(a), abs(b))


def main(path: str, symbols: str) -> None:
    symbol = collections.defaultdict(list)
    for sym, cik, *_ in csv.reader(open(symbols), delimiter="\t"):
        symbol[int(cik)].append(sym)
    recent = [c for c in symbol if c >= RECENT_CIK]
    # A successor's old filer has years of its own, so its file is not small.
    old = [int(i.filename[3:13]) for i in zipfile.ZipFile(path).infolist()
           if i.filename.startswith("CIK") and i.file_size > 150_000]
    with Pool(6) as pool:
        mine = {c: (n, f) for c, n, f in pool.imap_unordered(partial(figures, path), recent, chunksize=20)}
        by_key = collections.defaultdict(list)
        for c, (_, f) in mine.items():
            for k, v in f.items():
                by_key[k].append((c, v))
        for o, name, f in pool.imap_unordered(partial(figures, path), old, chunksize=40):
            hits = collections.Counter(c for k, v in f.items() for c, w in by_key.get(k, ())
                                       if c > o and agree(v, w))
            for c, n in hits.items():
                shared = len(mine[c][1].keys() & f.keys())
                if n >= MIN_SHARED and n / shared >= MIN_AGREEING:
                    print("\t".join(map(str, (",".join(symbol[c]), c, mine[c][0], o, name, n, shared,
                                              min(k[2] for k in f), max(k[2] for k in f)))), flush=True)


if __name__ == "__main__":
    main(*sys.argv[1:3])
