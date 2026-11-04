"""Drop guidance rows a re-read replaced (operator tool; dry run by default).

    python -m src.ingest.company_guidance_prune backfill-guidance-20261021 [--apply]

A filing the backfill re-read is authoritative in the backfill's partition.
Its rows in older partitions that the new parser no longer produces (Aehr's
half-year outlooks, stored as years) are removed. Each changed part
is first copied to data/quarantine/company_guidance-<dt>-pruned-by-<as_of>/, then
rewritten without them. Then ClickHouse drops every row of the re-read
filings, and every company_guidance partition is reloaded, so the table holds
exactly the silver.

The re-read filings are listed in
bronze/guidance_reads/company_guidance-<as_of>.txt, written by that run's
ingest_filings (the file is keyed by silver dataset).

The 8-K classifier's dataset, company_guidance_8k, loads into the same
ClickHouse table, so the delete removes its rows for any re-read filing it
also read. Every company_guidance_8k partition is reloaded after the delete
too; the dry run counts how many re-read filings that touches.
"""
from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path

import polars as pl

from src.ingest.company_guidance import reads_path, superseded


_ACCESSION = re.compile(r"^\d{10}-\d{2}-\d{6}$")


def checked_accessions(lines) -> set[str]:
    """The accessions in a reads file: blank lines ignored, a malformed one aborts."""
    found = {x.strip() for x in lines if x.strip()}
    bad = sorted(a for a in found if not _ACCESSION.match(a))
    if bad:
        raise SystemExit(f"malformed accession(s) in the reads file: {bad}")
    return found


def reread_in(parts, reread: set[str]) -> set[str]:
    """The re-read accessions that also appear in any of these silver frames."""
    seen: set[str] = set()
    for df in parts:
        if df.height:
            seen.update(df.get_column("accession").to_list())
    return seen & reread


def main(as_of: str, apply: bool) -> None:  # pragma: no cover - operator tool
    root = Path(os.environ.get("DATA_DIR", "./data"))
    silver = root / "silver" / "company_guidance"
    reread = checked_accessions(
        reads_path(root, "company_guidance", as_of).read_text().splitlines())
    if not reread:
        print(f"no re-read filings recorded for {as_of}; nothing to prune")
        return
    # Every part of the partition: a day's runs each write their own.
    parts = sorted((silver / f"dt={as_of}").glob("*.parquet"))
    new = pl.concat([pl.read_parquet(f) for f in parts], how="diagonal_relaxed")
    total = 0
    changed: list[Path] = []
    for part in sorted(silver.glob("dt=*")):
        if part.name == f"dt={as_of}":
            continue
        for f in sorted(part.glob("*.parquet")):
            old = pl.read_parquet(f)
            drop = superseded(old, new, reread)
            if not drop.height:
                continue
            total += drop.height
            changed.append(f)
            sample = drop.head(3).select("accession", "metric", "period_end").rows()
            print(f"{part.name}/{f.name}: {drop.height} superseded (e.g. {sample})")
            if apply:
                q = root / "quarantine" / f"company_guidance-{part.name[3:]}-pruned-by-{as_of}"
                if (q / f.name).exists():
                    raise SystemExit(f"{q / f.name} already exists; refusing to overwrite")
                q.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, q / f.name)
                old.join(drop.select("accession", "metric", "basis", "period_end"),
                         on=["accession", "metric", "basis", "period_end"], how="anti"
                         ).write_parquet(f)
    print(f"{total} row(s) superseded in {len(changed)} part(s); {len(reread)} filings re-read")
    eightk = root / "silver" / "company_guidance_8k"
    eightk_parts = sorted(p for p in eightk.glob("dt=*") if any(p.glob("*.parquet")))
    shared = reread_in((pl.read_parquet(f, columns=["accession"])
                        for p in eightk_parts for f in sorted(p.glob("*.parquet"))), reread)
    print(f"{len(shared)} re-read filing(s) also in company_guidance_8k; its "
          f"{len(eightk_parts)} partition(s) are reloaded after the delete")
    if not apply:
        print("dry run: nothing changed (pass --apply)")
        return
    from src.cli import _ch_client
    from src.load.clickhouse import load

    ch = _ch_client()
    # checked_accessions guarantees \d{10}-\d{2}-\d{6}, so quoted literals are safe.
    accessions = ", ".join(f"'{a}'" for a in sorted(reread))
    ch.command(f"ALTER TABLE company_guidance DELETE WHERE accession IN ({accessions}) "
               "SETTINGS mutations_sync = 2")
    for part in sorted(silver.glob("dt=*")):
        if any(part.glob("*.parquet")):
            load(ch, "company_guidance", part.name[3:])
    # company_guidance_8k shares the table, so the delete took its rows too.
    for part in eightk_parts:
        load(ch, "company_guidance_8k", part.name[3:])
    print("deleted and reloaded")


if __name__ == "__main__":  # pragma: no cover
    main(sys.argv[1], "--apply" in sys.argv[2:])
