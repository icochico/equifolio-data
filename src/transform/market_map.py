"""One shared list of markets and country groups for the Compare overlap.

Companies label their revenue differently ("Data Center", "Compute And
Networking", "UNITED STATES"), so to say how much two businesses overlap each
company's revenue lines are first mapped onto one list of markets, and each
geography row onto one set of country groups. This module holds that list
(`metrics/config/markets.yaml`) and checks a proposed mapping before it is
trusted. Which of a filing's splits to map is `segment_markets.annual_split`.
"""
from __future__ import annotations

from pathlib import Path

import yaml

_PATH = Path(__file__).resolve().parents[2] / "metrics" / "config" / "markets.yaml"
#: Region of a label in no list: it could be anywhere.
REST_OF_WORLD = "Rest of world"


def _clean(label: str) -> str:
    s = label.strip().lower()
    if s.endswith("[member]"):
        s = s[: -len("[member]")]
    return " ".join(s.replace(",", " ").replace("&", " and ").split())


_CONF = yaml.safe_load(_PATH.read_text())
#: market -> what it covers, in the YAML's order.
MARKET_GLOSS: dict[str, str] = dict(_CONF["markets"])
MARKETS: list[str] = list(MARKET_GLOSS)
REGION_GROUPS: list[str] = list(_CONF["regions"])
#: broad region -> the country groups its revenue may fall in.
REGION_SPANS: dict[str, frozenset[str]] = {
    name: frozenset(b["spans"]) for name, b in _CONF["broad"].items()}
_REGION_OF = {_clean(x): group for group, names in _CONF["regions"].items() for x in names}
_REGION_OF |= {_clean(x): name for name, b in _CONF["broad"].items() for x in b["labels"]}


def region_group(label: str) -> str:
    """The country group of a geography label, or the broad region
    (`REGION_SPANS`) it is; `Rest of world` for a label we do not know."""
    return _REGION_OF.get(_clean(label), REST_OF_WORLD)


def mapping_checks(labels: list[str], mapping: dict[str, str]) -> bool:
    """True when every revenue line is mapped to a listed market. (That the
    lines make up the company's revenue is `annual_split`'s to ensure.)"""
    return bool(labels) and all(mapping.get(x) in MARKET_GLOSS for x in labels)
