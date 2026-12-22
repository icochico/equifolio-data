"""CUSIP -> ticker bootstrap by issuer-name match."""
from __future__ import annotations

from src.transform.cusip import bootstrap, normalize_name

SYMBOLS = [
    {"ticker": "AAPL", "cik": 320193, "name": "Apple Inc."},
    {"ticker": "AXP", "cik": 4962, "name": "American Express Co"},
    {"ticker": "KO", "cik": 21344, "name": "Coca-Cola Co"},
    # dual-class -> ambiguous normalized name, must be dropped
    {"ticker": "GOOGL", "cik": 1652044, "name": "Alphabet Inc."},
    {"ticker": "GOOG", "cik": 1652044, "name": "Alphabet Inc."},
]


def test_normalize_strips_suffix_punctuation_and_class():
    assert normalize_name("Apple Inc.") == "APPLE"
    assert normalize_name("APPLE INC") == "APPLE"
    assert normalize_name("Coca-Cola Co") == "COCACOLA"
    assert normalize_name("American Express Co") == "AMERICANEXPRESS"
    assert normalize_name("Berkshire Hathaway Cl A") == "BERKSHIREHATHAWAY"


def test_bootstrap_matches_clean_names_and_reports_tail():
    holdings = [
        {"cusip": "037833100", "issuer": "APPLE INC"},
        {"cusip": "025816109", "issuer": "AMERICAN EXPRESS CO"},
        {"cusip": "191216100", "issuer": "COCA COLA CO"},
        {"cusip": "674599105", "issuer": "OCCIDENTAL PETE CORP"},  # abbrev -> unmatched
    ]
    mapped, unmatched = bootstrap(holdings, SYMBOLS)

    by_cusip = {m["cusip"]: m["ticker"] for m in mapped}
    assert by_cusip["037833100"] == "AAPL"
    assert by_cusip["025816109"] == "AXP"
    assert by_cusip["191216100"] == "KO"
    assert [u["issuer"] for u in unmatched] == ["OCCIDENTAL PETE CORP"]


def test_ambiguous_dual_class_name_is_not_matched():
    mapped, unmatched = bootstrap(
        [{"cusip": "02079K305", "issuer": "ALPHABET INC"}], SYMBOLS)
    assert mapped == []
    assert unmatched[0]["cusip"] == "02079K305"


def test_preferred_shares_do_not_block_common_stock_match():
    symbols = [
        {"ticker": "COF", "cik": 927628, "name": "Capital One Financial Corp"},
        {"ticker": "COF-PI", "cik": 927628, "name": "Capital One Financial Corp"},
        {"ticker": "COF-PJ", "cik": 927628, "name": "Capital One Financial Corp"},
    ]
    mapped, _ = bootstrap(
        [{"cusip": "14040H105", "issuer": "CAPITAL ONE FINL CORP"}], symbols)
    assert mapped[0]["ticker"] == "COF"


# --- one issuer name over many securities ----------------------------------

_SYMS = [{"ticker": "SU", "cik": 1, "name": "Suncor Energy Inc"},
         {"ticker": "STT", "cik": 2, "name": "State Street Corp"},
         {"ticker": "AAPL", "cik": 3, "name": "Apple Inc"}]


def test_a_fund_family_name_maps_to_nothing_rather_than_the_wrong_company():
    """iShares files 339 distinct ETFs as issuer "ISHARES TR". Name-matching
    handed all of them Suncor's ticker, because "ISHARES TR" normalises to
    something that collided. One name over many CUSIPs is unresolvable."""
    holdings = [
        {"cusip": "46432F339", "issuer": "SUNCOR ENERGY INC"},
        {"cusip": "464287200", "issuer": "ISHARES TR"},
        {"cusip": "464287655", "issuer": "ISHARES TR"},
        {"cusip": "464288000", "issuer": "ISHARES TR"},
    ]
    mapped, unmatched = bootstrap(holdings, _SYMS)
    tickers = {m["cusip"]: m["ticker"] for m in mapped}
    assert tickers == {"46432F339": "SU"}, "only the unambiguous name maps"
    assert {u["cusip"] for u in unmatched} == {"464287200", "464287655", "464288000"}


def test_the_same_security_filed_twice_still_maps():
    """Two filers naming one CUSIP is not ambiguity — it is agreement."""
    holdings = [
        {"cusip": "037833100", "issuer": "APPLE INC"},
        {"cusip": "037833100", "issuer": "Apple Inc."},
    ]
    mapped, unmatched = bootstrap(holdings, _SYMS)
    assert [m["ticker"] for m in mapped] == ["AAPL"]
    assert unmatched == []


def test_dropping_the_ambiguous_tail_never_invents_a_ticker():
    """Every mapped CUSIP must be the sole holder of its normalised name."""
    holdings = [{"cusip": f"CUSIP{i:04d}", "issuer": "SPDR SERIES TRUST"} for i in range(50)]
    mapped, unmatched = bootstrap(holdings, _SYMS)
    assert mapped == []
    assert len(unmatched) == 50


def test_cusip_check_digit_and_placeholders():
    from src.transform.cusip import is_valid_cusip

    assert is_valid_cusip("037833100")        # Apple
    assert is_valid_cusip("67066G104")        # NVIDIA
    assert not is_valid_cusip("037833101")    # wrong check digit
    assert not is_valid_cusip("000000000")    # placeholder that passes the checksum
    assert not is_valid_cusip("N/A")


def test_a_placeholder_cusip_is_never_mapped():
    from src.transform.cusip import bootstrap

    mapped, _ = bootstrap([{"cusip": "000000000", "issuer": "N/A"}],
                          [{"ticker": "NA", "name": "N/A"}])
    assert mapped == []


def test_the_fails_files_are_reduced_before_they_become_python_rows(tmp_path, monkeypatch):
    """Every partition as dicts took more than the scheduler's 4 GB; only each
    CUSIP's newest row is needed."""
    import polars as pl

    from src import runtime
    from src.ingest import ftd

    for day, sym in (("2026-10-01", "OLD"), ("2026-11-01", "NEW")):
        d = tmp_path / "silver" / "ftd" / f"dt={day}"
        d.mkdir(parents=True)
        pl.DataFrame({"cusip": ["123456789"] * 50 + ["987654321"], "symbol": [sym] * 50 + ["KEEP"],
                      "settlement_date": [day] * 51, "description": [f"{sym} CO"] * 51,
                      "quantity": [1] * 51}).write_parquet(d / "data.parquet")
    seen = []
    real = ftd.map_rows
    monkeypatch.setattr(ftd, "map_rows", lambda rows: seen.append(len(rows)) or real(rows))
    got = {r["cusip"]: (r["ticker"], r["issuer"]) for r in runtime._ftd_map_rows(str(tmp_path))}
    assert got == {"123456789": ("NEW", "NEW CO"), "987654321": ("KEEP", "NEW CO")}
    assert seen == [2]


def test_the_cusip_bootstrap_runs_in_a_process_of_its_own():
    from src.runtime import isolated_jobs

    assert "bootstrap:cusip" in isolated_jobs()
