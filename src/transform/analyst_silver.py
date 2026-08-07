"""Analyst placements — silver rows.

Turns extracted placements into the canonical, typed rows that land in Parquet
and then ClickHouse. Only rows that passed the review gate are written to the
served dataset; held rows go to a review partition so they are visible without
being counted.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from src.transform.analyst_extract import Placement
from src.transform.analyst_normalize import ReviewItem

if TYPE_CHECKING:
    import polars as pl

#: Column order for the silver dataset (mirrors the ClickHouse table).
SILVER_COLUMNS = (
    "symbol", "firm", "report_type", "category", "category_raw", "year", "tier",
    "region", "is_leader", "source_url", "source_kind", "confidence", "extracted_at",
)


def placement_rows(symbol: str, placements: list[Placement], source_url: str = "",
                   source_kind: str = "vendor_hub",
                   extracted_at: str | None = None) -> list[dict]:
    """Canonical dicts for `placements`, one row per placement."""
    ts = extracted_at or datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="seconds")
    return [
        {
            "symbol": symbol.upper(),
            "firm": p.firm,
            "report_type": p.report_type,
            "category": p.category,
            "category_raw": p.category_raw,
            "year": int(p.year),
            "tier": p.tier,
            "region": p.region,
            "is_leader": bool(p.is_leader),
            "source_url": source_url,
            "source_kind": source_kind,
            "confidence": float(p.confidence),
            "extracted_at": ts,
        }
        for p in placements
    ]


def review_rows(items: list[ReviewItem], extracted_at: str | None = None) -> list[dict]:
    """Canonical dicts for rows held back from the served dataset."""
    ts = extracted_at or datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="seconds")
    return [
        {
            "symbol": i.symbol, "firm": i.firm, "category": i.category, "year": int(i.year),
            "tier": i.tier, "reason": i.reason, "confidence": float(i.confidence),
            "evidence": i.evidence, "source_url": i.source_url, "extracted_at": ts,
        }
        for i in items
    ]


def to_frame(rows: list[dict]) -> "pl.DataFrame":
    """Typed polars frame with a stable schema, even when there are no rows.

    An empty partition must still carry the schema or the loader cannot infer
    column types from it.
    """
    import polars as pl

    schema = {
        "symbol": pl.Utf8, "firm": pl.Utf8, "report_type": pl.Utf8, "category": pl.Utf8,
        "category_raw": pl.Utf8, "year": pl.Int32, "tier": pl.Utf8, "region": pl.Utf8,
        "is_leader": pl.Boolean, "source_url": pl.Utf8, "source_kind": pl.Utf8,
        "confidence": pl.Float32, "extracted_at": pl.Utf8,
    }
    if not rows:
        return pl.DataFrame(schema=schema)
    return pl.DataFrame(rows, schema=schema)
