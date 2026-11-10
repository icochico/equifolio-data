"""Filers whose SEC SIC code says lender but whose business is not lending.

The list lives in `sic_overrides.yaml` beside this module (why, and how it was
built, is written there). Every path that classifies a company by its SIC reads
it through `effective_sic`: the profile's sector and industry, the book-value
lens's cohort, and the ratings' lender flag and sector percentiles. The filed
SIC itself is never rewritten; the profile serves it as filed and serves the
code the classifications read as `effective_sic`, which equifolio-api's fair
value reads instead of keeping a copy of this list.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import yaml

PATH = Path(__file__).with_name("sic_overrides.yaml")


@dataclass(frozen=True)
class Override:
    category: str
    sector: str
    industry: str
    #: The SIC every classification reads in place of the filed one.
    sic: str


def _load(path: Path = PATH) -> dict[int, Override]:
    raw = yaml.safe_load(path.read_text()) or {}
    cats = raw.get("categories") or {}
    out: dict[int, Override] = {}
    for cik, cat in (raw.get("overrides") or {}).items():
        c = cats[cat]  # a typo'd category fails at import, not silently
        out[int(cik)] = Override(cat, c["sector"], c["industry"], str(c["sic"]))
    return out


OVERRIDES: dict[int, Override] = _load()

#: One peer code per category ("X00", "X01", ...): no SIC begins with X.
_CATEGORY_CODES: dict[str, str] = {
    cat: f"X{i:02d}" for i, cat in enumerate(sorted({o.category for o in OVERRIDES.values()}))}


def _cik(cik) -> int | None:
    try:
        return int(cik)
    except (TypeError, ValueError):
        return None


def override_for(cik) -> Override | None:
    c = _cik(cik)
    return OVERRIDES.get(c) if c is not None else None


def effective_sic(cik, sic: str | None) -> str:
    """The SIC to classify by: the listed replacement, else the filed code."""
    o = override_for(cik)
    return o.sic if o else (sic or "")


def effective_sics(rows: Iterable[tuple]) -> dict[str, str]:
    """{symbol: effective SIC} from (symbol, filed sic, cik) rows."""
    return {sym: effective_sic(cik, sic) for sym, sic, cik in rows}


def peer_code(cik, sic: str | None) -> str:
    """The code peer ranking compares: a listed filer's category, else its SIC.

    The replacement SIC is the right code for valuation cohorts, but it is a
    catch-all (7374) shared with payroll processors and app makers, and the
    filed one (6199) puts a miner beside lenders: Bitdeer's same-code peers
    were Pagaya, Walker & Dunlop and Wealthfront. A listed filer's peers by
    code are the other filers listed under its category. The code is three
    characters, so SIC's three-digit industry group cannot join two categories
    or a category to a real code.
    """
    o = override_for(cik)
    return _CATEGORY_CODES[o.category] if o else (sic or "")


def is_category(code: str) -> bool:
    """Whether a peer code names a listed category rather than a SIC."""
    return code in _CATEGORY_CODES.values()


def peer_code_sql(cik: str, sic: str) -> str:
    """`peer_code` as a ClickHouse expression over the given CIK and SIC columns."""
    arms = []
    for category, code in _CATEGORY_CODES.items():
        ciks = ",".join(str(c) for c, o in sorted(OVERRIDES.items()) if o.category == category)
        if ciks:
            arms.append(f"toUInt64({cik}) IN ({ciks}), '{code}'")
    return f"multiIf({', '.join(arms)}, {sic})" if arms else sic


def served_classification(cik, sic: str, sector: str, industry: str) -> tuple[str, str, str]:
    """(sector, industry, effective_sic) to serve for a stored profile row."""
    o = override_for(cik)
    if o:
        return o.sector, o.industry, o.sic
    return sector, industry, sic or ""
