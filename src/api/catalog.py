"""Metric catalog: the registry's metric/score metadata, for API discoverability
and input validation. Read straight from metrics/registry/*.yaml (no engine
dependency); facts.yaml is excluded (facts aren't served as metrics).
"""
from __future__ import annotations

import functools
import glob
import os

import yaml

_REG_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "metrics", "registry")


@functools.lru_cache(maxsize=1)
def catalog() -> dict[str, dict]:
    out: dict[str, dict] = {}
    for path in sorted(glob.glob(os.path.join(_REG_DIR, "*.yaml"))):
        if os.path.basename(path) == "facts.yaml":
            continue
        for d in yaml.safe_load(open(path)) or []:
            if isinstance(d, dict) and "id" in d:
                out[d["id"]] = {
                    "id": d["id"],
                    "name": d.get("name", d["id"]),
                    "category": d.get("category", ""),
                    "unit": d.get("unit", ""),
                    "tier": d.get("tier"),
                }
    return out


def metric_ids() -> set[str]:
    return set(catalog())
