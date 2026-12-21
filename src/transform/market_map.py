"""One shared list of markets and country groups for the Compare overlap.

Companies label their revenue differently ("Data Center", "Compute And
Networking", "UNITED STATES"), so to say how much two businesses overlap each
company's segments are first mapped onto one list of markets, and each
geography row onto one set of country groups. This module holds that list
(`metrics/config/markets.yaml`), picks which of a filing's splits to map, and
checks a proposed mapping before it is trusted.

A filing often reports both a product split and a segment split of the same
revenue. We use one, never both, or the revenue would be counted twice.
"""
from __future__ import annotations

from pathlib import Path

import yaml

_PATH = Path(__file__).resolve().parents[2] / "metrics" / "config" / "markets.yaml"
#: A split or a mapping must add up to the total within this fraction.
TOLERANCE = 0.02


def _clean(label: str) -> str:
    s = label.strip().lower()
    if s.endswith("[member]"):
        s = s[: -len("[member]")]
    return " ".join(s.split())


def _load(path: Path | None = None) -> dict:
    return yaml.safe_load((path or _PATH).read_text()) or {}


def load_markets(path: Path | None = None) -> tuple[list[str], list[str]]:
    """(markets, region groups) from the YAML, in its order."""
    raw = _load(path)
    return list(raw["markets"]), list(raw["regions"])


MARKETS, REGION_GROUPS = load_markets()
_CONF = _load()
_ALIASES = {_clean(a): group for group, names in _CONF["regions"].items() for a in names}
_BROAD = {_clean(b) for b in _CONF.get("broad", [])}


def region_group(label: str) -> str | None:
    """Country group of a geography label; None for a broad region that spans
    several groups (Asia Pacific), "Other" for a label we do not know."""
    key = _clean(label)
    if key in _ALIASES:
        return _ALIASES[key]
    if key in _BROAD:
        return None
    return "Other"


def _sum(rows: list[dict]) -> float:
    return sum(float(r["value"]) for r in rows)


def _close(a: float, b: float) -> bool:
    return b > 0 and abs(a - b) <= TOLERANCE * b


def choose_split(rows: list[dict]) -> tuple[str, list[dict]] | None:
    """Which split of one filing period to map: ("product"|"segment", rows).

    Products win when they add up to the total row (else to the segment sum),
    since they are the finer, more comparable cut; otherwise segments; None
    when the filing gives neither."""
    products = [r for r in rows if r["kind"] == "product"]
    segments = [r for r in rows if r["kind"] == "segment"]
    totals = [float(r["value"]) for r in rows if r["kind"] == "total"]
    ref = totals[0] if totals else (_sum(segments) if segments else 0.0)
    if products and _close(_sum(products), ref):
        return "product", products
    if segments:
        return "segment", segments
    return None


def mapping_checks(rows: list[dict], mapping: dict[str, str], total: float) -> bool:
    """True when every row's label maps to a listed market and the mapped
    revenue covers the total within 2%."""
    mapped = 0.0
    for r in rows:
        if mapping.get(r["label"]) not in MARKETS:
            return False
        mapped += float(r["value"])
    return _close(mapped, total)
