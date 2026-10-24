"""Model writer for the news feed.

Every model-written sentence passes through ``validate``: it must cite supplied
fact ids, its numbers must match those facts, it may not assert causes for
earnings context, coverage-only claims must be hedged, and it may not copy
source text.
"""
from __future__ import annotations

import hashlib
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

# A number token: digits glued to letters ("H20", "Q3") belong to a word, not a number.
_NUM_RE = re.compile(r"(?<![A-Za-z\d.])-?\d[\d,]*\.?\d*%?(?![A-Za-z])")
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


_CAUSAL_EXTRA = (r"sends?", r"sending", r"pushe[sd]", r"push(?:ing)?", r"caus(?:e[sd]?|ing)",
                 r"drove", r"driven", r"drives", r"driving")
_CAUSAL_RE = re.compile(
    r"(?<![\w-])(?:" + "|".join([re.escape(w).replace(r"\ ", r"\s+") for w in CAUSAL]
                               + list(_CAUSAL_EXTRA)) + r")(?![\w-])")
_HARD_KINDS = ("filing", "earnings", "macro", "geo")
_SOFT_KINDS = ("coverage", "source_text")


def _squash(text: str) -> str:
    return " ".join(text.split())


def _tokens(text: str) -> set[tuple[float, bool]]:
    """(absolute value, has %) for each number token."""
    out = set()
    for tok in _NUM_RE.findall(text):
        pct = tok.endswith("%")
        tok = tok.replace("%", "").replace(",", "").rstrip(".")
        try:
            out.add((abs(float(tok)), pct))
        except ValueError:
            continue
    return out


def _causal(text: str) -> bool:
    return bool(_CAUSAL_RE.search(_squash(text).lower()))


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
        if not s.text.strip():
            reasons.append("shape: empty sentence")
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
        literal: set[tuple[float, bool]] = set()
        figs: list[float] = []
        for f in cited:
            literal |= _tokens(f.text)
            figs += [abs(v) for v in f.figures.values()]
        for val, pct in sorted(_tokens(s.text)):
            if (val, pct) in literal or any(abs(val - g) <= _TOLERANCE for g in figs):
                continue
            reasons.append(f"numbers: {val:g}{'%' if pct else ''} not supported by cited facts: {s.text[:40]!r}")

        causal = _causal(s.text)
        kinds = {f.kind for f in cited}
        if "earnings_context" in kinds and causal:
            reasons.append(f"no_cause_earnings: causal wording on earnings context: {s.text[:40]!r}")

        if causal and not kinds & set(_HARD_KINDS):
            reasons.append(f"causal_support: causal wording needs a filing/earnings/macro/geo fact: {s.text[:40]!r}")

        if kinds & set(_SOFT_KINDS) and not kinds & set(_HARD_KINDS):
            low = _squash(s.text).lower()
            if causal:
                reasons.append(f"hedge_coverage: causal wording on coverage claim: {s.text[:40]!r}")
            if not any(h in low for h in HEDGES):
                reasons.append(f"hedge_coverage: coverage claim is not hedged: {s.text[:40]!r}")

    source_runs: set[tuple[str, ...]] = set()
    for f in facts:
        if f.kind == "source_text":
            source_runs |= _runs(_words(f.text), _COPY_RUN)
    for s in sentences:
        if _runs(_words(s.text), _COPY_RUN) & source_runs:
            reasons.append(f"no_copy: copies {_COPY_RUN}+ words of source text: {s.text[:40]!r}")

    return reasons


def prompt(instructions: str, facts: list[Fact]) -> str:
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


def fingerprint(instructions: str, facts: list[Fact]) -> str:
    """sha256 hex of a canonical JSON of the instructions and each fact's id, kind, text and figures."""
    canon = {"instructions": instructions,
             "facts": [{"id": f.id, "kind": f.kind, "text": f.text,
                        "figures": sorted(f.figures.items())} for f in facts]}
    return hashlib.sha256(json.dumps(canon, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def check(raw: str, facts: list[Fact], *, max_sentences: int,
          max_chars: int) -> tuple[list[Sentence] | None, list[str]]:
    """Parse and validate a model reply: (sentences, []) when valid ([] = facts do not support),
    (None, reasons) when unreadable or rejected. Does not log; the caller does."""
    sentences = _parse(raw)
    if sentences is None:
        return None, ["parse: unreadable model response"]
    if not sentences:
        return [], []
    reasons = validate(sentences, facts, max_sentences=max_sentences, max_chars=max_chars)
    if reasons:
        return None, reasons
    return sentences, []


def write(task: str, subject: str, instructions: str, facts: list[Fact], *,
          max_sentences: int, max_chars: int, complete=DEFAULT, ch=None) -> list[Sentence] | None:
    """Validated sentences; [] when unsupported; None on no model, parse failure or rejection."""
    if complete is DEFAULT:
        complete = analyst_llm.gemini_completion(NEWS_MODEL)
    if complete is None:
        return None
    raw = ""
    try:
        raw = complete(prompt(instructions, facts))
    except Exception as exc:  # never log exc text: httpx messages carry the API key URL
        _log.warning("news writer: model call failed: %s", type(exc).__name__)
        return None

    sentences, reasons = check(raw, facts, max_sentences=max_sentences, max_chars=max_chars)
    if sentences is None and ch is not None:
        items.log_rejection(ch, task, subject, reasons, raw)
    return sentences
