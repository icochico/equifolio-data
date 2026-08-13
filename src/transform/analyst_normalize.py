"""Analyst placements — Phase 3: merge sources, gate on review, summarise.

Between extraction and serving there are three jobs:

1. **Merge across documents.** A symbol has several sources and they overlap
   partially: Palo Alto's awards hub and its Magic Quadrant blog each carry
   years the other misses, and both repeat the years they share. One series per
   symbol has to come out of that, without counting a shared placement twice.

2. **Gate on review.** The count is only as good as the category names, so a
   category nobody has approved must not silently become its own market and
   inflate the number. Unknown categories are held for review rather than
   served; approving one means adding it to the checked-in alias table, which
   makes every approval a reviewable diff.

3. **Summarise.** Produce the per-year shape the API serves and the Research
   tab already renders.

All pure — no I/O, no network.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from src.transform.analyst_extract import Placement, category_aliases

#: Rows at or above this confidence may be served without human review.
AUTO_ACCEPT_CONFIDENCE = 0.8


@dataclass(frozen=True)
class ReviewItem:
    """A placement held back from the dataset, with why."""

    symbol: str
    firm: str
    category: str
    year: int
    tier: str
    reason: str
    confidence: float
    evidence: str
    source_url: str = ""

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol, "firm": self.firm, "category": self.category,
            "year": self.year, "tier": self.tier, "reason": self.reason,
            "confidence": self.confidence, "evidence": self.evidence,
            "source_url": self.source_url,
        }


@dataclass
class SymbolSummary:
    """What the API serves for one symbol."""

    symbol: str
    years: list[dict] = field(default_factory=list)
    latest_year: int | None = None
    latest_categories: int = 0
    change_vs_prior: int | None = None
    first_year: int | None = None
    firms: list[str] = field(default_factory=list)
    sources_used: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol, "years": self.years, "latest_year": self.latest_year,
            "latest_categories": self.latest_categories,
            "change_vs_prior": self.change_vs_prior, "first_year": self.first_year,
            "firms": self.firms, "sources_used": self.sources_used,
        }


def merge_documents(per_document: dict[str, list[Placement]]) -> list[Placement]:
    """One placement list for a symbol, from several source documents.

    Keyed on (firm, category, year, region): the same award announced on a hub
    and again on a blog is ONE placement. On conflict keep the stronger read —
    a leader row beats a non-leader one for the same key, since a page that
    mentions a placement in passing often omits the tier.
    """
    best: dict[tuple, Placement] = {}
    for _url, placements in sorted(per_document.items()):
        for p in placements:
            key = (p.firm, p.category.lower(), p.year, p.region)
            prev = best.get(key)
            if prev is None or (p.is_leader, p.confidence) > (prev.is_leader, prev.confidence):
                best[key] = p
    return sorted(best.values(), key=lambda p: (-p.year, p.firm, p.category))


def review_reason(p: Placement, known: set[str] | None = None) -> str | None:
    """Why a placement needs review, or None if it can be served as-is."""
    if known is None:
        known = set(category_aliases().values()) | set(category_aliases().keys())
    if not p.in_scope:
        return None  # out-of-scope firms are stored but never served or reviewed
    if p.category.lower() not in {k.lower() for k in known}:
        return "unknown-category"
    if p.confidence < AUTO_ACCEPT_CONFIDENCE:
        return "low-confidence"
    return None


def partition_for_review(
    symbol: str, placements: list[Placement], known: set[str] | None = None,
    source_by_evidence: dict[str, str] | None = None,
) -> tuple[list[Placement], list[ReviewItem]]:
    """Split into (servable, held for review).

    Holding back is deliberate: an unreviewed category name becomes a new market
    in a DISTINCT-category count, so a bad name inflates the headline number.
    """
    accepted: list[Placement] = []
    pending: list[ReviewItem] = []
    for p in placements:
        # Out-of-scope firms are kept in bronze/silver for auditing but are
        # never served and never queued — they are not a reviewer's problem.
        if not p.in_scope:
            continue
        reason = review_reason(p, known)
        if reason is None:
            accepted.append(p)
            continue
        pending.append(ReviewItem(
            symbol=symbol, firm=p.firm, category=p.category, year=p.year, tier=p.tier,
            reason=reason, confidence=p.confidence, evidence=p.evidence,
            source_url=(source_by_evidence or {}).get(p.evidence[:60], ""),
        ))
    return accepted, pending


def propose_categories(placements: list, min_companies: int = 2,
                       symbol_by_placement: dict | None = None,
                       known: set[str] | None = None) -> list[tuple[str, int]]:
    """Unknown categories worth adding, most-corroborated first.

    Registering markets one company at a time is the rate limiter once discovery
    is market-wide, so this turns a pile of held rows into one reviewable batch.
    Ranking by the number of DISTINCT COMPANIES naming a market — not by row
    count — is what keeps a single vendor's idiosyncratic phrasing from
    promoting itself: a real market has several vendors claiming it, an
    extraction artefact has one.

    Returns (category, company_count); the caller still decides what to accept.
    """
    by_cat: dict[str, set[str]] = {}
    for p in placements:
        if not getattr(p, "is_leader", False) or not getattr(p, "in_scope", False):
            continue
        if review_reason(p, known) != "unknown-category":
            continue
        who = (symbol_by_placement or {}).get(id(p), "")
        by_cat.setdefault(p.category, set()).add(who)
    ranked = [(c, len(w)) for c, w in by_cat.items() if len(w) >= min_companies]
    return sorted(ranked, key=lambda x: (-x[1], x[0]))


def categories_yaml(proposals: list[tuple[str, int]]) -> str:
    """The `aliases:` block to paste into analyst_categories.yaml.

    Emitted rather than written: the alias table is the number this dataset
    reports, so every addition stays a reviewable diff.
    """
    lines = []
    for category, n in proposals:
        lines.append(f"  # named by {n} companies")
        lines.append(f"  {category.lower()}: {category}")
    return "\n".join(lines)


def summarize(symbol: str, placements: list[Placement],
              sources_used: list[str] | None = None) -> SymbolSummary:
    """Per-year leader counts, from the first year with any lead.

    Gap years are emitted at zero so the axis reads continuously, and "latest"
    skips a trailing gap so a company is not reported as leading nothing.
    """
    by_year: dict[int, set[str]] = defaultdict(set)
    firms: set[str] = set()
    for p in placements:
        if not p.in_scope:
            continue
        firms.add(p.firm)
        if p.is_leader:
            by_year[p.year].add(p.category.lower())

    summary = SymbolSummary(symbol=symbol, firms=sorted(firms),
                            sources_used=sorted(sources_used or []))
    if not by_year:
        return summary

    lo, hi = min(by_year), max(by_year)
    cats_by_year = {
        y: sorted(c for c in by_year.get(y, set())) for y in range(lo, hi + 1)
    }
    summary.years = [
        {"year": y, "categories": len(cats_by_year[y]), "known_categories": cats_by_year[y]}
        for y in range(lo, hi + 1)
    ]
    with_leads = [y for y in summary.years if y["categories"] > 0]
    if with_leads:
        summary.first_year = with_leads[0]["year"]
        summary.latest_year = with_leads[-1]["year"]
        summary.latest_categories = with_leads[-1]["categories"]
        if len(with_leads) >= 2:
            summary.change_vs_prior = (
                with_leads[-1]["categories"] - with_leads[-2]["categories"]
            )
    return summary


def pending_categories(pending: list[ReviewItem]) -> list[dict]:
    """Distinct unknown categories, most-seen first — the reviewer's worklist.

    Approving one means adding it to analyst_categories.yaml, so the queue
    shrinks by editing checked-in data rather than mutating rows.
    """
    counts: dict[str, dict] = {}
    for item in pending:
        if item.reason != "unknown-category":
            continue
        entry = counts.setdefault(item.category, {
            "category": item.category, "occurrences": 0, "symbols": set(), "example": item.evidence,
        })
        entry["occurrences"] += 1
        entry["symbols"].add(item.symbol)
    out = [
        {**e, "symbols": sorted(e["symbols"])}
        for e in counts.values()
    ]
    return sorted(out, key=lambda e: (-e["occurrences"], e["category"]))
