"""Company profile from SEC submissions: sector/industry without a vendor."""
from __future__ import annotations

import json

from src.ingest.company_profile import (
    SILVER_COLUMNS,
    CompanyProfileScraper,
    parse_submission,
    sector_for_sic,
)

APPLE = {"cik": 320193, "name": "Apple Inc.", "sic": "3571",
         "sicDescription": "Electronic Computers", "exchanges": ["Nasdaq"],
         "tickers": ["AAPL"], "fiscalYearEnd": "0926"}


def test_tech_is_promoted_out_of_its_sic_division():
    """SIC buries computers in Manufacturing and software in Services, which is
    useless for a mostly-tech universe."""
    assert sector_for_sic("3571") == "Technology"   # computers
    assert sector_for_sic("7372") == "Technology"   # prepackaged software
    assert sector_for_sic("3674") == "Technology"   # semiconductors


def test_ordinary_divisions_still_map_normally():
    assert sector_for_sic("6021") == "Finance & Real Estate"
    assert sector_for_sic("4911") == "Utilities"
    assert sector_for_sic("5812") == "Retail Trade"
    assert sector_for_sic(2911) == "Manufacturing", "an int is accepted too"


def test_an_unclassifiable_sic_is_unknown_never_guessed():
    """A wrong sector silently corrupts every sector aggregate; absent does not."""
    for bad in (None, "", "not-a-code", "0000", "9999999"):
        assert sector_for_sic(bad) == "Unknown", bad


def test_parse_keeps_the_secs_own_industry_wording():
    p = parse_submission(APPLE)
    assert (p.symbol, p.cik, p.sector) == ("AAPL", 320193, "Technology")
    assert p.industry == "Electronic Computers", "SEC wording, not our taxonomy"
    assert (p.exchange, p.fiscal_year_end) == ("Nasdaq", "0926")


def test_parse_prefers_the_symbol_it_was_asked_about():
    # A CIK can carry several tickers; the file we fetched names the one we want.
    doc = dict(APPLE, tickers=["GOOG", "GOOGL"])
    assert parse_submission(doc, symbol="googl").symbol == "GOOGL"


def test_a_foreign_address_takes_its_country_code():
    # The SEC files a foreign business address with `stateOrCountry` null and
    # the EDGAR code in `countryCode`; a US one the other way round.
    nebius = dict(APPLE, tickers=["NBIS"], addresses={"business": {
        "city": "AMSTERDAM", "stateOrCountry": None, "isForeignLocation": 1,
        "country": "Netherlands", "countryCode": "P7"}})
    assert parse_submission(nebius).hq_state == "P7"
    domestic = dict(APPLE, addresses={"business": {
        "city": "CUPERTINO", "stateOrCountry": "CA", "countryCode": None}})
    assert parse_submission(domestic).hq_state == "CA"


def test_parse_returns_none_when_there_is_no_ticker():
    assert parse_submission({}) is None
    assert parse_submission(dict(APPLE, tickers=[])) is None


def test_fetch_stores_only_the_profile_fields(tmp_path, monkeypatch):
    """Submissions carry a full filing history; keeping it would turn bronze into
    gigabytes for data that fits in a few hundred bytes."""
    big = dict(APPLE, filings={"recent": {"form": ["10-K"] * 5000}})
    monkeypatch.setattr("src.ingest.sec.get_text", lambda url: json.dumps(big))
    s = CompanyProfileScraper({"AAPL": 320193}, data_dir=tmp_path)
    bdir = s.fetch("2026-08-14")
    stored = json.loads((bdir / "AAPL.json").read_text())
    assert "filings" not in stored
    assert stored["sic"] == "3571"


def test_fetch_is_resumable_and_survives_a_bad_cik(tmp_path, monkeypatch):
    calls = []

    def flaky(url):
        calls.append(url)
        if "0000000999" in url:
            raise OSError("404")
        return json.dumps(APPLE)

    monkeypatch.setattr("src.ingest.sec.get_text", flaky)
    s = CompanyProfileScraper({"AAPL": 320193, "BAD": 999}, data_dir=tmp_path)
    s.fetch("2026-08-14")
    assert s.fetch_errors == 1, "one dead CIK does not stop the run"

    before = len(calls)
    s.fetch("2026-08-14")
    assert len(calls) - before == 1, "already-fetched symbols are not refetched"


def test_parse_produces_the_table_schema(tmp_path, monkeypatch):
    monkeypatch.setattr("src.ingest.sec.get_text", lambda url: json.dumps(APPLE))
    s = CompanyProfileScraper({"AAPL": 320193}, data_dir=tmp_path)
    df = s.parse(s.fetch("2026-08-14"))
    assert list(df.columns) == list(SILVER_COLUMNS)
    assert df.row(0, named=True)["sector"] == "Technology"


def test_empty_bronze_still_carries_the_schema(tmp_path):
    s = CompanyProfileScraper({}, data_dir=tmp_path)
    d = s.bronze_dir("2026-08-14")
    d.mkdir(parents=True, exist_ok=True)
    df = s.parse(d)
    assert df.height == 0 and list(df.columns) == list(SILVER_COLUMNS)


def test_profile_route_unpacks_positional_rows(monkeypatch):
    """_rows yields TUPLES, not dicts. Indexing them by name 500s for every
    symbol that exists, while an unknown symbol still returns cleanly — so the
    bug hides behind the one case that looks safest to test."""
    from src.api.routes import data as route

    row = ("MU", 723125, "MICRON TECHNOLOGY INC", "3674",
           "Semiconductors & Related Devices", "Technology", "Nasdaq", "0903",
           "BOISE", "ID", "8000 S FEDERAL WAY", "83716", "208-368-4000", "DE",
           "operating")
    # The route makes three reads: the profile row, then the CEO and the
    # narrative. Only the first is positional-unpacked, which is what this
    # guards; the others are absent for this fixture.
    monkeypatch.setattr(route, "_rows",
                        lambda client, sql, *a, **k: [row] if "company_profiles" in sql else [])
    monkeypatch.setattr(route, "_cached", lambda parts, producer: producer())

    out = route.profile("mu", plan=None, client=None)
    assert out["symbol"] == "MU"
    assert out["sector"] == "Technology"
    assert out["industry"] == "Semiconductors & Related Devices"
    assert out["cik"] == 723125


def test_profile_route_returns_an_empty_profile_for_an_unknown_symbol():
    """Coverage is partial by nature, so an unknown symbol is an empty profile,
    not a 404."""
    from src.api.routes import data as route

    out = _run_profile(route, [])
    assert out["symbol"] == "ZZZZ" and out["sector"] == "Unknown"


def _run_profile(route, rows):
    orig_rows, orig_cached = route._rows, route._cached
    route._rows = lambda *a, **k: rows
    route._cached = lambda parts, producer: producer()
    try:
        return route.profile("zzzz", plan=None, client=None)
    finally:
        route._rows, route._cached = orig_rows, orig_cached


def test_profile_reads_the_ceo_name_forward(monkeypatch):
    """Form 4 names the owner surname first; the profile is prose."""
    from src.api.routes import data as route

    row = ("WATT", 1575793, "Energous Corp", "3663", "Radio", "Technology",
           "Nasdaq", "1231", "SAN JOSE", "CA", "", "", "", "DE", "operating")

    def rows(client, sql, *a, **k):
        if "company_profiles" in sql:
            return [row]
        if "insider_transactions" in sql:
            return [("Burak Mallorie Sara", "CEO & CFO")]
        return []

    monkeypatch.setattr(route, "_rows", rows)
    monkeypatch.setattr(route, "_cached", lambda parts, producer: producer())

    out = route.profile("watt", plan=None, client=None)
    assert out["ceo"] == "Mallorie Sara Burak"
    assert out["ceo_title"] == "CEO & CFO"


def test_a_new_listing_without_a_profile_is_profiled():
    """Profiles were built by hand and last refreshed on 18 September 2026;
    every company listed since (Anthropic, 19 November) had none, and the
    symbol list the dashboard searches is drawn from profiles, so it could
    not be found at all."""
    from src.ingest.company_profile import to_profile

    universe = [{"ticker": "ANT", "cik": 2130357}, {"ticker": "aapl", "cik": 320193},
                {"ticker": "", "cik": 5}, {"ticker": "ZZZ", "cik": 0}]
    assert to_profile(universe, have={"AAPL"}) == {"ANT": 2130357}
    assert to_profile(universe, have={"AAPL"}, full=True) == {"ANT": 2130357, "AAPL": 320193}
