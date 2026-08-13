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


def load_aliases(path: str | os.PathLike[str] | None = None) -> dict[str, tuple[str, ...]]:
    """Symbol -> the names the company writes itself as, from the registry.

    Extraction uses these as boundaries between back-to-back claims on a hub
    page; a symbol with no aliases still parses, but its categories run together
    and are held by the review gate.
    """
    p = Path(path) if path else _REGISTRY_PATH
    raw = yaml.safe_load(p.read_text()) or {}
    return {
        str(sym).upper(): tuple(names or [])
        for sym, names in (raw.get("aliases") or {}).items()
    }


_UNIVERSE_PATH = Path(__file__).with_name("analyst_universe.yaml")


def load_universe(path: str | os.PathLike[str] | None = None) -> dict[str, dict]:
    """The seed universe: symbol -> {name, aliases, candidates}.

    Membership is a hypothesis that a company publishes its placements, not
    coverage — a symbol only earns a registry entry once a probe shows its page
    yields rows. Kept separate from the registry so the two cannot be confused.
    """
    p = Path(path) if path else _UNIVERSE_PATH
    raw = yaml.safe_load(p.read_text()) or {}
    out: dict[str, dict] = {}
    for symbol, meta in (raw.get("symbols") or {}).items():
        meta = meta or {}
        cands = []
        for c in (meta.get("candidates") or []):
            if not (c or {}).get("url"):
                continue
            kind = c.get("kind", "vendor_hub")
            if kind not in SOURCE_KINDS:
                raise ValueError(f"{symbol}: unknown source kind {kind!r}")
            cands.append({"url": c["url"], "kind": kind})
        out[str(symbol).upper()] = {
            "name": meta.get("name", ""),
            "aliases": tuple(meta.get("aliases") or ()),
            "candidates": cands,
        }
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
                 data_dir=None, company_aliases: tuple[str, ...] | None = None) -> None:
        super().__init__(data_dir)
        self.symbol = symbol.upper()
        #: Names the company is written as on its own pages, used to stop a
        #: category running into the next claim. Falls back to the registry so
        #: callers cannot silently parse a hub without them.
        if company_aliases is None:
            company_aliases = load_aliases().get(self.symbol, ())
        self.company_aliases: tuple[str, ...] = tuple(company_aliases)
        #: Rows held by the review gate after the last parse().
        self.pending_review: list = []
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

    def parse(self, bronze_dir: Path) -> "pl.DataFrame":
        """Bronze documents for this symbol -> reviewed silver rows.

        Every fetched document is extracted, the results are merged across
        sources, and only rows that clear the review gate are returned. Held
        rows are available via `pending_review` for the review partition.
        """
        from src.transform.analyst_extract import extract_placements, html_to_text
        from src.transform.analyst_normalize import merge_documents, partition_for_review
        from src.transform.analyst_silver import placement_rows, to_frame

        manifest_path = bronze_dir / f"{self.symbol}__manifest.json"
        manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
        per_doc: dict[str, list] = {}
        for path in sorted(bronze_dir.glob("*.html")):
            if not path.name.startswith(f"{self.symbol}__"):
                continue
            text = html_to_text(path.read_text(encoding="utf-8"))
            per_doc[path.name] = extract_placements(text, self.company_aliases)

        merged = merge_documents(per_doc)
        accepted, pending = partition_for_review(self.symbol, merged)
        self.pending_review = pending

        # Rows are attributed to the strongest source for the symbol; the full
        # per-candidate outcome list stays in the bronze manifest.
        best = (manifest.get("best") or {})
        rows = placement_rows(
            self.symbol, accepted,
            source_url=best.get("url", ""),
            source_kind=best.get("kind", "vendor_hub"),
        )
        return to_frame(rows)


def build_silver(symbols: list[str] | None = None, as_of: str | None = None,
                 data_dir=None) -> dict:
    """Parse already-fetched bronze for `symbols` into one silver partition.

    Separate from `fetch_sources` so silver can be rebuilt after an extraction
    or category-registry change without re-fetching (and re-loading) vendor
    sites. Symbols whose fetch produced no bronze are skipped, not failed —
    a blocked hub is an expected steady state, not an error.

    Rows held by the review gate are written to a parallel `_review` dataset so
    they are inspectable without being served.
    """
    import polars as pl

    from src.transform.analyst_silver import review_rows, to_frame

    registry = load_registry()
    targets = [s.upper() for s in (symbols or registry.keys())]
    as_of = as_of or datetime.now(UTC).strftime("%Y-%m-%d")

    frames: list[pl.DataFrame] = []
    review: list[dict] = []
    per_symbol: dict[str, dict] = {}
    scraper: AnalystSourceScraper | None = None

    for sym in targets:
        scraper = AnalystSourceScraper(sym, registry.get(sym, []), data_dir=data_dir)
        bdir = scraper.bronze_dir(as_of)
        if not bdir.exists() or not any(bdir.glob(f"{sym}__*.html")):
            per_symbol[sym] = {"served": 0, "held": 0, "note": "no bronze"}
            continue
        df = scraper.parse(bdir)
        frames.append(df)
        review.extend(review_rows(scraper.pending_review))
        per_symbol[sym] = {"served": df.height, "held": len(scraper.pending_review)}

    if scraper is None:
        return {"symbols": per_symbol, "rows": 0, "held": 0, "path": None}

    combined = pl.concat(frames) if frames else to_frame([])
    out = scraper.write_silver(combined, as_of)

    review_path = None
    if review:
        review_path = (Path(data_dir or os.environ.get("DATA_DIR", "./data"))
                       / "silver" / f"{AnalystSourceScraper.dataset}_review"
                       / f"dt={as_of}" / "data.parquet")
        review_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = review_path.with_suffix(".parquet.tmp")
        pl.DataFrame(review).write_parquet(tmp)
        os.replace(tmp, review_path)

    return {
        "symbols": per_symbol,
        "rows": combined.height,
        "held": len(review),
        "path": str(out),
        "review_path": str(review_path) if review_path else None,
    }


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
