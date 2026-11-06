"""The licence gate as a customer actually experiences it, through the routes."""
from __future__ import annotations

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from src.api import auth, deps, keys  # noqa: E402
from src.api.main import app  # noqa: E402


class _Res:
    def __init__(self, rows):
        self.result_rows = rows


class _FakeCH:
    """Records the parameters each query was run with, so a test can assert on
    the licence filter rather than only on the rows that came back."""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []

    def query(self, sql, parameters=None):
        self.calls.append((sql, parameters or {}))
        if "count()" in sql:
            return _Res([(412,)])
        if "FROM eod_bars" in sql:
            return _Res([("2026-01-02", 210.0, 212.5, 209.1, 211.8, 45e6, 211.3, "yahoo")])
        if "FROM eightk_classifications" in sql:
            return _Res([])
        if "FROM price_analytics" in sql:
            return _Res([])
        if "GROUP BY symbol, metric" in sql:      # /compare
            return _Res([("AAPL", "pe_ratio", 26.6, "2026-01-02", "daily")])
        if "FROM short_interest" in sql:
            return _Res([("2026-08-14", 5170553, 1369994, 3.77)])
        return _Res([("2026-01-02", 26.6, "daily")])


@pytest.fixture
def ch():
    fake = _FakeCH()
    app.dependency_overrides[deps.get_client] = lambda: fake
    yield fake
    app.dependency_overrides.pop(deps.get_client, None)


def _key(plan: str) -> dict:
    key, h = auth.mint_key()
    keys.store(h, plan, f"{plan}@example.com")
    return {"X-API-Key": key}


def test_a_customer_key_filters_eod_to_licensed_sources(ch):
    r = TestClient(app).get("/v1/eod/AAPL",
                            params={"from": "2026-01-01", "to": "2026-03-01"},
                            headers=_key("pro"))
    assert r.status_code == 200
    bar_query = next(p for sql, p in ch.calls if "count()" not in sql)
    assert "yahoo" not in bar_query["sources"], "unlicensed feed must not be queried"


def test_a_customer_is_told_what_the_licence_withheld(ch):
    """Silence here would read as 'we have no data for AAPL'."""
    r = TestClient(app).get("/v1/eod/AAPL",
                            params={"from": "2026-01-01", "to": "2026-03-01"},
                            headers=_key("pro"))
    notice = r.json()["license"]
    assert notice["withheld_rows"] == 412
    assert "redistribution" in notice["reason"]


def test_an_internal_key_runs_no_licence_filter(ch):
    r = TestClient(app).get("/v1/eod/AAPL",
                            params={"from": "2026-01-01", "to": "2026-03-01"},
                            headers=_key("internal"))
    assert r.status_code == 200
    assert r.json()["license"] is None, "nothing is withheld from ourselves"
    assert all("sources" not in p for _, p in ch.calls)
    assert len(ch.calls) == 1, "no withheld-count round trip when unrestricted"


def test_price_derived_metrics_are_refused_on_a_customer_key(ch, monkeypatch):
    monkeypatch.setenv("METRIC_PRICE_SOURCE", "eod_bars")
    monkeypatch.setenv("EOD_PROVIDER", "yahoo")
    r = TestClient(app).get("/v1/metrics/AAPL",
                            params={"metric": "pe_ratio", "period": "daily"},
                            headers=_key("pro"))
    assert r.status_code == 403
    assert "internal use only" in r.json()["detail"]


def test_the_same_metric_is_served_to_an_internal_key(ch, monkeypatch):
    monkeypatch.setenv("METRIC_PRICE_SOURCE", "eod_bars")
    monkeypatch.setenv("EOD_PROVIDER", "yahoo")
    r = TestClient(app).get("/v1/metrics/AAPL",
                            params={"metric": "pe_ratio", "period": "daily"},
                            headers=_key("internal"))
    assert r.status_code == 200
    assert r.json()["points"][0]["value"] == 26.6


def test_filings_derived_metrics_are_unaffected_by_the_price_licence(ch, monkeypatch):
    """The gate must not over-reach: net_margin needs no price at all."""
    monkeypatch.setenv("EOD_PROVIDER", "yahoo")
    r = TestClient(app).get("/v1/metrics/AAPL",
                            params={"metric": "net_margin", "period": "quarterly"},
                            headers=_key("pro"))
    assert r.status_code == 200


def test_short_interest_is_refused_on_a_customer_key(ch):
    """FINRA forbids charging an end user for this data, so a paying key must
    not receive it — and must be told which terms say so."""
    r = TestClient(app).get("/v1/short-interest/AAPL", headers=_key("pro"))
    assert r.status_code == 403
    assert "FINRA" in r.json()["detail"]


def test_short_interest_is_served_to_an_internal_key_with_attribution(ch):
    r = TestClient(app).get("/v1/short-interest/AAPL", headers=_key("internal"))
    assert r.status_code == 200
    assert r.json()["attribution"] == "Source: FINRA", (
        "FINRA's terms require they be named wherever the data appears")


def test_vendor_price_metrics_are_refused_to_customer_plans():
    """return_1y is computed from vendor EOD bars; a customer key may not rank,
    screen, compare or read it, while a filing-based metric stays open."""
    from src.api import licensing

    class Customer:
        internal = False

    class Internal:
        internal = True

    assert not licensing.metric_is_servable(Customer(), "return_1y")
    assert not licensing.metric_is_servable(Customer(), "rsi_14")
    assert licensing.metric_is_servable(Customer(), "roe")
    assert licensing.metric_is_servable(Internal(), "return_1y")


def test_sources_narrows_a_licence_but_never_widens_it(ch):
    TestClient(app).get("/v1/eod/AAPL", params={"from": "2026-01-01", "to": "2026-03-01",
                                                "sources": ["iex", "yahoo"]},
                        headers=_key("pro"))
    bar_query = next(p for sql, p in ch.calls if "count()" not in sql)
    assert bar_query["sources"] == ["iex"]


def test_an_internal_key_may_ask_for_iex_bars_alone(ch):
    TestClient(app).get("/v1/eod/AAPL", params={"from": "2026-01-01", "to": "2026-03-01",
                                                "sources": "iex"},
                        headers=_key("internal"))
    sql, p = ch.calls[0]
    assert "eod_bars_iex" in sql and p["sources"] == ["iex"]
    assert len(ch.calls) == 1, "nothing is withheld from ourselves"


def test_the_dilution_feed_carries_its_resale_condition(ch):
    r = TestClient(app).get("/v1/discover/dilution", headers=_key("pro"))
    assert r.status_code == 200
    assert "train" in r.json()["use_restriction"]


def test_a_valuation_series_credits_iex(ch):
    # Market value is struck on IEX's latest close, whose terms ask for credit
    # wherever it is shown (load/compute.py `_LATEST_IEX_CLOSE_SQL`).
    from src.ingest import iex_hist

    r = TestClient(app).get("/v1/metrics/AAPL", params={"metric": "market_cap"}, headers=_key("pro"))
    assert r.status_code == 200
    assert r.json()["attribution"] == iex_hist.ATTRIBUTION


def test_a_filings_series_carries_no_price_credit(ch):
    r = TestClient(app).get("/v1/metrics/AAPL", params={"metric": "roe"}, headers=_key("pro"))
    assert r.status_code == 200
    assert r.json()["attribution"] is None


def test_a_comparison_with_a_multiple_credits_iex(ch):
    from src.ingest import iex_hist

    r = TestClient(app).get("/v1/compare", params={"symbols": "AAPL,MSFT", "metrics": "roe,pe_ratio"},
                            headers=_key("pro"))
    assert r.status_code == 200
    assert r.json()["attribution"] == iex_hist.ATTRIBUTION


@pytest.mark.parametrize("path", ["/v1/sentiment/AAPL", "/v1/fear-greed/AAPL"])
@pytest.mark.parametrize("plan", ["free", "pro"])
def test_per_stock_sentiment_is_refused_on_a_customer_key(ch, path, plan):
    """Both read RSI, volatility and momentum computed from vendor EOD bars
    and put/call and IV from Cboe's delayed feed; neither may be resold, as
    the market-wide gauge already refuses."""
    r = TestClient(app).get(path, headers=_key(plan))
    assert r.status_code == 403
    assert "price_analytics" in r.json()["detail"]
    assert not ch.calls, "a refused request must not read the data"


@pytest.mark.parametrize("path", ["/v1/sentiment/AAPL", "/v1/fear-greed/AAPL"])
def test_per_stock_sentiment_is_served_to_an_internal_key(ch, path):
    r = TestClient(app).get(path, headers=_key("internal"))
    assert r.status_code == 200


def _withheld(monkeypatch):
    monkeypatch.setenv("METRIC_PRICE_SOURCE", "eod_bars")
    monkeypatch.setenv("EOD_PROVIDER", "yahoo")


def _metric_sql(ch):
    return [sql for sql, _ in ch.calls if "FROM metric_values" in sql]


def test_omitting_the_period_does_not_serve_the_daily_grid(ch, monkeypatch):
    """Only an explicit period=daily was refused: the same request without a
    period returned every grid, the vendor-priced daily one with it."""
    _withheld(monkeypatch)
    r = TestClient(app).get("/v1/metrics/AAPL", params={"metric": "pe_ratio"},
                            headers=_key("pro"))
    assert r.status_code == 200
    assert all("period_type != 'daily'" in s for s in _metric_sql(ch)), _metric_sql(ch)


@pytest.mark.parametrize("path, params", [
    ("/v1/rank", {"metric": "pe_ratio"}),
    ("/v1/compare", {"symbols": "AAPL", "metrics": "pe_ratio"}),
    ("/v1/screen", {"filter": "pe_ratio:gte:1"}),
])
def test_latest_value_readers_skip_the_daily_grid_on_a_customer_key(ch, monkeypatch, path, params):
    _withheld(monkeypatch)
    TestClient(app, raise_server_exceptions=False).get(path, params=params, headers=_key("pro"))
    assert _metric_sql(ch) and all("period_type != 'daily'" in s for s in _metric_sql(ch))


def test_an_internal_key_still_reads_the_daily_grid(ch, monkeypatch):
    _withheld(monkeypatch)
    TestClient(app, raise_server_exceptions=False).get(
        "/v1/rank", params={"metric": "pe_ratio"}, headers=_key("internal"))
    assert not any("period_type != 'daily'" in s for s in _metric_sql(ch))


def test_explain_refuses_the_daily_grid_to_a_withheld_key(ch, monkeypatch):
    _withheld(monkeypatch)
    r = TestClient(app).get("/v1/explain/AAPL", params={"metric": "pe_ratio", "period": "daily",
                                                       "dt": "2026-01-02"}, headers=_key("pro"))
    assert r.status_code == 403


@pytest.mark.parametrize("params", [{"metric": "pe_ratio"},
                                    {"metric": "pe_ratio", "dt": "2026-01-02"}])
def test_explain_reads_no_daily_row_for_a_withheld_key(ch, monkeypatch, params):
    """Its latest value, or a value on a date with no period, could be the
    vendor-priced daily one."""
    _withheld(monkeypatch)
    TestClient(app, raise_server_exceptions=False).get("/v1/explain/AAPL", params=params,
                                                       headers=_key("pro"))
    assert _metric_sql(ch) and all("period_type != 'daily'" in s for s in _metric_sql(ch))


def test_the_discover_screen_skips_the_daily_grid_on_a_customer_key(ch, monkeypatch):
    _withheld(monkeypatch)
    TestClient(app, raise_server_exceptions=False).get(
        "/v1/discover/screen", params={"filter": "pe_ratio:gte:1"}, headers=_key("pro"))
    assert _metric_sql(ch) and all("period_type != 'daily'" in s for s in _metric_sql(ch))
