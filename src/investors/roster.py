"""Who is on the "popular" side of Top Investors: `roster.yaml`, checked."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml

KINDS = ("investor", "fund", "company", "official")


@lru_cache(maxsize=1)
def roster() -> list[dict]:
    rows = yaml.safe_load((Path(__file__).parent / "roster.yaml").read_text())
    seen: set = set()
    for r in rows:
        if r["kind"] not in KINDS or not r["slug"].replace("-", "").isalnum():
            raise ValueError(f"roster: {r}")
        for key in [r["slug"], *r.get("ciks", [])]:
            if key in seen:
                raise ValueError(f"roster: {key} twice")
            seen.add(key)
    return rows
