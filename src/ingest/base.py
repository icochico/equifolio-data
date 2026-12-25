"""BaseScraper: the contract every source implements.

Pipeline per (dataset, date):
    fetch()        -> write bronze EXACTLY as received (immutable, never mutated)
    parse(bronze)  -> a validated polars DataFrame (typed, canonical columns)
    write_silver() -> Parquet, atomic (tmp file + rename)

Rules (see plan.md "Conventions"):
- Bronze is written before parsing; if parsing breaks, fix the parser and re-run
  from bronze — never hand-edit silver.
- Idempotent: re-running any (dataset, date) overwrites deterministically.
- Descriptive User-Agent; respect per-source rate limits.
"""
from __future__ import annotations

import abc
import os
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # keep polars out of import path for lightweight tests
    import polars as pl


def write_atomic(path: Path, text: str) -> None:
    """Write a bronze file whole or not at all. An existing file is trusted as
    fetched, so one cut off by a kill would be read as the document for good."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def reuse(old: Path, new: Path) -> None:
    """Put a document already on disk at `new`: linked, or copied where the
    file system has no links. Bronze is never edited in place, so sharing the
    bytes is safe."""
    if old == new:
        return
    try:
        os.link(old, new)
    except OSError:
        tmp = new.with_name(f"{new.name}.{os.getpid()}.tmp")
        shutil.copyfile(old, tmp)
        os.replace(tmp, new)


class BaseScraper(abc.ABC):
    #: source id, e.g. "stooq"; used in bronze path data/bronze/{source}/...
    source: str
    #: dataset id, e.g. "eod"; used in silver path data/silver/{dataset}/...
    dataset: str

    def __init__(self, data_dir: str | os.PathLike[str] | None = None) -> None:
        self.data_dir = Path(data_dir or os.environ.get("DATA_DIR", "./data"))

    # --- paths ---------------------------------------------------------------
    def bronze_dir(self, date: str) -> Path:
        return self.data_dir / "bronze" / self.source / self.dataset / f"dt={date}"

    def silver_path(self, date: str) -> Path:
        return self.data_dir / "silver" / self.dataset / f"dt={date}" / "data.parquet"

    # --- contract ------------------------------------------------------------
    @abc.abstractmethod
    def fetch(self, date: str) -> Path:
        """Download raw payload(s) for `date`; write under bronze_dir; return dir."""

    @abc.abstractmethod
    def parse(self, bronze_dir: Path) -> "pl.DataFrame":
        """Parse bronze into a validated, typed DataFrame with canonical columns."""

    # --- orchestration (shared) ---------------------------------------------
    def write_silver(self, df: "pl.DataFrame", date: str) -> Path:
        out = self.silver_path(date)
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(".parquet.tmp")
        df.write_parquet(tmp)
        os.replace(tmp, out)  # atomic
        return out

    def run(self, date: str) -> Path:
        bronze = self.fetch(date)
        df = self.parse(bronze)
        return self.write_silver(df, date)
