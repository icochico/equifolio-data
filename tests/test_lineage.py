"""Metric lineage: fact resolution, explanation payload, /explain route + queries."""
from __future__ import annotations

import pytest

from src.api import lineage, queries


def test_fact_inputs_resolves_direct_and_nested():
    # direct facts
    assert set(lineage.fact_inputs("net_margin")) == {"net_income", "revenue"}
    # metric input resolved one level down to its facts (free_cash_flow -> ocf, capex)
    fcf = lineage.fact_inputs("fcf_margin")
    assert "operating_cash_flow" in fcf and "capex" in fcf
    assert lineage.fact_inputs("not_a_metric") == []


def test_build_explanation_shapes_payload_and_newest_filing():
    value_row = ("2026-03-28", 26.6, "quarterly")
    fact_rows = [
        ("revenue", 95359000000.0, "2026-03-28", "2026-05-01", "Revenues"),
        ("net_income", 24780000000.0, "2026-03-28", "2026-05-01", "NetIncomeLoss"),
        ("revenue", 90000000000.0, "2025-12-27", "2026-02-01", "Revenues"),
    ]
    out = lineage.build_explanation("aapl", "net_margin", value_row, fact_rows)

    assert out["symbol"] == "AAPL" and out["metric"] == "net_margin"
    assert out["value"] == 26.6 and out["as_of"] == "2026-03-28"
    assert out["formula"] == "(net_income / revenue) * 100"
    assert out["unit"] == "percent" and out["tier"] == 1
    assert set(out["inputs"]) == {"net_income", "revenue"}
    assert len(out["sources"]) == 3
    rev = out["sources"][0]
    assert rev["source_tag"] == "Revenues" and rev["filed"] == "2026-05-01"
    # the newest filing any input came from = when the value became knowable
    assert out["as_reported_filed"] == "2026-05-01"


def test_build_explanation_handles_missing_value():
    out = lineage.build_explanation("XYZ", "net_margin", None, [])
    assert out["value"] is None and out["as_of"] is None and out["sources"] == []
    assert out["as_reported_filed"] is None
    assert out["formula"]            # registry metadata still returned


def test_query_builders_are_parameterized():
    sql, p = queries.latest_metric_value("aapl", "roe")
    assert "ORDER BY dt DESC, period_type = 'ttm' DESC LIMIT 1" in sql and p["symbol"] == "AAPL"

    sql, p = queries.fact_provenance("aapl", ["revenue", "net_income"], "2026-03-28")
    assert "argMax(tag, filed)" in sql and "field IN {fields:Array(String)}" in sql
    assert p["fields"] == ["revenue", "net_income"] and p["as_of"] == "2026-03-28"
    # no as_of -> no cutoff clause
    sql2, p2 = queries.fact_provenance("aapl", ["revenue"])
    assert "period_end <=" not in sql2 and "as_of" not in p2


def test_explain_route(monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from src.api import auth, deps, keys
    from src.api.main import app

    class _Res:
        def __init__(self, rows):
            self.result_rows = rows

    class _CH:
        def query(self, sql, parameters=None):
            if "metric_values" in sql:
                return _Res([("2026-03-28", 26.6, "quarterly")])
            return _Res([("revenue", 95359000000.0, "2026-03-28", "2026-05-01", "Revenues"),
                         ("net_income", 24780000000.0, "2026-03-28", "2026-05-01", "NetIncomeLoss")])

    key, h = auth.mint_key()
    keys.store(h, "pro", "lineage@example.com")
    app.dependency_overrides[deps.get_client] = lambda: _CH()
    client = TestClient(app)
    try:
        r = client.get("/v1/explain/AAPL", params={"metric": "net_margin"},
                       headers={"X-API-Key": key})
        bad = client.get("/v1/explain/AAPL", params={"metric": "bogus"},
                         headers={"X-API-Key": key})
    finally:
        app.dependency_overrides.pop(deps.get_client, None)

    assert bad.status_code == 400
    assert r.status_code == 200
    d = r.json()
    assert d["value"] == 26.6 and d["formula"] == "(net_income / revenue) * 100"
    assert {s["fact"] for s in d["sources"]} == {"revenue", "net_income"}
    assert d["sources"][0]["source_tag"] == "Revenues"
    assert d["as_reported_filed"] == "2026-05-01"


def test_a_trailing_year_growth_says_so():
    """Revenue growth is TTM over TTM, stored on the quarterly grid. Energous'
    430% read as quarterly growth; its June quarter grew 217%."""
    out = lineage.build_explanation("WATT", "revenue_growth_yoy",
                                    ("2026-06-30", 430.5, "quarterly"), [])
    assert out["window"] == "trailing twelve months to 2026-06-30"
    assert "trailing" in out["name"].lower() or "ttm" in out["name"].lower()
    assert "trailing" in out["definition"].lower()
    # A margin is the quarter's own and says nothing more.
    assert lineage.build_explanation("AAPL", "net_margin",
                                     ("2026-03-28", 26.6, "quarterly"), [])["window"] is None


def test_market_cap_names_the_share_count_it_uses():
    # Marvell's market cap was price x 921.2M weighted diluted shares while the
    # explanation named only the 876.9M on the cover: it explained a figure it
    # did not produce. Market value takes the cover count, or the diluted one
    # where the cover is partial: the explanation names both and the rule.
    # The partial-cover test is against the basic count: a convertible
    # issuer's diluted count (CORZ 469.0M against 322.2M) is not partial cover.
    assert set(lineage.fact_inputs("market_cap")) == {"shares_basic", "shares_diluted",
                                                       "shares_outstanding"}
    entry = lineage._registry()["market_cap"]
    assert "basic" in entry["definition"] and "80%" in entry["definition"]
    assert ("if(shares_outstanding >= 0.8 * coalesce(shares_basic, shares_diluted), "
            "shares_outstanding, shares_diluted)") in entry["formula"]


def test_a_source_links_to_the_filer_by_cik():
    out = lineage.build_explanation("MRVL", "net_margin", ("2026-08-01", 11.2, "quarterly"),
                                    [("revenue", 2739.3e6, "2026-08-01", "2026-08-28", "Revenues", 1835632)])
    assert "CIK=1835632&" in out["sources"][0]["filing_url"]


def test_a_prospectus_fact_links_to_the_prospectus():
    # EDGAR's 10-K and 10-Q list does not hold a 424B4.
    out = lineage.build_explanation(
        "ANT", "net_margin", ("2026-09-30", -10.0, "quarterly"),
        [("revenue", 16_956e6, "2026-09-30", "2026-11-19",
          "prospectus:0001628280-26-074944:quarterly", 2130357)])
    assert out["sources"][0]["filing_url"] == (
        "https://www.sec.gov/Archives/edgar/data/2130357/000162828026074944/")
