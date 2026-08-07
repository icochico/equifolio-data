"""Phase 4: silver rows and the scraper's bronze -> silver contract."""
from __future__ import annotations

import json

from src.ingest.analyst import AnalystSourceScraper, SourceCandidate, bronze_filename
from src.transform.analyst_extract import Placement
from src.transform.analyst_normalize import ReviewItem
from src.transform.analyst_silver import SILVER_COLUMNS, placement_rows, review_rows, to_frame

DOC = (
    "<html><body>"
    "Acme Named a Leader in the 2025 Gartner Magic Quadrant for Endpoint Protection Platforms "
    "Download report "
    "Acme Named a Leader in the 2024 Gartner Magic Quadrant for Some Unreviewed Market "
    "Download report"
    "</body></html>"
)


def _p(category: str, year: int, leader: bool = True, conf: float = 1.0) -> Placement:
    return Placement(
        firm="Gartner", report_type="Magic Quadrant", category=category, category_raw=category,
        year=year, tier="Leader" if leader else "Visionary", region="global",
        is_leader=leader, in_scope=True, confidence=conf, evidence=f"{category} {year}",
    )


def test_placement_rows_carry_the_source_and_canonical_columns():
    rows = placement_rows("crwd", [_p("Endpoint Protection Platforms", 2025)],
                          source_url="https://vendor/hub", source_kind="vendor_hub")
    assert len(rows) == 1
    r = rows[0]
    assert r["symbol"] == "CRWD", "symbol is normalised"
    assert r["source_url"] == "https://vendor/hub", "no row without a citation"
    assert r["is_leader"] is True and r["year"] == 2025
    assert set(r) == set(SILVER_COLUMNS)


def test_empty_partition_still_carries_the_schema():
    # A loader cannot infer column types from a frame with no columns.
    df = to_frame([])
    assert df.height == 0
    assert list(df.columns) == list(SILVER_COLUMNS)


def test_frame_types_are_stable():
    df = to_frame(placement_rows("CRWD", [_p("Endpoint Protection Platforms", 2025)]))
    assert df.height == 1
    assert str(df.schema["year"]).startswith("Int")
    assert str(df.schema["is_leader"]) == "Boolean"


def test_review_rows_keep_the_reason_and_evidence():
    items = [ReviewItem(symbol="CRM", firm="Gartner", category="New Market", year=2025,
                        tier="Leader", reason="unknown-category", confidence=1.0,
                        evidence="some text", source_url="https://vendor/hub")]
    rows = review_rows(items)
    assert rows[0]["reason"] == "unknown-category"
    assert rows[0]["evidence"] == "some text"
    assert rows[0]["source_url"] == "https://vendor/hub"


def test_parse_returns_only_reviewed_rows_and_holds_the_rest(tmp_path, monkeypatch):
    """The gate runs inside parse(): an unreviewed category must not reach silver."""
    cands = [SourceCandidate(url="https://vendor/hub", kind="vendor_hub")]
    scraper = AnalystSourceScraper("ACME", cands, data_dir=tmp_path,
                                   company_aliases=("Acme",))
    monkeypatch.setattr(AnalystSourceScraper, "_get", lambda self, url: (200, DOC + " " * 600))

    bronze = scraper.fetch("2026-08-05")
    df = scraper.parse(bronze)

    served = set(df["category"].to_list())
    assert "Endpoint Protection Platforms" in served, "known category is served"
    assert "Some Unreviewed Market" not in served, "unreviewed category is held back"
    assert any(i.category == "Some Unreviewed Market" for i in scraper.pending_review)
    assert set(df["source_url"].to_list()) == {"https://vendor/hub"}


def test_parse_reads_only_this_symbols_bronze(tmp_path):
    """A bronze dir accumulates every symbol in a batch — parse must not read
    another company's documents."""
    bdir = tmp_path / "bronze" / "analyst" / "analyst_placements" / "dt=2026-08-05"
    bdir.mkdir(parents=True)
    (bdir / bronze_filename("ACME", "https://a/hub")).write_text(DOC, encoding="utf-8")
    (bdir / bronze_filename("OTHER", "https://o/hub")).write_text(
        "Other Named a Leader in the 2025 Gartner Magic Quadrant for "
        "Endpoint Protection Platforms", encoding="utf-8")
    (bdir / "ACME__manifest.json").write_text(json.dumps(
        {"symbol": "ACME", "best": {"url": "https://a/hub", "kind": "vendor_hub"}, "outcomes": []}
    ))

    scraper = AnalystSourceScraper("ACME", [], data_dir=tmp_path, company_aliases=("Acme",))
    df = scraper.parse(bdir)
    assert df.height >= 1
    assert set(df["symbol"].to_list()) == {"ACME"}


def test_write_silver_is_atomic_and_idempotent(tmp_path, monkeypatch):
    cands = [SourceCandidate(url="https://vendor/hub", kind="vendor_hub")]
    scraper = AnalystSourceScraper("ACME", cands, data_dir=tmp_path, company_aliases=("Acme",))
    monkeypatch.setattr(AnalystSourceScraper, "_get", lambda self, url: (200, DOC + " " * 600))

    bronze = scraper.fetch("2026-08-05")
    out1 = scraper.write_silver(scraper.parse(bronze), "2026-08-05")
    out2 = scraper.write_silver(scraper.parse(bronze), "2026-08-05")
    assert out1 == out2 and out1.exists()
    assert not list(out1.parent.glob("*.tmp")), "temp file is renamed, not left behind"
