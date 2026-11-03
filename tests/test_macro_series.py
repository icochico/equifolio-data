"""Macro series (spec 2026-11-03): catalog, the vintage rule, and each source's parser."""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

from src.ingest import macro_series as ms

FIXTURES = Path(__file__).parent / "fixtures" / "macro"


def FIX(name: str) -> str:
    return (FIXTURES / name).read_text()


def test_series_ids_are_unique_and_cover_the_spec():
    ids = set(ms.SERIES)
    for i in ("ust_par_1m", "ust_par_3m", "ust_par_10y", "ust_par_30y", "ust_real_10y", "effr",
              "fomc_target_lo", "fomc_target_hi", "cpi", "cpi_core", "cpi_nsa", "unrate", "payrolls",
              "ppi_fd", "jolts_openings", "gdp_real_saar", "gdp_nominal", "pce_price",
              "pce_core_price", "retail_sales", "housing_starts", "claims_initial"):
        assert i in ids
    assert len([i for i in ids if i.startswith("ust_par_")]) == 14
    assert {i for i in ids if i.startswith("ust_real_")} == \
        {f"ust_real_{m}" for m in ("5y", "7y", "10y", "20y", "30y")}
    assert all(s.id == k for k, s in ms.SERIES.items())


def test_pick_vintage_before_and_after_a_revision():
    rows = [(date(2026, 9, 1), date(2026, 10, 15), 3.0), (date(2026, 9, 1), date(2026, 11, 14), 3.1)]
    assert ms.pick_vintage(rows, date(2026, 11, 1)) == {date(2026, 9, 1): 3.0}
    assert ms.pick_vintage(rows, None) == {date(2026, 9, 1): 3.1}
    assert ms.pick_vintage(rows, date(2026, 10, 1)) == {}


def test_vintage_is_the_eastern_date():
    o = ms.Obs("cpi", date(2026, 9, 1), 3.0, datetime(2026, 10, 16, 2, 0), True)
    assert o.vintage == date(2026, 10, 15)


def test_estimated_release_for_a_monthly_series():
    # CPI lag 13 days after month end, 08:30 ET (EDT, UTC-4) -> 12:30 UTC
    assert ms.estimated_release("cpi", date(2026, 9, 1)) == datetime(2026, 10, 13, 12, 30)


def test_estimated_release_for_a_quarter_counts_from_quarter_end():
    # GDP lag 28 days after 2026-09-30, 08:30 EDT
    assert ms.estimated_release("gdp_real_saar", date(2026, 7, 1)) == datetime(2026, 10, 28, 12, 30)


def test_catalog_rows_carry_a_credit_per_series():
    rows = ms.catalog_rows()
    assert len(rows) == len(ms.SERIES)
    assert all(r[-1] for r in rows)


BLANK_DAY = date(2026, 10, 16)   # its BC_1_5MONTH is emptied (m:null) in the fixture


def test_treasury_par_parses_every_maturity_and_skips_blanks():
    obs = ms.parse_treasury(FIX("treasury_par_202610.xml"), real=False)
    last = {o.series_id: o.value for o in obs if o.period == date(2026, 10, 30)}
    assert last["ust_par_10y"] == 4.94 and last["ust_par_3m"] == 4.16 and last["ust_par_30y"] == 5.31
    assert len(last) == 14
    blank_day = [o for o in obs if o.period == BLANK_DAY]
    assert "ust_par_1_5m" not in {o.series_id for o in blank_day} and len(blank_day) == 13
    assert all(o.vintage_known and o.released_at.hour == 22 for o in obs)  # 18:00 EDT


def test_treasury_real_parses_the_10_year():
    obs = ms.parse_treasury(FIX("treasury_real_202610.xml"), real=True)
    assert {o.series_id for o in obs} == {f"ust_real_{m}" for m in ("5y", "7y", "10y", "20y", "30y")}
    assert len({o.period for o in obs}) == 3


def test_treasury_month_fetch_asks_for_that_month():
    seen = {}

    def fetch(url, params=None, json=None):
        seen.update(url=url, params=params)
        return FIX("treasury_par_202610.xml")

    assert ms.fetch_treasury_month("202610", real=False, fetch=fetch)
    assert seen["url"] == ms.TREASURY_XML
    assert seen["params"] == {"data": "daily_treasury_yield_curve", "field_tdr_date_value_month": "202610"}


def test_h15_release_page_reads_fed_funds_and_skips_no_data():
    obs = ms.parse_h15_release(FIX("h15_release.html"))
    assert [(o.period, o.value) for o in obs] == [
        (date(2026, 10, 27), 3.88), (date(2026, 10, 28), 3.88),
        (date(2026, 10, 30), 3.88), (date(2026, 11, 2), 3.88)]
    assert all(o.series_id == "effr" and o.vintage_known for o in obs)


def test_h15_sdmx_takes_the_daily_series_and_skips_no_data():
    obs = ms.parse_h15_sdmx(FIX("h15_effr.xml"), "RIFSPFF_N.B")
    assert [o.period for o in obs] == [date(1954, 7, 1), date(2026, 10, 30), date(2026, 11, 2)]
    assert obs[-1].value == 3.88 and all(o.series_id == "effr" for o in obs)


def test_bls_payload_to_observations_skips_dashes():
    payload = {"Results": {"series": [{"seriesID": "CUSR0000SA0", "data": [
        {"year": "2026", "period": "M09", "value": "331.2"},
        {"year": "2026", "period": "M08", "value": "-"}]}]}}
    obs = ms.obs_from_bls(payload, datetime(2026, 10, 15, 12, 30), True)
    assert [(o.series_id, o.period, o.value) for o in obs] == [("cpi", date(2026, 9, 1), 331.2)]


def test_bea_values_with_commas_and_quarters():
    payload = {"BEAAPI": {"Results": {"Data": [
        {"LineNumber": "1", "TimePeriod": "2026Q3", "DataValue": "31,456.7"}]}}}
    obs = ms.obs_from_bea("gdp_nominal", payload, datetime(2026, 10, 29, 12, 30), True)
    assert obs[0].series_id == "gdp_nominal" and obs[0].period == date(2026, 7, 1) and obs[0].value == 31456.7


def test_bea_pce_months_map_both_lines():
    payload = {"BEAAPI": {"Results": {"Data": [
        {"LineNumber": "1", "TimePeriod": "2026M09", "DataValue": "127.5"},
        {"LineNumber": "25", "TimePeriod": "2026M09", "DataValue": "126.1"}]}}}
    obs = ms.obs_from_bea("pce", payload, datetime(2026, 10, 29, 12, 30), True)
    assert {(o.series_id, o.period) for o in obs} == {("pce_price", date(2026, 9, 1)),
                                                     ("pce_core_price", date(2026, 9, 1))}


def test_released_fomc_statement_gives_the_target_range():
    from src.news.items import Item
    it = Item(id="x", kind="macro", symbols=[], occurred_at=datetime(2026, 10, 28, 18, 0), title="",
              summary="", source="fed", links=[], importance=4, author="template",
              meta={"status": "released", "release": "fomc_statement", "period": "2026-10-28",
                    "figures": {"low": 3.75, "high": 4.0}})
    obs = ms.obs_from_released_item(it, payload=None)
    assert {(o.series_id, o.period, o.value) for o in obs} == {
        ("fomc_target_lo", date(2026, 10, 28), 3.75), ("fomc_target_hi", date(2026, 10, 28), 4.0)}


def test_census_keeps_the_seasonally_adjusted_total():
    import json
    obs = ms.parse_census(json.loads(FIX("census_marts.json")), "retail_sales")
    assert [(o.period, o.value) for o in obs] == [(date(2026, 8, 1), 735102.0), (date(2026, 9, 1), 741877.0)]
    starts = ms.parse_census(json.loads(FIX("census_resconst.json")), "housing_starts")
    assert [(o.period, o.value) for o in starts] == [(date(2026, 8, 1), 1302.0), (date(2026, 9, 1), 1311.0)]


def test_census_without_key_returns_nothing(monkeypatch):
    monkeypatch.delenv("CENSUS_API_KEY", raising=False)
    assert ms.fetch_census("retail_sales", date(2026, 1, 1), fetch=lambda *a, **k: 1 / 0) == []


def test_ar539_sums_states_per_week():
    obs = ms.parse_ar539(FIX("ar539.csv"), date(2000, 1, 1))
    assert all(o.series_id == "claims_initial" for o in obs)
    assert [(o.period, o.value) for o in obs][0] == (date(2026, 10, 17), 51056.0)
    assert [o.period for o in obs] == [date(2026, 10, 17), date(2026, 10, 24)]
    assert ms.parse_ar539(FIX("ar539.csv"), date(2026, 10, 20))[0].period == date(2026, 10, 24)
