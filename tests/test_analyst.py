"""Analyst placements Phase 1: source registry, block detection, bronze fetch."""
from __future__ import annotations

import json

import pytest

from src.ingest.analyst import (
    AnalystSourceScraper,
    FetchOutcome,
    SourceCandidate,
    bronze_filename,
    build_silver,
    is_blocked,
    load_aliases,
    load_registry,
    looks_like_document,
    select_best,
)

# A challenge page returns 200 with a body that is not the document.
CLOUDFLARE_CHALLENGE = (
    "<html><head><title>Just a moment...</title></head><body>"
    "<div id='cf-browser-verification'>Checking your browser before accessing…</div>"
    "</body></html>"
)
REAL_PAGE = ("<html><body>"
             + ("CrowdStrike named a Leader in the 2025 Gartner MQ. " * 40)
             + "</body></html>")


def test_status_based_blocks():
    # servicenow.com's observed behaviour: 403 to identified clients.
    assert is_blocked(403, "")
    assert is_blocked(429, "")
    assert is_blocked(503, "")
    assert not is_blocked(200, REAL_PAGE)


def test_challenge_page_with_200_is_still_blocked():
    # The important case: status says OK, body is a bot wall.
    assert is_blocked(200, CLOUDFLARE_CHALLENGE)
    assert is_blocked(200, "<html><body>Pardon Our Interruption</body></html>")
    assert is_blocked(200, "<html>ACCESS DENIED</html>"), "matching is case-insensitive"


def test_short_bodies_are_not_documents():
    assert looks_like_document(REAL_PAGE)
    assert not looks_like_document("<html></html>")
    assert not looks_like_document("")


def test_bronze_filename_is_deterministic_and_url_scoped():
    a = bronze_filename("CRWD", "https://example.com/a")
    b = bronze_filename("CRWD", "https://example.com/b")
    assert a == bronze_filename("crwd", "https://example.com/a"), "stable across runs/case"
    assert a != b, "different sources must not collide in bronze"
    assert a.startswith("CRWD__") and a.endswith(".html")


def _outcome(kind: str, ok: bool, url: str = "u") -> FetchOutcome:
    return FetchOutcome(url=url, kind=kind, status=200 if ok else 403, ok=ok, blocked=not ok)


def test_select_best_prefers_the_aggregating_hub():
    # A hub carries many placements across years; a release carries one.
    outcomes = [_outcome("syndicated", True, "s"), _outcome("vendor_hub", True, "h")]
    assert select_best(outcomes).url == "h"


def test_select_best_falls_back_when_the_hub_is_blocked():
    # The ServiceNow shape: hub refuses, syndicated copy carries the same facts.
    outcomes = [_outcome("vendor_hub", False, "hub"), _outcome("syndicated", True, "synd")]
    assert select_best(outcomes).url == "synd"
    assert select_best([_outcome("vendor_hub", False)]) is None


def test_registry_loads_and_rejects_unknown_kinds(tmp_path):
    p = tmp_path / "sources.yaml"
    p.write_text(
        "symbols:\n"
        "  crwd:\n"
        "    - url: https://example.com/hub\n"
        "      kind: vendor_hub\n"
    )
    reg = load_registry(p)
    assert reg["CRWD"][0].url == "https://example.com/hub"
    assert reg["CRWD"][0].host == "example.com"

    bad = tmp_path / "bad.yaml"
    bad.write_text("symbols:\n  x:\n    - url: https://e.com\n      kind: nonsense\n")
    with pytest.raises(ValueError, match="unknown source kind"):
        load_registry(bad)


def test_fetch_writes_bronze_and_records_every_outcome(tmp_path, monkeypatch):
    """One reachable hub, one blocked hub: bronze holds only the real document,
    the manifest records both so a newly-blocked source is visible."""
    cands = [
        SourceCandidate(url="https://blocked.example/hub", kind="vendor_hub"),
        SourceCandidate(url="https://good.example/news", kind="syndicated"),
    ]
    scraper = AnalystSourceScraper("CRWD", cands, data_dir=tmp_path)

    def fake_get(self, url: str):
        return (403, "denied") if "blocked" in url else (200, REAL_PAGE)

    monkeypatch.setattr(AnalystSourceScraper, "_get", fake_get)

    bdir = scraper.fetch("2026-08-05")
    manifest = json.loads((bdir / "CRWD__manifest.json").read_text())

    assert manifest["candidates_tried"] == 2
    assert manifest["succeeded"] == 1
    assert manifest["blocked"] == 1
    assert manifest["best"]["url"] == "https://good.example/news"

    written = sorted(p.name for p in bdir.glob("*.html"))
    assert written == [bronze_filename("CRWD", "https://good.example/news")]
    assert (bdir / written[0]).read_text() == REAL_PAGE, "bronze is byte-for-byte as received"


def test_fetch_survives_network_errors(tmp_path, monkeypatch):
    cands = [SourceCandidate(url="https://dead.example/hub", kind="vendor_hub")]
    scraper = AnalystSourceScraper("ZS", cands, data_dir=tmp_path)

    def boom(self, url: str):
        raise TimeoutError("connect timed out")

    monkeypatch.setattr(AnalystSourceScraper, "_get", boom)

    bdir = scraper.fetch("2026-08-05")
    manifest = json.loads((bdir / "ZS__manifest.json").read_text())
    assert manifest["succeeded"] == 0
    assert manifest["best"] is None
    assert "TimeoutError" in manifest["outcomes"][0]["error"]
    assert not list(bdir.glob("*.html")), "no bronze written for a failed fetch"


def test_rerun_overwrites_the_same_bronze_path(tmp_path, monkeypatch):
    cands = [SourceCandidate(url="https://good.example/hub", kind="vendor_hub")]
    scraper = AnalystSourceScraper("CRWD", cands, data_dir=tmp_path)
    monkeypatch.setattr(AnalystSourceScraper, "_get", lambda self, url: (200, REAL_PAGE))

    b1 = scraper.fetch("2026-08-05")
    b2 = scraper.fetch("2026-08-05")
    assert b1 == b2
    assert len(list(b1.glob("*.html"))) == 1, "idempotent: no duplicate bronze files"


def test_shipped_registry_is_valid():
    reg = load_registry()
    assert "CRWD" in reg and "NOW" in reg
    for symbol, cands in reg.items():
        assert cands, f"{symbol} has no candidate sources"
        for c in cands:
            assert c.url.startswith("https://"), f"{symbol}: {c.url} must be https"


def test_every_registered_symbol_has_aliases():
    """Extraction needs aliases to find where a category name ends. A symbol
    registered without them parses into run-on categories that all fail review,
    which looks like "no placements found" rather than a registry mistake."""
    reg, aliases = load_registry(), load_aliases()
    for symbol in reg:
        assert aliases.get(symbol), f"{symbol} has sources but no aliases"


def test_aliases_default_from_the_registry():
    # Callers must not have to know the alias list to parse correctly.
    assert "CrowdStrike" in AnalystSourceScraper("CRWD", []).company_aliases
    assert AnalystSourceScraper("ZZZZ", []).company_aliases == ()


def test_build_silver_combines_symbols_and_skips_missing_bronze(tmp_path, monkeypatch):
    for sym, alias in (("CRWD", "CrowdStrike"), ("PANW", "Palo Alto Networks")):
        s = AnalystSourceScraper(sym, [SourceCandidate(url=f"https://{sym}.example/hub",
                                                       kind="vendor_hub")], data_dir=tmp_path)
        page = (f"{alias} Named a Leader in the 2025 Gartner Magic Quadrant for "
                f"Endpoint Protection Platforms Download report" + " " * 600)
        monkeypatch.setattr(AnalystSourceScraper, "_get", lambda self, url, p=page: (200, p))
        s.fetch("2026-08-05")

    # NOW and CRM are in the registry but were never fetched here.
    out = build_silver(as_of="2026-08-05", data_dir=tmp_path)
    assert out["symbols"]["NOW"]["note"] == "no bronze", "a blocked source is not a failure"
    assert out["rows"] >= 2, "both fetched symbols land in one partition"

    import polars as pl
    df = pl.read_parquet(out["path"])
    assert set(df["symbol"].to_list()) == {"CRWD", "PANW"}


def test_build_silver_writes_held_rows_to_a_separate_dataset(tmp_path, monkeypatch):
    """Held rows must be inspectable without being served."""
    s = AnalystSourceScraper("CRWD", [SourceCandidate(url="https://c.example/hub",
                                                      kind="vendor_hub")], data_dir=tmp_path)
    page = ("CrowdStrike Named a Leader in the 2025 Gartner Magic Quadrant for "
            "Some Unreviewed Market Download report" + " " * 600)
    monkeypatch.setattr(AnalystSourceScraper, "_get", lambda self, url: (200, page))
    s.fetch("2026-08-05")

    out = build_silver(symbols=["CRWD"], as_of="2026-08-05", data_dir=tmp_path)
    assert out["rows"] == 0, "an unreviewed category is not served"
    assert out["held"] >= 1 and out["review_path"], "but it is recorded for review"

    import polars as pl
    review = pl.read_parquet(out["review_path"])
    assert "Some Unreviewed Market" in review["category"].to_list()
