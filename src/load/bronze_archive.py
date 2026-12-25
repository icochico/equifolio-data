"""Compress bronze partitions no job reads any more.

Bronze is the raw download, kept so a parse can be re-run against exactly what
was fetched. Every ingest writes and reads its OWN run date's partition
(`bronze/<source>/<dataset>/dt=<as_of>`), so a partition a couple of weeks old
is only ever read by a person re-parsing history. Kept as loose JSON and HTML it
had grown to 49 GiB by September 2026 — companyfacts JSON compresses about 27×
and filing HTML about 4×, so each old partition becomes one `.tar.zst` beside
where it was, and nothing is lost.

Only `dt=*` folders three levels down are touched. A folder that is not a run
partition — `bronze/release_text`, a cache read on every run — is left alone.

To read an archive back:  `tar --zstd -xf dt=2026-09-04.tar.zst`
"""
from __future__ import annotations

import os
import shutil
import tarfile
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

#: Days a partition stays loose before it is archived.
ARCHIVE_AFTER_DAYS = int(os.environ.get("BRONZE_ARCHIVE_AFTER_DAYS", "14"))
#: zstd level: 10 is within a few percent of the maximum ratio on this data
#: at a fraction of the time, and uses every core.
ZSTD_LEVEL = 10
SUFFIX = ".tar.zst"


@dataclass
class Archived:
    path: Path
    files: int
    bytes_in: int
    bytes_out: int


def partition_date(path: Path) -> date:
    """The run date a partition is named for, else the day it was last written.

    Most are `dt=2026-09-04`; some carry a suffix (`dt=2026-09-28-ipo`) and a
    few name a run rather than a day (`dt=rebuild-20260930b`), which fall back
    to the folder's modification time.
    """
    stamp = path.name.removeprefix("dt=")[:10]
    try:
        return date.fromisoformat(stamp)
    except ValueError:
        return datetime.fromtimestamp(path.stat().st_mtime, UTC).date()


def candidates(bronze: Path, older_than_days: int = ARCHIVE_AFTER_DAYS,
               today: date | None = None) -> list[Path]:
    """Run partitions older than the cutoff, still loose."""
    today = today or datetime.now(UTC).date()
    out = []
    for p in sorted(bronze.glob("*/*/dt=*")):
        if p.is_dir() and (today - partition_date(p)).days > older_than_days:
            out.append(p)
    return out


def archive_partition(path: Path) -> Archived:
    """Pack one partition into `<name>.tar.zst` beside it, then remove it.

    Written to a temporary name and read back before the folder is deleted, so
    an interrupted run leaves the loose files in place, never a half archive
    in their stead.
    """
    import zstandard

    files = sorted(f for f in path.rglob("*") if f.is_file())
    bytes_in = sum(f.stat().st_size for f in files)
    target = path.with_name(path.name + SUFFIX)
    tmp = path.with_name(path.name + SUFFIX + ".tmp")
    cctx = zstandard.ZstdCompressor(level=ZSTD_LEVEL, threads=-1)
    with open(tmp, "wb") as fh, cctx.stream_writer(fh) as zw, tarfile.open(fileobj=zw, mode="w|") as tar:
        for f in files:
            tar.add(f, arcname=str(f.relative_to(path.parent)))

    with open(tmp, "rb") as fh, zstandard.ZstdDecompressor().stream_reader(fh) as zr, \
            tarfile.open(fileobj=zr, mode="r|") as tar:
        stored = sum(1 for m in tar if m.isfile())
    if stored != len(files):
        tmp.unlink()
        raise OSError(f"{path}: archive holds {stored} of {len(files)} files")
    if target.exists():
        # The folder came back after it was packed (a late re-ingest): its
        # archive would have been replaced by the newer files alone.
        n = 2
        while (target := path.with_name(f"{path.name}.{n}{SUFFIX}")).exists():
            n += 1
    os.replace(tmp, target)
    shutil.rmtree(path)
    return Archived(target, len(files), bytes_in, target.stat().st_size)


def archive_bronze(root: Path | str | None = None, older_than_days: int = ARCHIVE_AFTER_DAYS,
                   today: date | None = None) -> list[Archived]:
    """Archive every run partition past the cutoff. Returns what was packed."""
    root = Path(root or os.environ.get("DATA_DIR", "./data"))
    done = []
    for p in candidates(root / "bronze", older_than_days, today):
        a = archive_partition(p)
        print(f"[bronze] {p.relative_to(root)}: {a.files:,} files, "
              f"{a.bytes_in / 2**20:,.0f} MiB -> {a.bytes_out / 2**20:,.0f} MiB", flush=True)
        done.append(a)
    return done


if __name__ == "__main__":  # pragma: no cover - operator entry point
    import sys

    days = int(sys.argv[1]) if len(sys.argv) > 1 else ARCHIVE_AFTER_DAYS
    packed = archive_bronze(older_than_days=days)
    saved = sum(a.bytes_in - a.bytes_out for a in packed)
    print(f"[bronze] {len(packed)} partitions archived, {saved / 2**30:,.1f} GiB saved")
