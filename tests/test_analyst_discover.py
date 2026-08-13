"""Phase 6: candidate probing — a URL earns its registry entry on yield."""
from __future__ import annotations

from src.ingest.analyst import load_registry, load_universe
from src.ingest.analyst_discover import (
    candidates_from_registry_gaps,
    probe,
    probe_all,
    registry_yaml,
    summarize,
)

HUB = (
    "<html><body>"
    "Acme Named a Leader in the 2025 Gartner Magic Quadrant for Endpoint Protection "
    "Platforms Download Report "
    "Acme Named a Leader in the 2024 Gartner Magic Quadrant for Endpoint Protection "
    "Platforms Download Report"
    "</body></html>" + " " * 600
)

# A real page that is simply not about analyst placements — the MSFT case.
WRONG_PAGE = "<html><body>" + ("Company news and announcements. " * 40) + "</body></html>"


def _fetcher(status: int, body: str):
    return lambda url: (status, body)


def test_a_200_is_not_enough_to_register():
    """news.microsoft.com/analyst-reports/ returned 200 and served a news index."""
    p = probe("MSFT", "https://news.example/analyst-reports", fetcher=_fetcher(200, WRONG_PAGE))
    assert p.status == 200 and p.fetched
    assert p.verdict == "no-placements"
    assert not p.worth_registering, "reachable is not the same as right"


def test_a_yielding_hub_is_registerable():
    p = probe("ACME", "https://acme.example/hub", aliases=("Acme",), fetcher=_fetcher(200, HUB))
    assert p.leader_rows >= 2
    assert sorted(set(p.years)) == [2024, 2025]
    assert p.verdict == "register" and p.worth_registering


def test_a_single_row_hub_is_thin_not_registerable():
    """One placement is a press release; the registry has a kind for that."""
    one = HUB.replace("Acme Named a Leader in the 2024", "Acme was mentioned in the 2024")
    p = probe("ACME", "https://acme.example/hub", aliases=("Acme",), fetcher=_fetcher(200, one))
    assert p.leader_rows == 1
    assert p.verdict == "thin" and not p.worth_registering
    # The same yield as a press release IS enough, because one is all it claims.
    q = probe("ACME", "https://acme.example/pr", "press_release", ("Acme",), _fetcher(200, one))
    assert q.worth_registering


def test_blocks_and_404s_are_distinguished():
    blocked = probe("NOW", "https://blocked.example", fetcher=_fetcher(403, ""))
    assert blocked.verdict == "blocked"
    missing = probe("ZS", "https://gone.example", fetcher=_fetcher(404, ""))
    assert missing.verdict == "no-document"

    def boom(url):
        raise TimeoutError("connect timed out")

    err = probe("X", "https://dead.example", fetcher=boom)
    assert err.verdict == "error" and "TimeoutError" in err.error


def test_probing_never_writes_bronze(tmp_path, monkeypatch):
    """Probing is exploration, not ingestion — only registered sources ingest."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    probe("ACME", "https://acme.example/hub", aliases=("Acme",), fetcher=_fetcher(200, HUB))
    assert not list(tmp_path.rglob("*.html"))


def test_unknown_categories_are_surfaced_before_registering():
    # A hub can yield rows that the review gate will hold; knowing that up front
    # is the difference between "registered" and "registered and serving".
    p = probe("ACME", "https://acme.example/hub", aliases=("Acme",), fetcher=_fetcher(
        200, HUB.replace("Endpoint Protection Platforms", "Some Unreviewed Market")))
    assert "Some Unreviewed Market" in p.unknown_categories


def test_registry_yaml_only_emits_earned_entries():
    good = probe("ACME", "https://a.example/hub", aliases=("Acme",), fetcher=_fetcher(200, HUB))
    bad = probe("MSFT", "https://n.example/x", fetcher=_fetcher(200, WRONG_PAGE))
    out = registry_yaml([good, bad])
    assert "ACME:" in out and "https://a.example/hub" in out
    assert "MSFT" not in out


def test_summarize_counts_every_verdict():
    ps = probe_all(
        [("A", "https://a.example", "vendor_hub"), ("B", "https://b.example", "vendor_hub")],
        aliases={"A": ("Acme",)},
        fetcher=_fetcher(200, HUB),
    )
    s = summarize(ps)
    assert s["probed"] == 2
    assert sum(s["by_verdict"].values()) == 2


def test_gaps_skip_already_registered_symbols():
    uni, reg = load_universe(), set(load_registry())
    gaps = candidates_from_registry_gaps(uni, reg)
    assert all(sym not in reg for sym, _, _ in gaps), "no re-probing what is registered"


def test_shipped_universe_is_valid():
    uni = load_universe()
    assert "CRWD" in uni
    for symbol, meta in uni.items():
        assert meta["aliases"], f"{symbol} needs aliases before it can be extracted"
        for c in meta["candidates"]:
            assert c["url"].startswith("https://"), f"{symbol}: {c['url']} must be https"
