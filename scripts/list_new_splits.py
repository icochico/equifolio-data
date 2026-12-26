"""What a run of `ingest.splits` would change in the stored splits, before it runs.

A wrongly accepted split ruins a whole price and per-share history, and the
weekly run replaces the table. This reads the companyfacts archive already on
disk and the stored splits, writes nothing to either, and lists:

  ADD     a split the rule accepts and the table lacks
  DROP    a stored split the rule no longer yields
  REDATE  the same ratio at another date

each with its evidence: the rule that accepted it (counts, product or inverse;
see `splits.corroborated`), what the filings tagged, and the share counts filed
on both sides of the date. The rule is run whole, so a split the archive has
taken in since the last run is listed too.

    python scripts/list_new_splits.py                       # the archive in DATA_DIR, the live table
    python scripts/list_new_splits.py --symbols SNEX,CVNA
    python scripts/list_new_splits.py --zip companyfacts.zip --tickers symbols.tsv --stored splits.tsv

`symbols.tsv` has `symbol<TAB>cik` a line (without it, SEC's ticker file, which
the run itself uses); `splits.tsv` has `symbol<TAB>date<TAB>ratio` (without it,
SELECTs on ClickHouse). The whole market takes a minute or two: only the few
thousand filers that tag a split ratio at all are parsed.
"""
from __future__ import annotations

import argparse
import collections
import csv
import json
import os
import sys
import zipfile
from multiprocessing import Pool
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.ingest import splits  # noqa: E402

#: Evidence lines printed per split.
SHOWN = 6

_archive: zipfile.ZipFile | None = None


def evidence(cf: dict, date: str) -> list[str]:
    """The share counts filed before `date` and again from it on, latest periods
    first, then the cover counts either side of it."""
    lines = []
    for tag in splits._SHARE_TAGS:
        by_period: dict[tuple, dict[str, float]] = {}
        for p in splits._points(cf, tag):
            if p.get("end") and p.get("filed") and isinstance(p.get("val"), (int, float)) and p["val"] > 0:
                by_period.setdefault((p["end"], p.get("start") or ""), {})[p["filed"]] = float(p["val"])
        for (end, start), filed in by_period.items():
            old = [f for f in filed if f < date and splits._days(f, date) <= splits.SHARE_WINDOW_DAYS]
            new = [f for f in filed if f >= date and splits._days(f, date) <= splits.SHARE_WINDOW_DAYS]
            if old and new:
                a, b = max(old), max(new)
                lines.append((end, f"{tag} {start + '..' if start else ''}{end}: "
                                   f"{filed[a]:,.0f} (filed {a}) -> {filed[b]:,.0f} (filed {b}), "
                                   f"x{filed[b] / filed[a]:.4g}"))
    out = [text for _, text in sorted(lines, reverse=True)[:SHOWN]]
    if len(lines) > SHOWN:
        out.append(f"and {len(lines) - SHOWN} more counts filed on both sides")
    cover = (cf.get("facts") or {}).get("dei", {}).get("EntityCommonStockSharesOutstanding") or {}
    covers = sorted((p["end"], p.get("filed") or "", p["val"]) for pts in (cover.get("units") or {}).values()
                    for p in pts if p.get("end") and isinstance(p.get("val"), (int, float)))
    near = [c for c in covers if c[0] < date][-2:] + [c for c in covers if c[0] >= date][:2]
    if near:
        out.append("covers: " + ", ".join(f"{v:,.0f} at {end}" for end, _, v in near))
    return out or ["no share count filed on both sides, and no cover"]


def differences(cf: dict, stored: list[tuple[str, float]]) -> list[dict]:
    """{change, dt, ratio, was, rule, tagged, evidence} for one filer."""
    notes: list[dict] = []
    accepted, _ = splits.corroborated(cf, notes)
    new = [s for s in accepted if not any(d == s[0] and abs(r / s[1] - 1) < 1e-6 for d, r in stored)]
    gone = [s for s in stored if not any(d == s[0] and abs(r / s[1] - 1) < 1e-6 for d, r in accepted)]
    out = []
    for date, ratio in new:
        was = min((g for g in gone if splits._same_ratio(g[1], ratio)
                   and splits._days(g[0], date) <= splits.SHARE_WINDOW_DAYS),
                  key=lambda g: splits._days(g[0], date), default=None)
        if was:
            gone.remove(was)
        # A split recorded at one date of two tagged months apart has the note of either.
        note = min((n for n in notes if splits._same_ratio(n["ratio"], ratio)),
                   key=lambda n: splits._days(n["dt"], date), default=None)
        out.append({"change": "REDATE" if was else "ADD", "dt": date, "ratio": ratio,
                    "was": was[0] if was else "", "rule": note["rule"] if note else "",
                    "tagged": f"{note['tagged']:g} at {note['tagged_dt']}" if note else "",
                    "evidence": evidence(cf, date)})
    tagged = ", ".join(f"{r:g} at {d}" for d, r in splits.declared_splits(cf)) or "nothing"
    out += [{"change": "DROP", "dt": d, "ratio": r, "was": "", "rule": "", "tagged": tagged,
             "evidence": evidence(cf, d)} for d, r in gone]
    return out


def _open(path: str) -> None:
    global _archive
    _archive = zipfile.ZipFile(path)


def _one(job: tuple[int, dict[str, list]]) -> tuple[list[tuple[str, dict]], int, int]:
    """(changes by symbol, 1 if the filer tags a split, 1 if it is not in the archive)."""
    cik, stored = job
    try:
        raw = _archive.read(f"CIK{cik:010d}.json")
    except KeyError:
        cf, missing = {}, 1
    else:
        # A file that never names the tag has no split: most, and not parsed.
        missing = 0
        cf = json.loads(raw) if b"StockholdersEquityNoteStockSplitConversionRatio" in raw else {}
    if not cf and not any(stored.values()):
        return [], 0, missing
    found: list[tuple[str, dict]] = []
    seen: dict[tuple, list[dict]] = {}
    for symbol, rows in stored.items():  # listings of one filer mostly hold the same splits
        key = tuple(rows)
        if key not in seen:
            seen[key] = differences(cf, rows)
        found += [(symbol, d) for d in seen[key]]
    return found, int(bool(cf)), missing


def _tsv(path: str) -> list[list[str]]:
    with open(path) as fh:
        return [row for row in csv.reader(fh, delimiter="\t") if row]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--zip", default=str(Path(os.environ.get("DATA_DIR", "./data")) / "bulk" / "companyfacts.zip"))
    ap.add_argument("--tickers", help="symbol<TAB>cik")
    ap.add_argument("--stored", help="symbol<TAB>date<TAB>ratio")
    ap.add_argument("--symbols", help="only these, comma-separated")
    ap.add_argument("--jobs", type=int, default=min(6, os.cpu_count() or 1))
    args = ap.parse_args()
    if not zipfile.is_zipfile(args.zip):
        print(f"no companyfacts archive at {args.zip}: name it with --zip (nothing is downloaded)")
        return 1
    if args.tickers:
        ciks = {r[0].upper(): int(r[1]) for r in _tsv(args.tickers)}
    else:
        from src.ingest.symbols import fetch_symbols

        ciks = {r["ticker"].upper(): int(r["cik"]) for r in fetch_symbols() if r.get("ticker") and r.get("cik")}
    if args.stored:
        rows = _tsv(args.stored)
    else:
        from src.cli import _ch_client

        rows = _ch_client().query("SELECT symbol, toString(dt), amount FROM corporate_actions FINAL "
                                  "WHERE kind = 'split' ORDER BY symbol, dt").result_rows
    stored: dict[str, list[tuple[str, float]]] = collections.defaultdict(list)
    for symbol, dt, ratio, *_ in rows:
        stored[symbol.upper()].append((str(dt), float(ratio)))
    wanted = {s.strip().upper() for s in args.symbols.split(",")} if args.symbols else None

    filers: dict[int, dict[str, list]] = collections.defaultdict(dict)
    for symbol, cik in ciks.items():
        if wanted is None or symbol in wanted:
            filers[cik][symbol] = stored.get(symbol, [])
    changes: list[tuple[str, dict]] = []
    tagging = absent = 0
    with Pool(args.jobs, _open, (args.zip,)) as pool:
        for found, tags, missing in pool.imap_unordered(_one, sorted(filers.items()), chunksize=20):
            changes += found
            tagging, absent = tagging + tags, absent + missing
    for change in ("ADD", "DROP", "REDATE"):
        for symbol, d in sorted((c for c in changes if c[1]["change"] == change),
                                key=lambda c: (c[1]["rule"], c[0], c[1]["dt"])):
            was = f" (was {d['was']})" if d["was"] else ""
            print(f"\n{change} {symbol} {d['dt']}{was} {d['ratio']:g} [{d['rule'] or 'not accepted'}] "
                  f"tagged {d['tagged']}")
            for line in d["evidence"]:
                print(f"    {line}")
    # The run rewrites the table from the ticker file, so these go too.
    unlisted = sorted(s for s in stored if s not in ciks and (wanted is None or s in wanted))
    if unlisted:
        print(f"\nstored but not in the ticker file, so dropped by a run ({len(unlisted)}): {', '.join(unlisted)}")
    n = collections.Counter((d["change"], d["rule"]) for _, d in changes)
    print(f"\n{len(filers):,} filers, {tagging:,} tag a split ratio, {absent:,} not in the archive")
    for (change, rule), k in sorted(n.items()):
        print(f"  {change} {rule}: {k}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
