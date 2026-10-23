"""LLM pass: grounding is the safety boundary — a model row the document does
not support must never reach the dataset."""
from __future__ import annotations

import json

from src.transform.analyst_extract import extract_placements, is_leader_placement
from src.transform.analyst_llm import (
    build_prompt,
    extract_missing,
    merge_placements,
    parse_llm_rows,
    unmatched_segments,
    validate_grounded,
)

DOC = (
    "Acme Named a Leader in the 2025 Gartner Magic Quadrant for Observability Platforms "
    "Download report "
    "Acme was recognized as a Leader in the 2024 IDC MarketScape: Worldwide Data Catalogs "
    "Vendor Assessment Learn more"
)


def test_parse_llm_rows_tolerates_fences_and_prose():
    assert parse_llm_rows('```json\n[{"firm":"Gartner"}]\n```') == [{"firm": "Gartner"}]
    assert parse_llm_rows('Here you go: [{"firm":"IDC"}] hope that helps') == [{"firm": "IDC"}]
    assert parse_llm_rows("no json here") == []
    assert parse_llm_rows("[not valid json") == []
    assert parse_llm_rows("") == []


def test_ungrounded_rows_are_dropped():
    """The fabrication guard: a plausible row the page never mentions."""
    rows = [
        # Real — stated in DOC.
        {"firm": "Gartner", "report_type": "Magic Quadrant",
         "category": "Observability Platforms", "year": 2025, "tier": "Leader"},
        # Invented category — the page says nothing about API management.
        {"firm": "Gartner", "report_type": "Magic Quadrant",
         "category": "API Management", "year": 2025, "tier": "Leader"},
        # Real category, but a year the page never states.
        {"firm": "Gartner", "report_type": "Magic Quadrant",
         "category": "Observability Platforms", "year": 2019, "tier": "Leader"},
    ]
    kept = validate_grounded(rows, DOC)
    assert [(p.category, p.year) for p in kept] == [("Observability Platforms", 2025)]


def test_out_of_scope_firms_and_malformed_rows_are_dropped():
    rows = [
        {"firm": "Frost & Sullivan", "report_type": "Radar",
         "category": "Observability Platforms", "year": 2025, "tier": "Leader"},
        {"firm": "Gartner", "report_type": "Magic Quadrant",
         "category": "Observability Platforms", "year": "n/a", "tier": "Leader"},
        {"firm": "Gartner", "report_type": "Magic Quadrant", "category": "", "year": 2025,
         "tier": "Leader"},
    ]
    assert validate_grounded(rows, DOC) == []


def test_grounded_rows_still_obey_the_peer_insights_rule():
    rows = [{"firm": "Gartner", "report_type": "Peer Insights",
             "category": "Observability Platforms", "year": 2025, "tier": "Customers' Choice"}]
    kept = validate_grounded(rows, DOC)
    assert kept and kept[0].is_leader is False
    assert not is_leader_placement("Customers' Choice", "Peer Insights")


def test_only_unread_segments_are_sent_to_the_model():
    det = extract_placements(DOC, ("Acme",))
    assert det, "deterministic pass should read at least one placement"
    segs = unmatched_segments(DOC, det)
    # Everything in DOC is already read deterministically -> nothing to spend on.
    assert segs == []


def test_unmatched_segments_finds_what_the_regex_missed():
    # Phrasing the deterministic pass does not model (no explicit year adjacency).
    doc = DOC + " Acme was named a Leader by Omdia in the Universe for Data Fabric 2026"
    det = extract_placements(doc, ("Acme",))
    segs = unmatched_segments(doc, det)
    assert any("Omdia" in s for s in segs), "unread claim should be offered to the model"


def test_prompt_forbids_recall_and_carries_only_page_text():
    prompt = build_prompt(["Acme Named a Leader in the 2025 Gartner Magic Quadrant for X"])
    assert "Do not use anything you know about the company" in prompt
    assert "Never guess a year or a category" in prompt
    assert "Acme Named a Leader" in prompt


def test_extract_missing_uses_injected_completion_and_grounds_it():
    doc = DOC + " Acme was named a Leader by Omdia in the Universe for Data Fabric 2026"
    det = extract_placements(doc, ("Acme",))

    def fake_complete(prompt: str) -> str:
        return json.dumps([
            {"firm": "Omdia", "report_type": "Provider Lens",
             "category": "Data Fabric", "year": 2026, "tier": "Leader"},
            # Fabricated — must not survive grounding.
            {"firm": "Gartner", "report_type": "Magic Quadrant",
             "category": "Robotic Process Automation", "year": 2026, "tier": "Leader"},
        ])

    extra = extract_missing(doc, det, complete=fake_complete)
    assert [p.category for p in extra] == ["Data Fabric"]


def test_extract_missing_is_a_no_op_without_a_provider():
    det = extract_placements(DOC, ("Acme",))
    assert extract_missing(DOC, det, complete=lambda _: (_ for _ in ()).throw(RuntimeError("down"))) == []


def test_merge_prefers_the_deterministic_read():
    doc = DOC
    det = extract_placements(doc, ("Acme",))
    llm = validate_grounded(
        [{"firm": "Gartner", "report_type": "Magic Quadrant",
          "category": "Observability Platforms", "year": 2025, "tier": "Leader"}],
        doc,
    )
    merged = merge_placements(det, llm)
    same = [p for p in merged if p.category == "Observability Platforms" and p.year == 2025]
    assert len(same) == 1, "the same placement from both passes must not double-count"
    assert same[0].confidence > 0.6, "kept the regex read, which copied the page verbatim"


def test_gemini_key_travels_in_a_header_not_the_url(monkeypatch):
    import httpx

    from src.transform import analyst_llm as al
    seen = {}

    class _R:
        def raise_for_status(self):
            pass

        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": "ok"}]}}]}

    def post(url, json=None, timeout=None, headers=None):
        seen.update(url=url, headers=headers or {})
        return _R()

    monkeypatch.setenv("GEMINI_API_KEY", "sekret-123")
    monkeypatch.setattr(httpx, "post", post)
    assert al.gemini_completion("m1")("hi") == "ok"
    assert "key=" not in seen["url"] and "sekret-123" not in seen["url"]
    assert seen["url"] == "https://generativelanguage.googleapis.com/v1beta/models/m1:generateContent"
    assert seen["headers"]["x-goog-api-key"] == "sekret-123"
