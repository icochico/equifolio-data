"""Analyst placements Phase 2: deterministic extraction from vendor documents."""
from __future__ import annotations

from src.transform.analyst_extract import (
    extract_placements,
    html_to_text,
    is_leader_placement,
    leader_counts_by_year,
    normalize_category,
)

# Shaped like real vendor hub text: headings run into body copy with no
# sentence breaks once the HTML is stripped.
HUB = (
    "Awards and Recognition "
    "CrowdStrike Named a Leader in the 2025 Gartner Magic Quadrant for Endpoint Protection "
    "Platforms CrowdStrike has been named a Leader for the sixth time. Download report "
    "CrowdStrike Named a Visionary in the 2025 Gartner Magic Quadrant for Security Information "
    "and Event Management Download report "
    "CrowdStrike Named a Leader in The Forrester Wave: Managed Detection and Response Services, "
    "Q1 2025 According to Forrester, CrowdStrike leads. Download report "
    "CrowdStrike Named a Strong Performer in The Forrester Wave: Unified Vulnerability "
    "Management Solutions, Q3 2025 Download report "
    "CrowdStrike Named a Leader in the IDC MarketScape: Worldwide Incident Response 2025 Vendor "
    "Assessment Download report "
    "CrowdStrike Named a Leader in the 2025 Frost Radar: Cloud Workload Protection Platforms "
    "CrowdStrike Named a Customers' Choice in the 2025 Gartner Peer Insights for Endpoint "
    "Protection Platforms 98% of customers recommend"
)


def test_html_to_text_drops_scripts_and_tags():
    raw = "<html><head><style>.a{color:red}</style><script>var x='Leader';</script></head>" \
          "<body><h1>Named a Leader</h1><p>in&nbsp;the 2025 report</p></body></html>"
    t = html_to_text(raw)
    assert "Named a Leader" in t and "in the 2025 report" in t
    assert "color:red" not in t and "var x" not in t, "script/style contents must not leak"


def test_peer_insights_is_never_a_leader_placement():
    # The rule that keeps counts honest: Customers' Choice is a review award,
    # not a ranked quadrant. Counting it would badly inflate every vendor.
    assert not is_leader_placement("Customers' Choice", "Peer Insights")
    assert not is_leader_placement("Leader", "Peer Insights"), "report must also be ranked"
    assert is_leader_placement("Leader", "Magic Quadrant")
    assert is_leader_placement("Overall Leader", "Leadership Compass")
    assert not is_leader_placement("Visionary", "Magic Quadrant")
    assert not is_leader_placement("Strong Performer", "Wave")


def test_normalize_category_collapses_aliases_and_acronyms():
    # These must land on ONE market or the company appears to lead two.
    assert normalize_category("Endpoint Protection")[0] == "Endpoint Protection Platforms"
    assert normalize_category("EPP")[0] == "Endpoint Protection Platforms"
    assert normalize_category("Managed Detection and Response Services")[0] == \
        "Managed Detection and Response"


def test_normalize_category_extracts_region_and_strips_noise():
    cat, region = normalize_category("Managed Detection and Response Services in Europe")
    assert cat == "Managed Detection and Response" and region == "europe"
    cat, region = normalize_category("Worldwide Incident Response 2025 Vendor Assessment")
    assert cat == "Incident Response" and region == "global"


def test_normalize_category_cuts_at_the_next_claim():
    # Stripped HTML runs the next sentence straight on; the category must not
    # swallow it.
    cat, _ = normalize_category(
        "Attack Surface Management, According to Forrester, CrowdStrike balances SecOps"
    )
    assert cat == "Attack Surface Management"
    cat, _ = normalize_category("Endpoint Protection Platforms CrowdStrike has been named a Leader",
                                ("CrowdStrike",))
    assert cat == "Endpoint Protection Platforms"


def test_extract_discriminates_tiers_on_realistic_text():
    ps = {(p.firm, p.category): p for p in extract_placements(HUB, ("CrowdStrike",))}

    epp = ps[("Gartner", "Endpoint Protection Platforms")]
    assert (epp.tier, epp.year, epp.is_leader) == ("Leader", 2025, True)

    # Same firm, same year, different market -> Visionary, must not count.
    siem = ps[("Gartner", "Security Information and Event Management")]
    assert (siem.tier, siem.is_leader) == ("Visionary", False)

    mdr = ps[("Forrester", "Managed Detection and Response")]
    assert (mdr.tier, mdr.is_leader) == ("Leader", True)

    vm = ps[("Forrester", "Unified Vulnerability Management")]
    assert (vm.tier, vm.is_leader) == ("Strong Performer", False)


def test_out_of_scope_firms_are_captured_but_not_counted():
    ps = extract_placements(HUB, ("CrowdStrike",))
    frost = [p for p in ps if p.firm == "Frost & Sullivan"]
    assert frost, "kept for auditing rather than silently dropped"
    assert all(not p.in_scope for p in frost)


def test_leader_counts_use_distinct_in_scope_categories():
    counts = leader_counts_by_year(extract_placements(HUB, ("CrowdStrike",)))
    # 2025 leaders in scope: Gartner EPP, Forrester MDR, IDC Incident Response.
    # Excluded: Gartner SIEM (Visionary), Forrester VM (Strong Performer),
    # Frost Radar CWPP (out of scope), Gartner Peer Insights (not ranked).
    assert counts == {2025: 3}


def test_repeated_claims_are_deduped_to_one_category():
    text = (
        "Acme Named a Leader in the 2025 Gartner Magic Quadrant for Observability Platforms "
        "Acme was named a Leader in the 2025 Gartner Magic Quadrant for Observability Platforms"
    )
    ps = extract_placements(text, ("Acme",))
    obs = [p for p in ps if p.category == "Observability Platforms"]
    assert len(obs) == 1, "a hub repeats each claim in a heading and again in body copy"


def test_segments_without_a_firm_or_year_are_skipped():
    # No invented rows: a claim missing the firm or the year is not a placement.
    assert extract_placements("Acme Named a Leader in the Magic Quadrant for Widgets") == []
    assert extract_placements("Acme Named a Leader in 2025") == []
