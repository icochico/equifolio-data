"""GET /v1/growth-breakdown: reported, acquired and organic growth, all as filed."""
from __future__ import annotations

from datetime import date

import pytest

from src.api import growth_breakdown as gb
from src.api.growth_breakdown import assemble as _assemble

#: The clock every test runs on, so the suite does not age out.
TODAY = date(2026, 10, 18)


def assemble(*args, today=TODAY):
    return _assemble(*args, today=today)


@pytest.fixture(autouse=True)
def _frozen_clock(monkeypatch):
    monkeypatch.setattr(gb, "_today", lambda: TODAY)

VIAV_ANNUAL = [("revenue", date(2024, 6, 29), 1_000_400_000.0, 912093),
               ("revenue", date(2025, 6, 28), 1_084_300_000.0, 912093),
               ("revenue", date(2026, 6, 27), 1_518_300_000.0, 912093),
               ("acquisitions", date(2025, 6, 28), 120_900_000.0, 912093),
               ("acquisitions", date(2026, 6, 27), 399_300_000.0, 912093)]


def test_viavi_reported_growth_and_acquisition_intensity():
    b = assemble("VIAV", VIAV_ANNUAL, [], [])
    assert b["fy_end"] == "2026-06-27" and b["prior_fy_end"] == "2025-06-28"
    assert b["reported_growth"] == pytest.approx(1_518.3 / 1_084.3 - 1)
    assert b["acquisitions"] == 399_300_000.0
    assert b["acquisition_intensity"] == pytest.approx(399.3 / 1_084.3)
    assert b["pro_forma"] is None and b["stated_organic"] is None


def test_prior_year_is_found_across_a_53_week_year():
    annual = [("revenue", date(2025, 6, 28), 100.0, 1), ("revenue", date(2026, 7, 4), 120.0, 1)]
    assert assemble("X", annual, [], [])["prior_fy_end"] == "2025-06-28"   # 371 days


def test_a_filed_zero_is_kept_and_a_missing_figure_is_null():
    annual = [("revenue", date(2024, 12, 31), 100.0, 1), ("revenue", date(2025, 12, 31), 110.0, 1),
              ("acquisitions", date(2025, 12, 31), 0.0, 1)]
    b = assemble("X", annual, [], [])
    assert (b["acquisitions"], b["acquisition_intensity"]) == (0.0, 0.0)
    b = assemble("X", annual[:2], [], [])
    assert (b["acquisitions"], b["acquisition_intensity"]) == (None, None)


def test_non_positive_prior_revenue_gives_no_growth_and_no_intensity():
    annual = [("revenue", date(2024, 12, 31), 0.0, 1), ("revenue", date(2025, 12, 31), 50.0, 1),
              ("acquisitions", date(2025, 12, 31), 10.0, 1)]
    b = assemble("X", annual, [], [])
    assert b["reported_growth"] is None and b["acquisition_intensity"] is None
    assert b["acquisitions"] == 10.0


def test_a_negative_acquisitions_figure_is_not_served():
    annual = [("revenue", date(2024, 12, 31), 100.0, 1), ("revenue", date(2025, 12, 31), 110.0, 1),
              ("acquisitions", date(2025, 12, 31), -5.0, 1)]
    assert assemble("X", annual, [], [])["acquisitions"] is None


AWI_ANNUAL = [("revenue", date(2024, 12, 31), 1_446_000_000.0, 7431),
              ("revenue", date(2025, 12, 31), 1_600_000_000.0, 7431)]


def test_pro_forma_growth_for_the_same_fiscal_year():
    pf = [("A2", date(2026, 2, 24), date(2025, 12, 31), 1_628_500_000.0, 1_522_800_000.0)]
    got = assemble("AWI", AWI_ANNUAL, pf, [])["pro_forma"]
    assert got["growth"] == pytest.approx(1_628.5 / 1_522.8 - 1) and got["accession"] == "A2"


def test_pro_forma_for_another_year_or_off_scale_is_dropped():
    old = [("A1", date(2025, 2, 20), date(2024, 12, 31), 1_500_000_000.0, 1_400_000_000.0)]
    assert assemble("AWI", AWI_ANNUAL, old, [])["pro_forma"] is None
    thousands = [("A2", date(2026, 2, 24), date(2025, 12, 31), 1_628_500.0, 1_522_800.0)]
    assert assemble("AWI", AWI_ANNUAL, thousands, [])["pro_forma"] is None


def _organic(filed, end, ptype, pct, acc="R1"):
    return (acc, filed, end, ptype, pct, f"organic revenue increased {pct}%", "https://sec.gov/x")


def test_the_newest_stated_organic_figure_is_served_as_a_fraction():
    org = [_organic(date(2026, 7, 29), date(2026, 6, 30), "quarterly", 3.0, "R2"),
           _organic(date(2026, 4, 28), date(2026, 3, 31), "quarterly", 5.0, "R1")]
    got = assemble("AWI", AWI_ANNUAL, [], org)["stated_organic"]
    assert (got["growth"], got["value_pct"], got["period_end"], got["accession"]) == \
        (pytest.approx(0.03), 3.0, "2026-06-30", "R2")


def test_a_fourth_quarter_release_prefers_its_full_year_figure():
    org = [_organic(date(2026, 2, 10), date(2025, 12, 31), "quarterly", 4.0),
           _organic(date(2026, 2, 10), date(2025, 12, 31), "annual", 6.0)]
    got = assemble("AWI", AWI_ANNUAL, [], org)["stated_organic"]
    assert (got["period_type"], got["value_pct"]) == ("annual", 6.0)


def test_an_organic_figure_older_than_a_year_before_the_fiscal_year_end_is_not_served():
    org = [_organic(date(2023, 2, 10), date(2022, 12, 31), "annual", 6.0)]
    assert assemble("AWI", AWI_ANNUAL, [], org)["stated_organic"] is None


def test_no_revenue_no_breakdown():
    b = assemble("X", [], [], [])
    assert b["symbol"] == "X" and b["fy_end"] is None and b["reported_growth"] is None


# ── The route ────────────────────────────────────────────────────────────────

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from src.api import auth, deps, keys  # noqa: E402
from src.api.main import app  # noqa: E402


class _Res:
    def __init__(self, rows):
        self.result_rows = rows


class _FakeCH:
    """Answers each query by the table it reads."""

    def __init__(self, by_table):
        self.by_table, self.calls = by_table, []

    def query(self, sql, parameters=None):
        self.calls.append((sql, parameters or {}))
        for table, rows in self.by_table.items():
            if f"FROM {table}" in sql:
                return _Res(rows)
        return _Res([])


@pytest.fixture
def ch():
    fake = _FakeCH({"financials_std": VIAV_ANNUAL, "proforma_revenue": [], "organic_growth_stated": []})
    app.dependency_overrides[deps.get_client] = lambda: fake
    yield fake
    app.dependency_overrides.pop(deps.get_client, None)


def _key(plan: str) -> dict:
    key, h = auth.mint_key()
    keys.store(h, plan, f"{plan}@example.com")
    return {"X-API-Key": key}


def test_the_route_serves_the_breakdown_to_every_plan(ch):
    r = TestClient(app).get("/v1/growth-breakdown/viav", headers=_key("pro"))
    assert r.status_code == 200
    body = r.json()
    assert body["symbol"] == "VIAV" and body["fy_end"] == "2026-06-27"
    assert body["acquisition_intensity"] == pytest.approx(0.3683, abs=1e-4)
    # The pro forma lookup is by the CIK the revenue rows carry.
    pf_call = next(p for s, p in ch.calls if "FROM proforma_revenue" in s)
    assert pf_call["cik"] == 912093


def test_the_new_tables_are_unrestricted():
    from src.api import inventory
    assert inventory._licence_for("proforma_revenue") is None
    assert inventory._licence_for("organic_growth_stated") is None


# ── Fix round 1 ──────────────────────────────────────────────────────────────

def test_a_stale_annual_series_is_not_served():
    old = [("revenue", date(2016, 12, 31), 100.0, 1), ("revenue", date(2017, 12, 31), 120.0, 1)]
    b = assemble("SAP", old, [], [], today=TODAY)
    assert b["fy_end"] is None and b["reported_growth"] is None and b["revenue"] is None


def test_an_annual_series_ending_twelve_months_ago_still_serves():
    annual = [("revenue", date(2024, 10, 18), 100.0, 1), ("revenue", date(2025, 10, 18), 120.0, 1)]
    b = assemble("X", annual, [], [], today=TODAY)
    assert b["fy_end"] == "2025-10-18" and b["reported_growth"] == pytest.approx(0.2)


def test_the_cik_of_the_latest_revenue_row_drives_the_pro_forma_lookup():
    annual = [("revenue", date(2024, 12, 31), 100.0, 111), ("revenue", date(2025, 12, 31), 110.0, 222),
              ("acquisitions", date(2025, 12, 31), 5.0, 333)]
    fake = _FakeCH({"financials_std": annual})
    app.dependency_overrides[deps.get_client] = lambda: fake
    try:
        TestClient(app).get("/v1/growth-breakdown/x", headers=_key("pro"))
    finally:
        app.dependency_overrides.pop(deps.get_client, None)
    assert next(p for s, p in fake.calls if "FROM proforma_revenue" in s)["cik"] == 222


class _MissingTablesCH(_FakeCH):
    def query(self, sql, parameters=None):
        if "FROM proforma_revenue" in sql or "FROM organic_growth_stated" in sql:
            raise RuntimeError("UNKNOWN_TABLE")
        return super().query(sql, parameters)


def test_missing_new_tables_do_not_lose_the_revenue_lines():
    fake = _MissingTablesCH({"financials_std": VIAV_ANNUAL})
    app.dependency_overrides[deps.get_client] = lambda: fake
    try:
        r = TestClient(app).get("/v1/growth-breakdown/viav", headers=_key("pro"))
    finally:
        app.dependency_overrides.pop(deps.get_client, None)
    assert r.status_code == 200
    b = r.json()
    assert b["revenue"] == 1_518_300_000.0 and b["acquisitions"] == 399_300_000.0
    assert b["pro_forma"] is None and b["stated_organic"] is None


def test_a_release_describing_the_prior_year_s_fourth_quarter_is_not_served():
    # Filed within a year of the fiscal year end, but the period is the prior year's.
    org = [_organic(date(2025, 2, 10), date(2024, 12, 31), "quarterly", 4.0),
           _organic(date(2025, 2, 10), date(2024, 12, 31), "annual", 6.0)]
    assert assemble("AWI", AWI_ANNUAL, [], org)["stated_organic"] is None


def test_a_release_inside_the_fiscal_year_is_served():
    org = [_organic(date(2025, 4, 28), date(2025, 3, 31), "quarterly", 5.0),
           _organic(date(2025, 2, 10), date(2024, 12, 31), "annual", 6.0)]
    got = assemble("AWI", AWI_ANNUAL, [], org)["stated_organic"]
    assert (got["period_end"], got["value_pct"]) == ("2025-03-31", 5.0)


def test_without_a_prior_year_the_period_must_end_inside_the_last_365_days():
    annual = [("revenue", date(2025, 12, 31), 1_600_000_000.0, 7431)]
    stale = [_organic(date(2025, 2, 10), date(2024, 12, 31), "annual", 6.0)]
    assert assemble("AWI", annual, [], stale)["stated_organic"] is None
    inside = [_organic(date(2025, 7, 28), date(2025, 6, 30), "quarterly", 3.0)]
    assert assemble("AWI", annual, [], inside)["stated_organic"]["value_pct"] == 3.0
