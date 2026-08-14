"""Phase 3: merging several sources, holding unreviewed rows, summarising."""
from __future__ import annotations

from src.transform.analyst_extract import Placement
from src.transform.analyst_normalize import (
    categories_yaml,
    merge_documents,
    partition_for_review,
    pending_categories,
    propose_categories,
    review_reason,
    summarize,
)

KNOWN = {"Endpoint Protection Platforms", "Managed Detection and Response", "Incident Response"}


def p(category: str, year: int, *, firm: str = "Gartner", tier: str = "Leader",
      leader: bool = True, conf: float = 1.0, region: str = "global",
      in_scope: bool = True, evidence: str = "") -> Placement:
    return Placement(
        firm=firm, report_type="Magic Quadrant", category=category, category_raw=category,
        year=year, tier=tier, region=region, is_leader=leader, in_scope=in_scope,
        confidence=conf, evidence=evidence or f"{category} {year}",
    )


def test_merge_dedupes_the_same_award_across_sources():
    # The Palo Alto shape: a hub and a blog both carry 2025, each carries a year
    # the other misses.
    merged = merge_documents({
        "https://vendor/hub": [p("Endpoint Protection Platforms", 2025), p("Incident Response", 2021)],
        "https://vendor/blog": [p("Endpoint Protection Platforms", 2025), p("Incident Response", 2026)],
    })
    keys = [(x.category, x.year) for x in merged]
    assert keys.count(("Endpoint Protection Platforms", 2025)) == 1, "shared award counted once"
    assert ("Incident Response", 2021) in keys and ("Incident Response", 2026) in keys


def test_merge_keeps_the_stronger_read_on_conflict():
    # A passing mention that omits the tier must not overwrite the real award.
    merged = merge_documents({
        "a": [p("Incident Response", 2025, tier="Leader", leader=True)],
        "b": [p("Incident Response", 2025, tier="Contender", leader=False)],
    })
    assert len(merged) == 1
    assert merged[0].tier == "Leader" and merged[0].is_leader


def test_merge_treats_regions_as_separate_placements():
    merged = merge_documents({
        "a": [p("Managed Detection and Response", 2025, region="global"),
              p("Managed Detection and Response", 2025, region="europe")],
    })
    assert len(merged) == 2, "a regional wave is a distinct evaluation"


def test_unknown_categories_are_held_not_served():
    # The core safety rule: an unreviewed name would become a new market and
    # inflate a DISTINCT-category count.
    assert review_reason(p("Endpoint Protection Platforms", 2025), KNOWN) is None
    assert review_reason(p("Some Invented Market", 2025), KNOWN) == "unknown-category"


def test_low_confidence_rows_are_held_even_when_the_category_is_known():
    assert review_reason(p("Incident Response", 2025, conf=0.6), KNOWN) == "low-confidence"


def test_out_of_scope_firms_are_neither_served_nor_reviewed():
    rows = [p("Whatever Market", 2025, firm="Frost & Sullivan", in_scope=False)]
    accepted, pending = partition_for_review("CRWD", rows, KNOWN)
    assert accepted == [] and pending == [], "stored for audit, but not a reviewer's problem"


def test_partition_splits_and_attributes_the_source():
    rows = [
        p("Endpoint Protection Platforms", 2025, evidence="epp evidence"),
        p("Brand New Market", 2025, evidence="new evidence"),
    ]
    accepted, pending = partition_for_review(
        "CRWD", rows, KNOWN, source_by_evidence={"new evidence": "https://vendor/hub"},
    )
    assert [a.category for a in accepted] == ["Endpoint Protection Platforms"]
    assert len(pending) == 1
    assert pending[0].reason == "unknown-category"
    assert pending[0].source_url == "https://vendor/hub", "reviewer needs the citation"


def test_summary_fills_gap_years_and_reports_the_trend():
    rows = [
        p("Endpoint Protection Platforms", 2021),
        p("Endpoint Protection Platforms", 2024),
        p("Incident Response", 2024),
        p("Managed Detection and Response", 2024),
    ]
    s = summarize("CRWD", rows, sources_used=["https://vendor/hub"])
    assert [(y["year"], y["categories"]) for y in s.years] == [
        (2021, 1), (2022, 0), (2023, 0), (2024, 3),
    ], "gap years appear at zero so the axis is continuous"
    assert s.first_year == 2021
    assert s.latest_year == 2024 and s.latest_categories == 3
    assert s.change_vs_prior == 2, "vs the previous year that had leads, not 2023"
    assert s.sources_used == ["https://vendor/hub"]


def test_summary_counts_distinct_categories_not_reports():
    # Two firms naming the same market is ONE category led.
    rows = [
        p("Endpoint Protection Platforms", 2025, firm="Gartner"),
        p("Endpoint Protection Platforms", 2025, firm="Forrester"),
    ]
    s = summarize("CRWD", rows)
    assert s.latest_categories == 1
    assert s.firms == ["Forrester", "Gartner"]


def test_summary_ignores_non_leader_tiers_and_empty_input():
    rows = [p("Incident Response", 2025, tier="Visionary", leader=False)]
    s = summarize("CRWD", rows)
    assert s.years == [] and s.latest_categories == 0 and s.first_year is None
    assert s.firms == ["Gartner"], "the firm still evaluated them"


def test_pending_categories_ranks_the_reviewer_worklist():
    rows = [p("Mystery Market", 2025), p("Mystery Market", 2024), p("Other Market", 2025)]
    _, pending = partition_for_review("CRWD", rows, KNOWN)
    work = pending_categories(pending)
    assert work[0]["category"] == "Mystery Market" and work[0]["occurrences"] == 2
    assert work[0]["symbols"] == ["CRWD"]
    assert [w["category"] for w in work] == ["Mystery Market", "Other Market"]


def test_proposals_rank_by_how_many_companies_corroborate_a_market():
    """A real market has several vendors claiming it; an extraction artefact has
    one. Ranking by rows instead would let one loud filer promote its own noise.
    """
    a1, a2 = p("Observability Platforms", 2025), p("Observability Platforms", 2024)
    b = p("Observability Platforms", 2025)
    solo = p("Emea Industrial Iot For Oil And Gas", 2025)
    owner = {id(a1): "DDOG", id(a2): "DDOG", id(b): "DT", id(solo): "WIT"}

    props = propose_categories([a1, a2, b, solo], symbol_by_placement=owner, known=KNOWN)
    assert props == [("Observability Platforms", 2)], "two companies, not three rows"
    assert all(c != "Emea Industrial Iot For Oil And Gas" for c, _ in props)


def test_a_known_category_is_never_proposed():
    known = p("Endpoint Protection Platforms", 2025)
    assert propose_categories([known], min_companies=1, known=KNOWN,
                              symbol_by_placement={id(known): "CRWD"}) == []


def test_non_leader_and_out_of_scope_rows_do_not_drive_the_registry():
    chal = p("Some Market", 2025, tier="Challenger", leader=False)
    out = p("Other Market", 2025, in_scope=False)
    owner = {id(chal): "FTNT", id(out): "X"}
    assert propose_categories([chal, out], min_companies=1, known=KNOWN,
                              symbol_by_placement=owner) == []


def test_proposals_render_as_a_pasteable_reviewable_block():
    out = categories_yaml([("Observability Platforms", 3)])
    assert "observability platforms: Observability Platforms" in out
    assert "named by 3 companies" in out, "the evidence travels with the diff"


def test_the_alias_table_has_no_duplicate_keys():
    """YAML keeps the LAST duplicate silently, so a second definition of a key
    can quietly override the first. Three review batches introduced five."""
    import re
    from pathlib import Path

    import src.transform.analyst_extract as ex

    text = Path(ex._ALIAS_PATH).read_text()
    keys = [m.group(1).strip()
            for m in re.finditer(r"^  ([^#\s][^:]*):", text, re.M)]
    dupes = {k for k in keys if keys.count(k) > 1}
    assert not dupes, f"duplicate alias keys: {sorted(dupes)}"
