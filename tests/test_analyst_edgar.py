"""Market-wide discovery via EDGAR full-text search."""
from __future__ import annotations

import json

from src.ingest.analyst_edgar import (
    PAGE_SIZE,
    Hit,
    cik_to_symbol,
    company_aliases,
    parse_results,
    search,
    search_all,
)


def _payload(hits: list[dict]) -> str:
    return json.dumps({"hits": {"total": {"value": len(hits)}, "hits": hits}})


def _hit(cik="1234567", acc="0001178913-22-003323", doc="exhibit_99-1.htm",
         name="ACME CORP (ACME)", form="EX-99.1", date="2025-03-04") -> dict:
    return {
        "_id": f"{acc}:{doc}",
        "_source": {"ciks": [cik], "display_names": [name],
                    "file_type": form, "file_date": date},
    }


def test_hits_carry_the_cik_and_a_resolvable_document_url():
    [h] = parse_results(json.loads(_payload([_hit()])))
    assert h.cik == "1234567"
    assert h.accession == "0001178913-22-003323"
    assert h.url.endswith("/000117891322003323/exhibit_99-1.htm"), "dashes stripped"


def test_results_without_a_cik_are_dropped():
    # Attribution is the whole point — a hit we cannot attribute is not a row.
    assert parse_results(json.loads(_payload([{"_id": "a:b", "_source": {}}]))) == []


def test_leading_zeros_are_stripped_so_ciks_match_the_symbol_master():
    [h] = parse_results(json.loads(_payload([_hit(cik="0000320193")])))
    assert h.cik == "320193"
    master = cik_to_symbol([{"cik": 320193, "ticker": "aapl", "name": "Apple Inc."}])
    assert master[h.cik][0] == "AAPL", "ticker is normalised to upper"


def test_legal_suffixes_are_stripped_to_get_the_name_used_in_prose():
    # SEC carries legal names in caps; the press release says "ServiceNow".
    assert company_aliases("SERVICENOW, INC.")[0] == "Servicenow"
    assert company_aliases("Palo Alto Networks Inc")[0] == "Palo Alto Networks"
    # A three-word name also offers its first two: both forms occur in prose.
    assert "Palo Alto" in company_aliases("Palo Alto Networks Inc")
    # But never a bare fragment — an alias decides where a category ends.
    assert "Palo" not in company_aliases("Palo Alto Networks Inc")
    assert company_aliases("Fortinet, Inc.") == ("Fortinet",)
    assert company_aliases("") == ()


def test_search_pages_until_a_short_page():
    pages = [_payload([_hit(acc=f"acc-{i}") for i in range(PAGE_SIZE)]),
             _payload([_hit(acc="last")])]
    calls: list[str] = []

    def fake(url: str) -> str:
        calls.append(url)
        return pages[len(calls) - 1] if len(calls) <= len(pages) else _payload([])

    hits = search('"Magic Quadrant"', fetcher=fake, max_results=1000)
    assert len(hits) == PAGE_SIZE + 1
    assert len(calls) == 2, "a short page ends paging"


def test_the_same_exhibit_is_never_counted_twice():
    """One exhibit can match several report phrases, and EDGAR can repeat a hit
    across pages — either way it is one document."""
    same = _payload([_hit(), _hit()])
    hits = search('"Magic Quadrant"', fetcher=lambda u: same, max_results=100)
    assert len(hits) == 1

    both = search_all(('"Magic Quadrant"', '"Forrester Wave"'),
                      fetcher=lambda u: same, max_results=100)
    assert len(both) == 1


def test_search_stops_on_an_empty_page():
    hits = search('"x"', fetcher=lambda u: _payload([]), max_results=1000)
    assert hits == []


def test_peer_insights_is_not_a_search_phrase():
    """Peer Insights is not a ranked evaluation, so it must not even be
    harvested as a candidate."""
    from src.ingest.analyst_edgar import QUERIES

    assert not any("peer insights" in q.lower() for q in QUERIES)


def test_hit_url_uses_the_shared_sec_archive_layout():
    h = Hit(cik="320193", accession="0000320193-25-000001", document="ex99.htm",
            form="EX-99.1", filed="2025-01-01", display_name="APPLE INC")
    assert h.url == ("https://www.sec.gov/Archives/edgar/data/320193/"
                     "000032019325000001/ex99.htm")


def test_build_edgar_silver_writes_bronze_and_gated_silver(tmp_path, monkeypatch):
    """The market-wide path lands in the same dataset, behind the same gate."""
    import polars as pl

    from src.ingest import analyst_edgar as mod

    doc = ("<html><body>Acme Corporation was named a Leader in the 2025 Gartner "
           "Magic Quadrant for Endpoint Protection Platforms. Acme was also named a "
           "Leader in the 2025 Gartner Magic Quadrant for Some Unreviewed Market."
           "</body></html>")
    hit = Hit(cik="99", accession="0000099-25-000001", document="ex99.htm",
              form="EX-99.1", filed="2025-02-02", display_name="ACME CORPORATION")

    monkeypatch.setattr(mod, "search_all", lambda **kw: [hit])
    monkeypatch.setattr("src.ingest.symbols.fetch_symbols",
                        lambda: [{"cik": 99, "ticker": "ACME", "name": "ACME CORPORATION"}])
    monkeypatch.setattr(mod.sec, "get_text", lambda url: doc)

    out = mod.build_edgar_silver(as_of="2026-08-13", data_dir=tmp_path)

    assert out["fetched"] == 1 and out["errors"] == 0
    bronze = list((tmp_path / "bronze" / mod.SOURCE).rglob("ACME__*"))
    assert bronze and bronze[0].read_text() == doc, "bronze is byte-for-byte as received"

    df = pl.read_parquet(out["path"])
    served = set(df["category"].to_list())
    assert "Endpoint Protection Platforms" in served
    assert "Some Unreviewed Market" not in served, "the review gate still applies"
    assert set(df["source_kind"].to_list()) == {mod.SOURCE_KIND}
    assert df["source_url"].to_list()[0].startswith("https://www.sec.gov/Archives/")


def test_build_edgar_silver_survives_an_unfetchable_filing(tmp_path, monkeypatch):
    from src.ingest import analyst_edgar as mod

    hits = [Hit("99", "0000099-25-000001", "ok.htm", "EX-99.1", "2025-01-01", "ACME CORP"),
            Hit("99", "0000099-25-000002", "gone.htm", "EX-99.1", "2025-01-02", "ACME CORP")]
    good = ("<html>Acme was named a Leader in the 2025 Gartner Magic Quadrant for "
            "Endpoint Protection Platforms.</html>")

    def flaky(url):
        if "gone" in url:
            raise OSError("404")
        return good

    monkeypatch.setattr(mod, "search_all", lambda **kw: hits)
    monkeypatch.setattr("src.ingest.symbols.fetch_symbols",
                        lambda: [{"cik": 99, "ticker": "ACME", "name": "ACME CORP"}])
    monkeypatch.setattr(mod.sec, "get_text", flaky)

    out = mod.build_edgar_silver(as_of="2026-08-13", data_dir=tmp_path)
    assert out["fetched"] == 1 and out["errors"] == 1, "one bad document is not fatal"
    assert out["rows"] >= 1
