"""Model writer for the news feed.

Every model-written sentence passes through ``validate``: it must cite supplied
fact ids, its numbers must match those facts, it may not assert causes for
earnings context, coverage-only claims must be hedged, and it may not copy
source text.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field

from src.news import items
from src.transform import analyst_llm
from src.transform.analyst_llm import Completion

_log = logging.getLogger(__name__)

NEWS_MODEL = "gemini-3.5-flash"

#: Sentinel: resolve ``complete`` to the Gemini completion for NEWS_MODEL.
DEFAULT = object()

CAUSAL = ("because", "due to", "driven by", "as a result", "after", "following",
          "on news", "sent", "pushed")
HEDGES = ("reports said", "according to reports", "was reported", "reportedly")

_NUM_RE = re.compile(r"-?\d[\d,]*\.?\d*%?")
_TOLERANCE = 0.05
_COPY_RUN = 6


@dataclass(frozen=True)
class Fact:
    id: str
    text: str
    figures: dict[str, float] = field(default_factory=dict)
    kind: str = ""


@dataclass(frozen=True)
class Sentence:
    text: str
    cites: list[str]


def _numbers(text: str) -> list[float]:
    out = []
    for tok in _NUM_RE.findall(text):
        tok = tok.replace("%", "").replace(",", "").rstrip(".")
        try:
            out.append(abs(float(tok)))
        except ValueError:
            continue
    return out


def _has_word(text: str, words: tuple[str, ...]) -> bool:
    low = text.lower()
    return any(re.search(r"\b" + re.escape(w) + r"\b", low) for w in words)


def _words(text: str) -> list[str]:
    return re.sub(r"[^\w\s]", " ", text.lower()).split()


def _runs(words: list[str], n: int) -> set[tuple[str, ...]]:
    return {tuple(words[i:i + n]) for i in range(len(words) - n + 1)}


def validate(sentences: list[Sentence], facts: list[Fact], *,
             max_sentences: int, max_chars: int) -> list[str]:
    """Reasons the sentences are unacceptable; empty means valid."""
    reasons: list[str] = []
    by_id = {f.id: f for f in facts}

    if not 1 <= len(sentences) <= max_sentences:
        reasons.append(f"shape: {len(sentences)} sentences, need 1..{max_sentences}")
    for s in sentences:
        if len(s.text) > max_chars:
            reasons.append(f"shape: sentence of {len(s.text)} chars exceeds {max_chars}: {s.text[:40]!r}")

    for s in sentences:
        if not s.cites:
            reasons.append(f"cites: no citation: {s.text[:40]!r}")
        for c in s.cites:
            if c not in by_id:
                reasons.append(f"cites: unknown fact id {c!r}")

    for s in sentences:
        cited = [by_id[c] for c in s.cites if c in by_id]
        allowed: list[float] = []
        for f in cited:
            allowed += _numbers(f.text)
            allowed += [abs(v) for v in f.figures.values()]
        for n in _numbers(s.text):
            if not any(abs(n - a) <= _TOLERANCE for a in allowed):
                reasons.append(f"numbers: {n:g} not supported by cited facts: {s.text[:40]!r}")

        if any(f.kind == "earnings_context" for f in cited) and _has_word(s.text, CAUSAL):
            reasons.append(f"no_cause_earnings: causal wording on earnings context: {s.text[:40]!r}")

        if cited and all(f.kind == "coverage" for f in cited):
            if _has_word(s.text, CAUSAL):
                reasons.append(f"hedge_coverage: causal wording on coverage-only claim: {s.text[:40]!r}")
            if not any(h in s.text.lower() for h in HEDGES):
                reasons.append(f"hedge_coverage: coverage-only claim is not hedged: {s.text[:40]!r}")

    source_runs: set[tuple[str, ...]] = set()
    for f in facts:
        if f.kind == "source_text":
            source_runs |= _runs(_words(f.text), _COPY_RUN)
    for s in sentences:
        if _runs(_words(s.text), _COPY_RUN) & source_runs:
            reasons.append(f"no_copy: copies {_COPY_RUN}+ words of source text: {s.text[:40]!r}")

    return reasons


def _prompt(instructions: str, facts: list[Fact]) -> str:
    lines = [json.dumps({"id": f.id, "kind": f.kind, "text": f.text, "figures": f.figures})
             for f in facts]
    return (instructions + "\n\n" + "\n".join(lines) + "\n\n"
            "Use only these facts. Return JSON {\"sentences\":[{\"text\":...,\"cites\":[ids]}]}. "
            "Return {\"sentences\":[]} if the facts do not support the task.")


def _parse(raw: str) -> list[Sentence] | None:
    """Sentences from a model response (code fences tolerated); None if unparseable."""
    m = re.search(r"\{.*\}", raw or "", re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
        rows = data["sentences"]
        if not isinstance(rows, list):
            return None
        out = []
        for r in rows:
            cites = r.get("cites", [])
            if not isinstance(r["text"], str) or not isinstance(cites, list):
                return None
            out.append(Sentence(r["text"].strip(), [str(c) for c in cites]))
        return out
    except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
        return None


def write(task: str, subject: str, instructions: str, facts: list[Fact], *,
          max_sentences: int, max_chars: int, complete=DEFAULT, ch=None) -> list[Sentence] | None:
    """Validated sentences; [] when unsupported; None on no model, parse failure or rejection."""
    if complete is DEFAULT:
        complete = analyst_llm.gemini_completion(NEWS_MODEL)
    if complete is None:
        return None
    raw = ""
    try:
        raw = complete(_prompt(instructions, facts))
    except Exception:
        _log.exception("news writer model call failed (%s/%s)", task, subject)
        return None

    sentences = _parse(raw)
    if sentences is None:
        if ch is not None:
            items.log_rejection(ch, task, subject, ["parse: unreadable model response"], raw)
        return None
    if not sentences:
        return []
    reasons = validate(sentences, facts, max_sentences=max_sentences, max_chars=max_chars)
    if reasons:
        if ch is not None:
            items.log_rejection(ch, task, subject, reasons, raw)
        return None
    return sentences
