"""Analyst "Leader" placements — Phase 1: source discovery + fetch to bronze.

No analyst firm (Gartner, Forrester, Omdia, IDC, ISG, KuppingerCole) exposes a
public API, so placements are extracted from documents vendors publish about
themselves. This module only *acquires* those documents: it fetches candidate
sources per symbol and writes each response to bronze exactly as received.
Extraction into silver rows is Phase 2 (see docs/analyst-placements.md).

Politeness: this identifies itself honestly via User-Agent, per the BaseScraper
rule. It deliberately does NOT impersonate a browser to evade bot protection —
when a site refuses an identified client (servicenow.com returns 403 site-wide)
we record the refusal and fall back to syndicated copies of the same
announcement instead of working around the block.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlparse

import yaml

from src.ingest.base import BaseScraper

if TYPE_CHECKING:  # keep polars out of the import path
    import polars as pl

UA = os.environ.get(
    "ANALYST_USER_AGENT",
    "findata/0.1 (+analyst-placements; contact: dev@example.com)",
)

_REGISTRY_PATH = Path(__file__).with_name("analyst_sources.yaml")

#: Seconds to wait between requests to the same host.
HOST_DELAY_SECONDS = 2.0

SOURCE_KINDS = ("vendor_hub", "press_release", "syndicated")

#: Body markers that mean "a bot wall answered", not "here is the page".
#: Matched case-insensitively against the first few KB of the response.
_BLOCK_MARKERS = (
    "just a moment...",
    "cf-browser-verification",
    "checking your browser before accessing",
    "attention required! | cloudflare",
    "request unsuccessful. incapsula incident id",
    "pardon our interruption",
    "access denied",
    "you have been blocked",
    "enable javascript and cookies to continue",
    "captcha",
)

#: Statuses that mean the fetch did not yield a usable document.
_BLOCK_STATUSES = frozenset({401, 403, 405, 406, 429, 451, 503})


@dataclass(frozen=True)
class SourceCandidate:
    url: str
    kind: str

    @property
    def host(self) -> str:
        return urlparse(self.url).netloc.lower()


@dataclass
class FetchOutcome:
    """What happened for one candidate — recorded whether or not it succeeded."""

    url: str
    kind: str
    status: int | None
    ok: bool
    blocked: bool
    bytes_written: int = 0
    path: str | None = None
    error: str | None = None
    fetched_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_dict(self) -> dict:
        return {
            "url": self.url,
            "kind": self.kind,
            "status": self.status,
            "ok": self.ok,
            "blocked": self.blocked,
            "bytes_written": self.bytes_written,
            "path": self.path,
            "error": self.error,
            "fetched_at": self.fetched_at,
        }


def load_registry(path: str | os.PathLike[str] | None = None) -> dict[str, list[SourceCandidate]]:
    """Symbol -> ordered candidate sources, from the checked-in YAML registry."""
    p = Path(path) if path else _REGISTRY_PATH
    raw = yaml.safe_load(p.read_text()) or {}
    out: dict[str, list[SourceCandidate]] = {}
    for symbol, entries in (raw.get("symbols") or {}).items():
        cands: list[SourceCandidate] = []
        for e in entries or []:
            url = (e or {}).get("url")
            kind = (e or {}).get("kind", "vendor_hub")
            if not url:
                continue
            if kind not in SOURCE_KINDS:
                raise ValueError(f"{symbol}: unknown source kind {kind!r}")
            cands.append(SourceCandidate(url=url, kind=kind))
        out[str(symbol).upper()] = cands
    return out


def is_blocked(status: int, body: str) -> bool:
    """Whether a response is a bot wall rather than the document we asked for.

    A 200 that returns a challenge page is still a block — status alone is not
    enough. Pure, so the heuristics stay testable as sites change.
    """
    if status in _BLOCK_STATUSES:
        return True
    head = (body or "")[:4096].lower()
    return any(m in head for m in _BLOCK_MARKERS)


def looks_like_document(body: str) -> bool:
    """Cheap sanity check that a 200 actually carried a readable page."""
    return len(body or "") >= 500


def bronze_filename(symbol: str, url: str) -> str:
    """Deterministic per-(symbol, url) name so re-runs overwrite in place."""
    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]
    return f"{symbol.upper()}__{digest}.html"


def select_best(outcomes: list[FetchOutcome]) -> FetchOutcome | None:
    """The outcome Phase 2 should parse: prefer a vendor hub, then any success.

    Hubs aggregate many placements across years; a press release carries one.
    """
    ok = [o for o in outcomes if o.ok]
    if not ok:
        return None
    for kind in SOURCE_KINDS:  # vendor_hub, press_release, syndicated
        for o in ok:
            if o.kind == kind:
                return o
    return ok[0]


class AnalystSourceScraper(BaseScraper):
    """Fetch every candidate source for one symbol into bronze.

    All candidates are attempted (not just until the first success) so the
    registry's health is observable: a hub that starts returning a challenge
    page shows up as `blocked` in the manifest rather than silently going stale.
    """

    source = "analyst"
    dataset = "analyst_placements"

    def __init__(self, symbol: str, candidates: list[SourceCandidate] | None = None,
                 data_dir=None) -> None:
        super().__init__(data_dir)
        self.symbol = symbol.upper()
        if candidates is None:
            candidates = load_registry().get(self.symbol, [])
        self.candidates = candidates

    def _get(self, url: str) -> tuple[int, str]:
        import httpx  # lazy, matching the other scrapers

        r = httpx.get(
            url,
            timeout=30,
            follow_redirects=True,
            headers={
                "User-Agent": UA,
                "Accept": "text/html,application/xhtml+xml",
                "Accept-Language": "en-US,en;q=0.9",
            },
        )
        return r.status_code, r.text

    def fetch(self, date: str) -> Path:
        bdir = self.bronze_dir(date)
        bdir.mkdir(parents=True, exist_ok=True)

        outcomes: list[FetchOutcome] = []
        last_host: str | None = None
        for cand in self.candidates:
            if last_host == cand.host:
                time.sleep(HOST_DELAY_SECONDS)
            last_host = cand.host

            try:
                status, body = self._get(cand.url)
            except Exception as exc:  # network/DNS/timeout — recorded, not fatal
                outcomes.append(FetchOutcome(
                    url=cand.url, kind=cand.kind, status=None,
                    ok=False, blocked=False, error=f"{type(exc).__name__}: {exc}",
                ))
                continue

            blocked = is_blocked(status, body)
            ok = (not blocked) and status == 200 and looks_like_document(body)
            outcome = FetchOutcome(
                url=cand.url, kind=cand.kind, status=status, ok=ok, blocked=blocked,
            )
            if ok:
                # Bronze is written EXACTLY as received and never mutated.
                path = bdir / bronze_filename(self.symbol, cand.url)
                path.write_text(body, encoding="utf-8")
                outcome.bytes_written = len(body.encode("utf-8"))
                outcome.path = path.name
            elif not blocked and status == 200:
                outcome.error = "response too short to be a document"
            outcomes.append(outcome)

        best = select_best(outcomes)
        manifest = {
            "symbol": self.symbol,
            "date": date,
            "user_agent": UA,
            "candidates_tried": len(self.candidates),
            "succeeded": sum(1 for o in outcomes if o.ok),
            "blocked": sum(1 for o in outcomes if o.blocked),
            "best": best.to_dict() if best else None,
            "outcomes": [o.to_dict() for o in outcomes],
        }
        (bdir / f"{self.symbol}__manifest.json").write_text(json.dumps(manifest, indent=2))
        return bdir

    def parse(self, bronze_dir: Path) -> "pl.DataFrame":  # pragma: no cover
        raise NotImplementedError(
            "Phase 2: LLM extraction of placements from bronze documents. "
            "See docs/analyst-placements.md."
        )


def fetch_sources(symbols: list[str] | None = None, as_of: str | None = None,
                  data_dir=None) -> dict[str, dict]:
    """Fetch candidate sources for `symbols` (default: whole registry) to bronze.

    Returns symbol -> manifest summary. Idempotent: re-running a date overwrites
    the same deterministic bronze paths.
    """
    registry = load_registry()
    targets = [s.upper() for s in (symbols or registry.keys())]
    as_of = as_of or datetime.now(UTC).strftime("%Y-%m-%d")

    summary: dict[str, dict] = {}
    for sym in targets:
        cands = registry.get(sym, [])
        if not cands:
            summary[sym] = {"error": "no sources registered"}
            continue
        scraper = AnalystSourceScraper(sym, cands, data_dir=data_dir)
        bdir = scraper.fetch(as_of)
        manifest = json.loads((bdir / f"{sym}__manifest.json").read_text())
        summary[sym] = {
            "succeeded": manifest["succeeded"],
            "blocked": manifest["blocked"],
            "candidates_tried": manifest["candidates_tried"],
            "best_url": (manifest["best"] or {}).get("url"),
        }
    return summary
