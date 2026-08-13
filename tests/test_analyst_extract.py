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


def test_a_claim_cannot_borrow_the_next_cards_category():
    """Verbatim from fortinet.com/solutions/analyst-reports.

    The Leader claim names SOAR and carries no "for <category>", so extraction
    ran forward past the card boundary and took the NEXT card's title — turning
    a market Fortinet was named a *Challenger* in into a Leader row. A hub page
    puts several reports between two "named a …" markers, so the claim has to
    end at its own card.
    """
    text = (
        "Fortinet was named a #1 Innovator and a Leader in SOAR again in 2024. "
        "Published: 10/8/2024 Download Report "
        "Gartner Magic Quadrant for CPS Protection Platforms Position: A Challenger Fortinet"
    )
    cats = [p.category for p in extract_placements(text, ("Fortinet",)) if p.is_leader]
    assert not any("CPS Protection Platforms" in c for c in cats), \
        "a Challenger market must never surface as a Leader row"


def test_headline_form_without_a_claim_verb_is_read():
    """Verbatim from zscaler.com/company/analyst-reports — the hub states
    placements as headlines, with no "named"/"recognized" anywhere."""
    text = "Zscaler: A Leader in the 2025 Gartner Magic Quadrant for Security Service Edge"
    ps = extract_placements(text, ("Zscaler",))
    assert [p.category for p in ps] == ["Security Service Edge"]


def test_marketing_prose_is_still_not_a_placement():
    """The headline form must not open the door to "the leader in X" copy —
    a row still needs a firm, a ranked report and a year."""
    text = ("Zscaler is universally recognized as the leader in zero trust. "
            "Leveraging the largest security cloud on the planet")
    assert extract_placements(text, ("Zscaler",)) == []


def test_a_joint_claim_becomes_one_row_per_market():
    # Counting distinct categories means "SASE and SSE" left joined undercounts.
    text = "Zscaler: A Leader in the 2026 Gartner Magic Quadrant Reports for SASE and SSE"
    cats = sorted(p.category for p in extract_placements(text, ("Zscaler",)))
    assert cats == ["Secure Access Service Edge", "Security Service Edge"]


def test_markets_whose_own_name_contains_and_are_never_split():
    """The split only fires when both halves are themselves known markets, so a
    single market keeps its name."""
    for market in ("Security Information and Event Management",
                   "Cloud and Application Runtime Security"):
        text = f"Acme Named a Leader in the 2025 Gartner Magic Quadrant for {market}"
        assert [p.category for p in extract_placements(text, ("Acme",))] == [market]


def test_a_claim_that_names_no_report_takes_no_category():
    """Verbatim from pega.com/analyst-reports.

    The claim sentence is just "…named a Leader." — it never says which market.
    Reading past the period takes the next card's headline, inventing a category
    the claim never made. Pega really is a Leader there, so this costs a true
    row; an invented category would corrupt the count itself.
    """
    text = ("Pegasystems was named a Leader. Featured Gartner Magic Quadrant for "
            "BOAT Platforms 2025 Pegasystems has been")
    assert extract_placements(text, ("Pega", "Pegasystems")) == []


def test_card_boundary_keeps_the_real_claim_intact():
    # The cut must not swallow a category that legitimately precedes the CTA.
    text = ("Acme Named a Leader in the 2025 Gartner Magic Quadrant for Observability "
            "Platforms Download Report Acme Named a Leader in the 2024 Forrester Wave "
            "for Cloud Security")
    cats = {p.category for p in extract_placements(text, ("Acme",)) if p.is_leader}
    assert "Observability Platforms" in cats
    assert "Cloud Security" in cats


def test_press_release_furniture_is_not_part_of_the_market_name():
    """Verbatim shapes from the market-wide EDGAR run. Each of these became its
    own "market" in the review queue, which is how a count gets inflated."""
    cases = {
        "DevOps platforms2": "DevOps Platforms",                       # footnote marker
        "Digital Commerce 1": "Digital Commerce",
        "Application Performance Monitoring NEW YORK": "Application Performance Monitoring",
        "Content Services Platforms Waterloo, ON, November": "Content Services Platforms",
        "s for Primary Storage Platforms, marking its": "Primary Storage",
        "Unified Communications as a Service,": "Unified Communications as a Service",
    }
    for raw, expected in cases.items():
        assert normalize_category(raw)[0] == expected, raw


def test_a_lone_all_caps_token_is_an_acronym_not_a_dateline():
    """The dateline cut is case-sensitive and needs two shouted words. One is an
    acronym — eating it deleted "EPP" outright and halved "SASE and SSE"."""
    assert normalize_category("EPP")[0] == "Endpoint Protection Platforms"
    assert normalize_category("SSE")[0] == "Security Service Edge"
    # And ordinary title-case words are never mistaken for shouting.
    assert normalize_category("Endpoint Protection Platforms")[0] == "Endpoint Protection Platforms"
