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


NOW = datetime(2026, 11, 3, 23, 0)


def test_new_or_revised_writes_only_changes():
    stored = {("cpi", date(2026, 9, 1)): 331.2}
    fetched = [ms.Obs("cpi", date(2026, 9, 1), 331.2, NOW, False),
               ms.Obs("cpi", date(2026, 8, 1), 330.0, NOW, False),
               ms.Obs("unrate", date(2026, 9, 1), 4.3, NOW, False)]
    assert [(o.series_id, o.period) for o in ms.new_or_revised(stored, fetched)] == \
        [("cpi", date(2026, 8, 1)), ("unrate", date(2026, 9, 1))]
    fetched[0] = ms.Obs("cpi", date(2026, 9, 1), 331.4, NOW, False)
    assert ("cpi", date(2026, 9, 1)) in {(o.series_id, o.period) for o in ms.new_or_revised(stored, fetched)}


def test_a_new_period_seen_by_a_poll_is_dated_by_the_poll():
    o = ms.Obs("retail_sales", date(2026, 9, 1), 741877.0, datetime(2026, 10, 15, 12, 30), False)
    (d,) = ms.dated_by_poll([o], stored={("retail_sales", date(2026, 8, 1)): 735102.0}, now=NOW)
    assert d.released_at == NOW and d.vintage_known
    # a revision of a month already stored keeps an unknown vintage
    (r,) = ms.dated_by_poll([o], stored={("retail_sales", date(2026, 9, 1)): 740000.0}, now=NOW)
    assert r.released_at == NOW and not r.vintage_known


def test_macro_jobs_are_scheduled_wired_and_watched():
    from src.api.health import SLA_MINUTES
    from src.runtime import default_runners
    from src.scheduler import JOBS, WEEKDAYS
    assert (JOBS["ingest:treasury-curve"].hour, JOBS["ingest:treasury-curve"].minute,
            JOBS["ingest:treasury-curve"].weekdays) == (22, 30, WEEKDAYS)
    assert (JOBS["ingest:h15"].hour, JOBS["ingest:h15"].minute) == (22, 40)
    assert (JOBS["ingest:census"].hour, JOBS["ingest:census"].minute, JOBS["ingest:census"].weekdays) == (14, 0, None)
    assert JOBS["ingest:claims"].weekdays == frozenset({3}) and JOBS["ingest:claims"].hour == 14
    assert (JOBS["ingest:macro-catchup"].hour, JOBS["ingest:macro-catchup"].minute) == (23, 0)
    assert SLA_MINUTES["ingest:treasury-curve"] == 96 * 60 and SLA_MINUTES["ingest:claims"] == 9 * 24 * 60
    runners = default_runners(ch_client=object())
    for job in ("ingest:treasury-curve", "ingest:h15", "ingest:census", "ingest:claims", "ingest:macro-catchup"):
        assert job in runners


def test_run_treasury_reads_the_previous_month_early_in_a_month():
    asked = []

    def fetch(url, params=None, json=None):
        asked.append((params["data"], params["field_tdr_date_value_month"]))
        return FIX("treasury_par_202610.xml") if "real" not in params["data"] else FIX("treasury_real_202610.xml")

    ch = _MemCH()
    n = ms.run_treasury(ch, date(2026, 11, 2), fetch=fetch)
    assert ("daily_treasury_yield_curve", "202610") in asked and ("daily_treasury_yield_curve", "202611") in asked
    assert n == len({(o[0], o[1]) for o in ch.rows["macro_observations"]})
    assert ms.run_treasury(ch, date(2026, 11, 2), fetch=fetch) == 0     # nothing new the second time


class _MemCH:
    """Just enough ClickHouse for the runners: inserts kept, `stored_latest` answered from them."""

    def __init__(self):
        self.rows = {"macro_observations": [], "macro_series": []}

    def insert(self, table, data, column_names, settings=None):
        self.rows[table].extend(tuple(r) for r in data)

    def query(self, sql, parameters=None):
        import types
        latest = {}
        for sid, period, vintage, value, *_ in self.rows["macro_observations"]:
            if (sid, period) not in latest or vintage >= latest[(sid, period)][0]:
                latest[(sid, period)] = (vintage, value)
        return types.SimpleNamespace(result_rows=[(s, p, v) for (s, p), (_, v) in latest.items()])


# --- final review fixes -------------------------------------------------------------

def test_a_poll_on_a_series_with_no_history_never_claims_a_known_vintage():
    # Before the backfill: the first poll must not stamp months as "released today, known".
    o = ms.Obs("retail_sales", date(2026, 6, 1), 700000.0, datetime(2026, 7, 16, 12, 30), False)
    (d,) = ms.dated_by_poll([o], stored={}, now=NOW)
    assert not d.vintage_known and d.released_at == ms.estimated_release("retail_sales", date(2026, 6, 1))
    # With history, only a period newer than the latest stored one is a fresh release.
    stored = {("retail_sales", date(2026, 8, 1)): 735102.0}
    new = ms.Obs("retail_sales", date(2026, 9, 1), 741877.0, NOW, False)
    old = ms.Obs("retail_sales", date(2026, 5, 1), 690000.0, NOW, False)
    got = {x.period: x for x in ms.dated_by_poll([new, old], stored=stored, now=NOW)}
    assert got[date(2026, 9, 1)].vintage_known and got[date(2026, 9, 1)].released_at == NOW
    assert not got[date(2026, 5, 1)].vintage_known


def test_the_release_path_writes_its_own_period_and_revisions_only():
    at = datetime(2026, 10, 15, 12, 30)
    obs = [ms.Obs("cpi", date(2026, 9, 1), 331.2, at, True),
           ms.Obs("cpi", date(2026, 8, 1), 330.0, at, True),     # stored at 330.0: unchanged
           ms.Obs("cpi", date(2026, 7, 1), 329.5, at, True),     # stored at 329.4: revised
           ms.Obs("cpi", date(2025, 3, 1), 320.0, at, True)]     # never stored: the backfill's job
    stored = {("cpi", date(2026, 8, 1)): 330.0, ("cpi", date(2026, 7, 1)): 329.4}
    got = {(o.period, o.vintage_known) for o in ms.release_observations(obs, ref=date(2026, 9, 1), stored=stored)}
    assert got == {(date(2026, 9, 1), True), (date(2026, 7, 1), False)}


def test_catchup_leaves_series_without_history_to_the_backfill():
    obs = [ms.Obs("cpi", date(2026, 9, 1), 331.2, NOW, False), ms.Obs("unrate", date(2026, 9, 1), 4.3, NOW, False)]
    stored = {("cpi", date(2026, 8, 1)): 330.0}
    assert [(o.series_id, o.period) for o in ms.catchup_observations(obs, stored)] == [("cpi", date(2026, 9, 1))]


def test_keyless_bls_backfill_asks_for_ten_years_at_a_time(monkeypatch):
    monkeypatch.delenv("BLS_API_KEY", raising=False)
    assert ms.bls_chunks(2014, 2026) == [(2014, 2023), (2024, 2026)]
    monkeypatch.setenv("BLS_API_KEY", "k")
    assert ms.bls_chunks(2014, 2026) == [(2014, 2026)]


def test_a_shortened_bls_answer_is_an_error():
    import pytest
    with pytest.raises(RuntimeError):
        ms.check_bls({"status": "REQUEST_NOT_PROCESSED", "message": ["too many years"], "Results": {}})
    with pytest.raises(RuntimeError):
        ms.check_bls({"status": "REQUEST_SUCCEEDED",
                      "message": ["Year range has been reduced to the system-allowed limit of 10 years."],
                      "Results": {"series": []}})
    ms.check_bls({"status": "REQUEST_SUCCEEDED", "message": [], "Results": {"series": []}})


def test_backfill_loads_treasury_from_its_first_years():
    asked = []

    def fetch(url, params=None, json=None):
        if url == ms.TREASURY_XML:
            asked.append((params["data"], params["field_tdr_date_value"]))
            return "<feed></feed>"
        raise RuntimeError("other sources are not under test")

    ch = _MemCH()
    try:
        ms.backfill(ch, date(2014, 1, 1), fetch=fetch, fetch_bytes=lambda u: b"", today=date(2014, 6, 1))
    except RuntimeError:
        pass
    years = {(d, int(y)) for d, y in asked}
    assert ("daily_treasury_yield_curve", 1990) in years and ("daily_treasury_real_yield_curve", 2003) in years
    assert ("daily_treasury_real_yield_curve", 2002) not in years


def test_ar539_holds_back_a_week_still_missing_states():
    """The week of 7 November 2026 stood for eight days as 4,557, from the few
    states in the file."""
    full = "".join(f"{s},2026-10-31,100\n{s},2026-11-07,110\n" for s in ("AL", "AK", "AZ"))
    text = "st,rptdate,c3\n" + full + "AL,2026-11-14,5\n"
    assert [(o.period, o.value) for o in ms.parse_ar539(text, date(2026, 11, 1))] == [(date(2026, 11, 7), 330.0)]
    whole = text + "AK,2026-11-14,6\nAZ,2026-11-14,7\n"
    assert ms.parse_ar539(whole, date(2026, 11, 14))[0].value == 18.0


def test_a_monday_run_fills_fed_funds_days_the_page_no_longer_holds(monkeypatch):
    old = ms.Obs("effr", date(2026, 11, 24), 3.88, datetime(2026, 11, 25, 14), True)
    monkeypatch.setattr(ms, "fetch_effr_recent", lambda fetch: [])
    monkeypatch.setattr(ms, "fetch_effr_history", lambda since, get: [old])
    ch = _MemCH()
    assert ms.run_h15(ch, date(2026, 12, 29)) == 0       # a Tuesday
    assert ms.run_h15(ch, date(2026, 12, 28)) == 1
