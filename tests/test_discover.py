"""Discovery feeds: 8-K classification, guidance direction and query shapes."""
from __future__ import annotations

from src.api import discover as dq
from src.api import queries


def test_items_are_split_and_classified():
    items = ("Entry into a Material Definitive Agreement · Creation of a Direct Financial "
             "Obligation or an Obligation under an Off-Balance Sheet Arrangement of a "
             "Registrant · Financial Statements and Exhibits")
    assert dq.split_items(items)[0] == "Entry into a Material Definitive Agreement"
    assert dq.classify_items(items) == ["deal", "financing"]


def test_a_leadership_item_with_semicolons_stays_one_item():
    items = ("Departure of Directors or Certain Officers; Election of Directors; Appointment "
             "of Certain Officers: Compensatory Arrangements of Certain Officers")
    assert len(dq.split_items(items)) == 1
    assert dq.classify_items(items) == ["leadership"]


def test_boilerplate_alone_is_other_and_results_are_earnings():
    assert dq.classify_items("Other Events · Financial Statements and Exhibits") == ["other"]
    assert dq.classify_items("Regulation FD Disclosure") == ["other"]
    assert dq.classify_items(
        "Results of Operations and Financial Condition · Financial Statements and Exhibits"
    ) == ["earnings"]


def test_warning_signs_are_their_own_category():
    assert "warning" in dq.classify_items(
        "Notice of Delisting or Failure to Satisfy a Continued Listing Rule or Standard")
    assert "warning" in dq.classify_items("Changes in Registrant's Certifying Accountant")


def test_guidance_direction_compares_midpoints():
    # Apogee FY27 revenue: $1.46–1.50B from $1.38–1.43B.
    assert dq.guidance_direction(1.46e9, 1.50e9, 1.38e9, 1.43e9) == "raised"
    assert dq.guidance_direction(90.0, 100.0, 95.0, 105.0) == "lowered"
    assert dq.guidance_direction(100.0, 110.0, 100.0, 110.0) == "maintained"
    # A point estimate against a range.
    assert dq.guidance_direction(192e9, 192e9, 167e9, None) == "raised"
    assert dq.guidance_direction(1.0, 2.0, None, None) == "maintained"


def test_every_feed_maps_tickers_to_one_primary_listing():
    for sql, _ in (dq.insider_buys(30, "officers", 1e9, 1, 0, "value", 10),
                   dq.holder_flows("up", 0, 100, 10),
                   dq.activist_stakes(30, "13D", 0, 10),
                   dq.events(7, 0, 10), dq.deals(30, 0, 10),
                   dq.guidance_changes(30, 10), dq.recent_releases(7, 0, 10),
                   dq.dilution(30, 0, list(dq.DILUTIVE), 0.5, 10)):
        assert "listing AS (" in sql and "listing AS l" in sql


def test_insider_filters_by_role():
    officers, _ = dq.insider_buys(30, "officers", 0, 1, 0, "value", 10)
    holders, _ = dq.insider_buys(30, "holders", 0, 1, 0, "value", 10)
    everyone, _ = dq.insider_buys(30, "all", 0, 1, 0, "buyers", 10)
    assert "NOT match(lower(i.insider_role)" in officers
    assert "AND match(lower(i.insider_role)" in holders
    assert "insider_role)" not in everyone.split("AS d")[0].split("i.price > 0")[1]
    assert "ORDER BY buyers DESC" in everyone


def test_holder_flows_exclude_new_listings_and_remaps():
    sql, params = dq.holder_flows("down", 0, 150, 10)
    assert "prev.n >= {min_holders:UInt32}" in sql and params["min_holders"] == 150
    assert "cur.n >= 0.6 * prev.n" in sql and "ORDER BY d ASC" in sql


def test_holder_flows_for_given_symbols_skip_the_ranking_guards():
    sql, params = dq.holder_flows("up", 1e9, 150, 10, symbols=["AMD", "NVDA"])
    assert "l.symbol IN {symbols:Array(String)}" in sql and params["symbols"] == ["AMD", "NVDA"]
    # The caller named these stocks: size, new-listing and remap filters are for ranking.
    assert "min_holders:UInt32" not in sql and "0.6 * prev.n" not in sql and "min_cap" not in sql
    assert "ORDER BY d DESC" in sql


def test_holder_flows_without_symbols_are_unchanged():
    sql, params = dq.holder_flows("up", 0, 100, 10)
    assert "symbols" not in sql and "symbols" not in params


def test_filing_url():
    assert dq.filing_url(1841666, "0001841666-26-000058") == (
        "https://www.sec.gov/Archives/edgar/data/1841666/000184166626000058/"
        "0001841666-26-000058-index.htm")


def test_screen_keeps_one_current_listing_and_binds_every_value():
    sql, params, metrics = dq.screen([("roe", "gte", 15.0), ("debt_to_equity", "lte", 1.0)],
                                     ["fcf_yield"], "roe", True, 1e10, "Technology", 20, 0)
    assert metrics == ["roe", "debt_to_equity", "fcf_yield", "market_cap"]
    assert "SELECT symbol FROM listing" in sql and "SELECT symbol FROM fresh" in sql
    assert params["v0"] == 15.0 and params["sector"] == "Technology"
    # No requested metric id or threshold is spliced into the SQL text: each is
    # bound (the registry's own category lists in the latest-value filter are
    # the only metric names written in).
    assert "metric = {m0:String}" in sql and params["m0"] == "roe" and "15.0" not in sql
    assert "'roe'" not in sql.replace(queries._latest_grid(), "")
    # A zero debt / equity is a real zero now that debt gaps are filled at source.
    assert "argMaxIf(toNullable(value), (dt, period_type = 'ttm'), metric = {m1:String}) AS c1" in sql and "nullIf" not in sql
    assert "ORDER BY v.c0 DESC NULLS LAST" in sql


def test_screen_rows_carry_the_issuer_cik():
    """A caller dropping a company's other share classes and listings (tax-loss
    harvesting's replacement candidates) needs the issuer, not only the ticker."""
    sql, _, _ = dq.screen([("market_cap", "gt", 0.0)], [], "market_cap", True, 0, "Energy", 500, 0)
    assert "SELECT l.symbol, l.name, l.sector, l.cik, count() OVER () AS total" in sql


def test_the_screen_route_serves_the_cik(monkeypatch):
    import pytest

    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from src.api import auth, deps, keys
    from src.api.main import app
    from src.api.routes import discover as route

    class _Res:
        def __init__(self, rows):
            self.result_rows = rows

    class _CH:
        def query(self, sql, parameters=None):
            return _Res([("XOM", "Exxon Mobil Corp", "Energy", 34088, 1, 4.6e11)])

    monkeypatch.setattr(route, "_cached", lambda key, producer, **kw: producer())
    app.dependency_overrides[deps.get_client] = lambda: _CH()
    try:
        key, h = auth.mint_key()
        keys.store(h, "internal", "internal@example.com")
        r = TestClient(app).get("/v1/discover/screen",
                                params={"filter": "market_cap:gt:0", "sector": "Energy"},
                                headers={"X-API-Key": key})
    finally:
        app.dependency_overrides.pop(deps.get_client, None)
    assert r.status_code == 200, r.text
    row = r.json()["results"][0]
    assert row["cik"] == 34088 and row["values"]["market_cap"] == 4.6e11


def _screen_sql(monkeypatch, params, plan="internal"):
    """The SQL the screen route sent, for `plan`'s key and query `params`."""
    import pytest

    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from src.api import auth, deps, keys, licensing
    from src.api.main import app
    from src.api.routes import discover as route

    sent = []

    class _Res:
        result_rows = []

    class _CH:
        def query(self, sql, parameters=None):
            sent.append(sql)
            return _Res()

    monkeypatch.setattr(route, "_cached", lambda key, producer, **kw: producer())
    monkeypatch.setattr(licensing, "price_data_is_redistributable", lambda: False)
    app.dependency_overrides[deps.get_client] = lambda: _CH()
    try:
        key, h = auth.mint_key()
        keys.store(h, plan, f"{plan}@example.com")
        r = TestClient(app).get("/v1/discover/screen", params=params,
                                headers={"X-API-Key": key})
    finally:
        app.dependency_overrides.pop(deps.get_client, None)
    assert r.status_code == 200, r.text
    return sent[0]


def test_a_resellable_screen_leaves_out_the_vendor_priced_daily_grid(monkeypatch):
    """The sellable edition calls with the app's internal key and
    `resellable=true`; it must get what a customer key would, as news does."""
    from src.api.queries import NO_DAILY

    base = {"filter": "pe_ratio:lt:20"}
    assert NO_DAILY not in _screen_sql(monkeypatch, base)
    assert NO_DAILY in _screen_sql(monkeypatch, {**base, "resellable": "true"})


def test_screens_never_use_metrics_computed_from_vendor_prices():
    """Every metric the price executors compute (from vendor EOD bars) is in a
    category the screener refuses, and nothing else is."""
    from metrics.engine.price_executors import PRICE_EXECUTORS
    from src.api import catalog
    from src.api.routes.discover import VENDOR_CATEGORIES, _screenable

    vendor = {k for k, m in catalog.catalog().items() if m["category"] in VENDOR_CATEGORIES}
    assert vendor == set(PRICE_EXECUTORS)
    assert not vendor & set(_screenable())


def test_dilution_needs_two_answers_to_agree_and_leaves_out_spacs():
    sql, p = dq.dilution(30, 1e8, ["convertible"], 0.6, 25)
    assert "securities_kind IN {kinds:Array(String)}" in sql
    assert "issues_securities >= 0.5" in sql and "event_type != 'spac'" in sql
    assert p["kinds"] == ["convertible"] and p["conf"] == 0.6 and p["min_cap"] == 1e8


def test_the_dilutive_kinds_match_the_classifiers():
    from src.transform.eightk_classify import DILUTIVE
    assert dq.DILUTIVE == DILUTIVE
