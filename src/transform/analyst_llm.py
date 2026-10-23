"""Analyst placements — LLM pass over what the deterministic extractor missed.

The regex pass in `analyst_extract` is high-precision but reads roughly two
thirds of a vendor hub page, and nothing at all on pages whose wording it does
not model. This module fills that gap WITHOUT taking on the failure mode that
makes LLMs unsafe for a counting dataset:

  * The model is only ever shown text taken from the fetched document, and asked
    to read it — never asked what a company was awarded. Recall from training
    data is exactly how fabricated placements would get in.
  * Every returned row is then checked back against the document
    (`validate_grounded`). A row whose category or year does not literally
    appear in the source is dropped, however confident the model sounded.

The completion function is injected, so the logic is testable without a network
call and the pipeline still runs (returning no extra rows) when no key is set.
"""
from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Callable
from dataclasses import replace

from src.transform.analyst_extract import (
    Placement,
    _CLAIM_RE,
    _FIRM_PATTERNS,
    _TIER_PATTERNS,
    IN_SCOPE_FIRMS,
    _first,
    is_leader_placement,
    normalize_category,
)

_log = logging.getLogger(__name__)

#: A function taking a prompt and returning the model's raw text response.
Completion = Callable[[str], str]

_MAX_SEGMENTS = 40
_MAX_SEGMENT_CHARS = 300

PROMPT_HEADER = """You are reading excerpts from a page a technology vendor published about itself.

Extract ONLY analyst-firm evaluations that are STATED IN THE TEXT BELOW.
Do not use anything you know about the company. If the text does not state a
placement, return nothing for it. Never guess a year or a category.

Return a JSON array; each element must be:
  {"firm": ..., "report_type": ..., "category": ..., "year": ..., "tier": ...}

firm        one of: Gartner, Forrester, IDC, Omdia, ISG, KuppingerCole
            (skip any other firm entirely)
report_type one of: Magic Quadrant, Wave, MarketScape, Leadership Compass,
            Provider Lens, Peer Insights
category    the market evaluated, copied from the text (e.g. "Endpoint
            Protection Platforms"). Do not invent or reword it.
year        the four-digit year stated for that report
tier        the placement exactly as stated: Leader, Overall Leader, Visionary,
            Challenger, Niche Player, Strong Performer, Contender, Major
            Player, Customers' Choice

Return [] if the text states no qualifying evaluation. Output JSON only.

TEXT:
"""


def unmatched_segments(text: str, placements: list[Placement],
                       max_segments: int = _MAX_SEGMENTS) -> list[str]:
    """Claim-like passages the deterministic pass produced no row for.

    Sending only these keeps the prompt small and stops the model re-deriving
    (or contradicting) rows already read deterministically.
    """
    seen = {p.evidence[:60] for p in placements}
    out: list[str] = []
    matches = list(_CLAIM_RE.finditer(text))
    for i, m in enumerate(matches):
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        seg = text[start:min(end, start + _MAX_SEGMENT_CHARS)].strip()
        if not seg or seg[:60] in seen:
            continue
        # Only worth a token spend if it names a firm and a placement tier.
        if not _first(list(_FIRM_PATTERNS.items()), seg):
            continue
        if not _first(_TIER_PATTERNS, seg[:60]):
            continue
        out.append(seg)
        if len(out) >= max_segments:
            break
    return out


def build_prompt(segments: list[str]) -> str:
    return PROMPT_HEADER + "\n".join(f"- {s}" for s in segments)


def parse_llm_rows(raw: str) -> list[dict]:
    """Rows from a model response, tolerating code fences and prose around it."""
    if not raw:
        return []
    m = re.search(r"\[.*\]", raw, re.S)
    if not m:
        return []
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return []
    return [d for d in data if isinstance(d, dict)]


def _appears_in(text: str, value: str) -> bool:
    """Whether `value` is present in the document, ignoring case and spacing."""
    norm = lambda s: re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()
    return bool(norm(value)) and norm(value) in norm(text)


def validate_grounded(rows: list[dict], text: str) -> list[Placement]:
    """Keep only rows the document actually supports.

    This is the safety boundary: a category or year the model produced but the
    page never mentions is a fabrication, and is dropped rather than stored.
    """
    out: list[Placement] = []
    for r in rows:
        firm = str(r.get("firm", "")).strip()
        report_type = str(r.get("report_type", "")).strip()
        raw_cat = str(r.get("category", "")).strip()
        tier = str(r.get("tier", "")).strip()
        try:
            year = int(str(r.get("year", "")).strip()[:4])
        except (TypeError, ValueError):
            continue
        if firm not in IN_SCOPE_FIRMS or not raw_cat or not tier:
            continue
        # Grounding: the category and the year must be in the source document.
        if not _appears_in(text, raw_cat) or str(year) not in text:
            continue
        category, region = normalize_category(raw_cat)
        if not category:
            continue
        out.append(Placement(
            firm=firm, report_type=report_type, category=category, category_raw=raw_cat,
            year=year, tier=tier, region=region,
            is_leader=is_leader_placement(tier, report_type),
            in_scope=True,
            confidence=0.6,  # read by a model, then grounded — below a regex read
            evidence=raw_cat[:180],
        ))
    return out


def gemini_completion(model: str = "gemini-2.0-flash") -> Completion | None:
    """Gemini-backed completion, or None when no key is configured."""
    key = os.environ.get("GEMINI_API_KEY", "")
    if not key:
        return None

    def _complete(prompt: str) -> str:
        import httpx

        # The key goes in a header: httpx logs every request URL at INFO.
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}"
            ":generateContent"
        )
        r = httpx.post(
            url,
            json={"contents": [{"parts": [{"text": prompt}]}]},
            timeout=60,
            headers={"content-type": "application/json", "x-goog-api-key": key},
        )
        r.raise_for_status()
        data = r.json()
        return (
            data.get("candidates", [{}])[0]
            .get("content", {})
            .get("parts", [{}])[0]
            .get("text", "")
        )

    return _complete


def extract_missing(text: str, placements: list[Placement],
                    complete: Completion | None = None) -> list[Placement]:
    """Extra placements for segments the deterministic pass could not read.

    Returns [] when no completion is configured, so the pipeline degrades to the
    deterministic result rather than failing.
    """
    if complete is None:
        complete = gemini_completion()
    if complete is None:
        return []
    segments = unmatched_segments(text, placements)
    if not segments:
        return []
    try:
        raw = complete(build_prompt(segments))
    except Exception as exc:
        # A provider outage must not fail the pipeline, but it must not look
        # like "the page had nothing" either — a swallowed 429 is
        # indistinguishable from clean extraction in the output.
        _log.warning(
            "LLM pass unavailable (%s: %s); %d unread segment(s) left unextracted",
            type(exc).__name__, str(exc)[:200], len(segments),
        )
        return []
    return validate_grounded(parse_llm_rows(raw), text)


def merge_placements(deterministic: list[Placement], llm: list[Placement]) -> list[Placement]:
    """Combine both passes, keyed like the deterministic pass.

    The regex read wins on conflict: it copied the category out of the page,
    where the model may have paraphrased it.
    """
    merged: dict[tuple, Placement] = {
        (p.firm, p.category.lower(), p.year, p.region): p for p in deterministic
    }
    for p in llm:
        key = (p.firm, p.category.lower(), p.year, p.region)
        if key not in merged:
            merged[key] = replace(p, confidence=min(p.confidence, 0.6))
    return sorted(merged.values(), key=lambda p: (-p.year, p.firm, p.category))
