"""Phase 6: probe candidate sources before registering them.

Registering a URL is a claim that the page carries analyst placements. A 200 is
not that claim: news.microsoft.com/analyst-reports/ returns 200 and serves a
news index with zero placements, and ZS/SNOW/DDOG were once registered on
plausible-looking paths that all 404'd. So a candidate is judged on what the
extractor actually gets out of it, not on the status code.

This module is exploratory and deliberately does NOT write bronze — probing is
not ingestion. Only registry entries earned by a probe should be committed, at
which point the normal fetch path writes bronze for real.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from urllib.parse import urlparse

from src.ingest.analyst import (
    HOST_DELAY_SECONDS,
    AnalystSourceScraper,
    SourceCandidate,
    is_blocked,
    looks_like_document,
)

#: A hub is only worth registering if it carries more than a single placement —
#: one row is a press release, and the registry has a kind for that.
MIN_HUB_ROWS = 2


@dataclass
class Probe:
    """What one candidate URL actually yielded."""

    symbol: str
    url: str
    kind: str
    status: int | None = None
    blocked: bool = False
    fetched: bool = False
    error: str | None = None
    #: Placements the extractor found, before the review gate.
    rows: int = 0
    leader_rows: int = 0
    years: list[int] = field(default_factory=list)
    categories: list[str] = field(default_factory=list)
    #: Categories the review gate would hold (unknown to the category registry).
    unknown_categories: list[str] = field(default_factory=list)

    @property
    def worth_registering(self) -> bool:
        """Whether the evidence supports adding this to the registry."""
        if not self.fetched or self.leader_rows == 0:
            return False
        return self.leader_rows >= (MIN_HUB_ROWS if self.kind == "vendor_hub" else 1)

    @property
    def verdict(self) -> str:
        if self.blocked:
            return "blocked"
        if self.error:
            return "error"
        if not self.fetched:
            return "no-document"
        if self.leader_rows == 0:
            return "no-placements"  # reachable, but the wrong page
        return "register" if self.worth_registering else "thin"

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol, "url": self.url, "kind": self.kind,
            "status": self.status, "verdict": self.verdict, "rows": self.rows,
            "leader_rows": self.leader_rows, "years": sorted(set(self.years)),
            "categories": sorted(set(self.categories)),
            "unknown_categories": sorted(set(self.unknown_categories)),
            "error": self.error,
        }


def probe(symbol: str, url: str, kind: str = "vendor_hub",
          aliases: tuple[str, ...] = (), fetcher=None) -> Probe:
    """Fetch one candidate and report what the extractor gets out of it."""
    from src.transform.analyst_extract import extract_placements, html_to_text
    from src.transform.analyst_normalize import review_reason

    p = Probe(symbol=symbol.upper(), url=url, kind=kind)
    scraper = AnalystSourceScraper(symbol, [], company_aliases=aliases or None)
    get = fetcher or scraper._get

    try:
        p.status, body = get(url)
    except Exception as exc:
        p.error = f"{type(exc).__name__}: {exc}"
        return p

    p.blocked = is_blocked(p.status, body)
    if p.blocked or p.status != 200 or not looks_like_document(body):
        return p
    p.fetched = True

    placements = extract_placements(html_to_text(body), scraper.company_aliases)
    p.rows = len(placements)
    for pl in placements:
        if not pl.is_leader:
            continue
        p.leader_rows += 1
        p.years.append(pl.year)
        p.categories.append(pl.category)
        if review_reason(pl) == "unknown-category":
            p.unknown_categories.append(pl.category)
    return p


def probe_all(candidates: list[tuple[str, str, str]],
              aliases: dict[str, tuple[str, ...]] | None = None,
              fetcher=None) -> list[Probe]:
    """Probe `(symbol, url, kind)` triples, pausing between same-host requests."""
    aliases = aliases or {}
    out: list[Probe] = []
    last_host: str | None = None
    for symbol, url, kind in candidates:
        host = urlparse(url).netloc.lower()
        if host == last_host and fetcher is None:
            time.sleep(HOST_DELAY_SECONDS)
        last_host = host
        out.append(probe(symbol, url, kind, aliases.get(symbol.upper(), ()), fetcher=fetcher))
    return out


def registry_yaml(probes: list[Probe]) -> str:
    """The `symbols:` block to paste into the registry for probes that earned it.

    Emitted rather than written: adding a source is a reviewable decision, and
    the yield numbers behind it belong in the commit message.
    """
    lines: list[str] = []
    for p in probes:
        if not p.worth_registering:
            continue
        yrs = sorted(set(p.years))
        lines.append(f"  {p.symbol}:")
        lines.append(f"    # {p.leader_rows} leader rows, {yrs[0]}-{yrs[-1]}" if yrs else "")
        lines.append(f"    - url: {p.url}")
        lines.append(f"      kind: {p.kind}")
    return "\n".join(line for line in lines if line)


def summarize(probes: list[Probe]) -> dict:
    """Counts by verdict, for reporting a discovery run honestly."""
    counts: dict[str, int] = {}
    for p in probes:
        counts[p.verdict] = counts.get(p.verdict, 0) + 1
    return {
        "probed": len(probes),
        "by_verdict": counts,
        "registerable": [p.symbol for p in probes if p.worth_registering],
    }


def candidates_from_registry_gaps(universe: dict[str, dict],
                                  registered: set[str]) -> list[tuple[str, str, str]]:
    """Un-registered universe entries that carry a candidate URL to try."""
    out: list[tuple[str, str, str]] = []
    for symbol, meta in universe.items():
        if symbol in registered:
            continue
        for cand in (meta.get("candidates") or []):
            out.append((symbol, cand["url"], cand.get("kind", "vendor_hub")))
    return out


__all__ = [
    "MIN_HUB_ROWS", "Probe", "probe", "probe_all", "registry_yaml", "summarize",
    "candidates_from_registry_gaps", "SourceCandidate",
]
