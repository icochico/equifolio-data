"""Macro releases: calendar and released items from BLS, BEA, the Fed and Treasury.

Fixtures under tests/fixtures/news/macro are real agency responses (see the
task ledger), except the two BEA files, which are hand-built in BEA's documented
response shape. Nothing here touches the network.
"""
from __future__ import annotations

import json
import logging
import re
import types
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from src.news import items, macro

FIX = Path(__file__).parent / "fixtures" / "news" / "macro"


def _text(name):
    return (FIX / name).read_text()


def _json(name):
    return json.loads(_text(name))


def _sched(key, period, *, at=datetime(2026, 10, 14, 12, 30), source=None, **meta):
    rel = macro.RELEASES[key]
    return items.Item(
        id=items.item_id(source or rel.source, f"{key}:{period}"), kind="macro", symbols=[],
        occurred_at=at, title=f"{rel.name} scheduled", summary="", source=source or rel.source,
        links=[items.Link("https://www.bls.gov/", "bls.gov")], importance=3, author="template",
        meta={"status": "scheduled", "release": key, "period": period, **meta})


# --- parsers ---------------------------------------------------------------

def test_cpi_title_from_bls_payload():
    it = macro.parse_cpi(_json("bls_cpi.json"), _sched("cpi", "2026-09", ref="2026-09"))
    assert it.title == "CPI +0.6% m/m, 3.7% y/y in September (prior +0.4% m/m)"
    assert it.meta["status"] == "released" and it.author == "template" and it.source == "bls"
    assert it.kind == "macro" and it.symbols == []
    assert it.meta["figures"]["mm"] == 0.6 and it.meta["figures"]["yy"] == 3.7
    assert it.id == items.item_id("bls", "cpi:2026-09")


def test_cpi_yy_uses_the_not_seasonally_adjusted_index():
    payload = _json("bls_cpi.json")
    assert macro.CPI_NSA == "CUUR0000SA0"
    assert macro.RELEASES["cpi"].series == ("CUSR0000SA0", "CUSR0000SA0L1E")
    nsa = next(s for s in payload["Results"]["series"] if s["seriesID"] == "CUUR0000SA0")
    for d in nsa["data"]:
        if (d["year"], d["period"]) == ("2026", "M09"):
            d["value"] = "340.000"                      # 340.0 / 324.8 = +4.7% y/y
    it = macro.parse_cpi(payload, _sched("cpi", "2026-09", ref="2026-09"))
    assert it.title == "CPI +0.6% m/m, 4.7% y/y in September (prior +0.4% m/m)"
    payload["Results"]["series"] = [s for s in payload["Results"]["series"] if s is not nsa]
    assert macro.parse_cpi(payload, _sched("cpi", "2026-09", ref="2026-09")) is None


def test_period_not_out_yet_returns_none():
    # the CPI payload with its latest month (September) taken out: latest is August
    payload = _json("bls_cpi.json")
    for s in payload["Results"]["series"]:
        s["data"] = [d for d in s["data"] if not (d["year"] == "2026" and d["period"] == "M09")]
    assert macro.parse_cpi(payload, _sched("cpi", "2026-09", ref="2026-09")) is None
    # JOLTS for September is not in the real payload either (its latest month is August)
    assert macro.parse_jolts(_json("bls_jolts.json"), _sched("jolts", "2026-09", ref="2026-09")) is None


def test_payrolls_ppi_and_jolts_titles():
    p = macro.parse_payrolls(_json("bls_payrolls.json"), _sched("payrolls", "2026-09", ref="2026-09"))
    assert p.title == "Payrolls +29k in September, unemployment 4.2% (prior +133k)"
    q = macro.parse_ppi(_json("bls_ppi.json"), _sched("ppi", "2026-09", ref="2026-09"))
    assert q.title == "PPI final demand +1.3% m/m in September (prior +0.5%)"
    j = macro.parse_jolts(_json("bls_jolts.json"), _sched("jolts", "2026-08", ref="2026-08"))
    assert j.title == "Job openings 7.08M in August (prior 7.34M)"
    assert j.meta["figures"] == {"openings": 7.08, "prior": 7.34}


def test_gdp_and_pce_titles_from_bea_payloads():
    g = macro.parse_gdp(_json("bea_gdp.json"),
                        _sched("gdp", "2026Q2:third", at=datetime(2026, 9, 25, 12, 30),
                               ref="2026Q2", estimate="third"))
    assert g.title == "Real GDP +3.0% annualized in Q2 2026, third estimate (prior +1.6%)"
    assert g.source == "bea" and g.meta["status"] == "released"
    assert macro.parse_gdp(_json("bea_gdp.json"),
                           _sched("gdp", "2026Q3:advance", ref="2026Q3", estimate="advance")) is None
    p = macro.parse_pce(_json("bea_pce.json"),
                        _sched("pce", "2026-09", at=datetime(2026, 10, 29, 12, 30), ref="2026-09"))
    assert p.title == "PCE prices +0.2% m/m, core +0.2% m/m in September"
    assert macro.parse_pce(_json("bea_pce.json"),
                           _sched("pce", "2026-10", at=datetime(2026, 11, 25, 13, 30), ref="2026-10")) is None


def test_bea_payload_older_than_the_release_is_not_yet_the_release():
    # a second estimate revises a quarter that already has a value: the data's
    # production time tells the old vintage from the new
    g = _sched("gdp", "2026Q2:third", at=datetime(2026, 9, 25, 12, 30), ref="2026Q2", estimate="third")
    stale = _json("bea_gdp.json")
    stale["BEAAPI"]["Results"]["UTCProductionTime"] = "2026-09-24T21:00:00.000"
    assert macro.parse_gdp(stale, g) is None


def test_bea_vintage_gate_is_midnight_eastern_of_the_release_day():
    g = _sched("gdp", "2026Q2:third", at=datetime(2026, 9, 25, 12, 30), ref="2026Q2", estimate="third")
    early = _json("bea_gdp.json")
    early["BEAAPI"]["Results"]["UTCProductionTime"] = "2026-09-25T11:45:00.000"   # 07:45 EDT, release day
    assert macro.parse_gdp(early, g) is not None
    prev = _json("bea_gdp.json")
    prev["BEAAPI"]["Results"]["UTCProductionTime"] = "2026-09-25T03:59:00.000"    # 23:59 EDT the day before
    assert macro.parse_gdp(prev, g) is None
    edge = _json("bea_gdp.json")
    edge["BEAAPI"]["Results"]["UTCProductionTime"] = "2026-09-25T04:00:00.000"    # 00:00 EDT
    assert macro.parse_gdp(edge, g) is not None


def test_bea_items_carry_bea_source():
    p = macro.parse_pce(_json("bea_pce.json"),
                        _sched("pce", "2026-09", at=datetime(2026, 10, 29, 12, 30), ref="2026-09"))
    assert p.source == "bea"
    credit = items.credits_for([p])
    assert len(credit) == 1 and "not endorsed or certified by BEA" in credit[0]


def _fomc(period="2026-09-16"):
    return _sched("fomc_statement", period, at=datetime(2026, 9, 16, 18, 0))


def test_fomc_raise_parsed_from_statement_text_with_fractions():
    it = macro.parse_fomc_statement(_text("fomc_statement_raise.htm"), _fomc())
    assert it.title == "FOMC raises target range to 3.75–4.00%"
    assert it.source == "fed" and it.meta["figures"] == {"low": 3.75, "high": 4.0}


def test_fomc_cut_parsed_from_statement_text():
    text = _text("fomc_statement_raise.htm").replace("raise", "lower")
    it = macro.parse_fomc_statement(text, _fomc())
    assert it.title == "FOMC cuts target range to 3.75–4.00%"


def test_fomc_hold_uses_at():
    it = macro.parse_fomc_statement(_text("fomc_statement_hold.htm"), _fomc("2026-07-29"))
    assert it.title == "FOMC holds target range at 3.50–3.75%"


def test_fomc_unparseable_statement_falls_back():
    it = macro.parse_fomc_statement("<p>The Committee met today and discussed matters.</p>", _fomc())
    assert it.title == "FOMC statement released" and it.meta["status"] == "released"
    assert it.meta.get("figures") in (None, {})


def test_fomc_minutes_released_when_the_fed_feed_lists_them():
    s = _sched("fomc_minutes", "2026-09-16", at=datetime(2026, 10, 7, 18, 0))
    it = macro.parse_fomc_minutes(_text("fed_monetary.xml"), s)
    assert it.title == "Minutes of the Sep 16 FOMC meeting released"
    assert it.source == "fed" and it.meta["status"] == "released"
    later = _sched("fomc_minutes", "2026-10-28", at=datetime(2026, 11, 18, 19, 0))
    assert macro.parse_fomc_minutes(_text("fed_monetary.xml"), later) is None


def test_auction_title_from_fiscaldata():
    s = _sched("auction", "91282CRN3:2026-09-23", at=datetime(2026, 9, 23, 17, 0),
               cusip="91282CRN3", auction_date="2026-09-23")
    it = macro.parse_auction(_json("treasury_auctions.json"), s)
    assert it.title == "5-Year Note auction: high yield 5.033%, bid-to-cover 2.21"
    assert it.source == "treasury"
    pending = _sched("auction", "91282CRR4:2026-10-22", cusip="91282CRR4", auction_date="2026-10-22")
    assert macro.parse_auction(_json("treasury_auctions.json"), pending) is None


# --- calendar --------------------------------------------------------------

def _fetch_for(**routes):
    calls = []

    def fetch(url, params=None, json=None):
        calls.append((url, params, json))
        for needle, val in routes.items():
            if needle in url:
                if isinstance(val, Exception):
                    raise val
                return val() if callable(val) else val
        raise AssertionError(f"unexpected fetch {url}")
    fetch.calls = calls
    return fetch


def _refresh_fetch():
    return _fetch_for(**{"bls.gov/schedule": _text("bls.ics"),
                         "bea.gov/news/schedule": _text("bea_schedule.htm"),
                         "fomccalendars": _text("fomc_calendar.htm"),
                         "upcoming_auctions": _json("treasury_upcoming.json")})


def test_calendar_from_bls_ics_is_utc(ch):
    n = macro.refresh_calendar(ch, date(2026, 10, 12), fetch=_refresh_fetch())
    assert n > 0
    got = {i.id: i for i in macro.calendar(ch, date(2026, 10, 12), date(2026, 11, 20))}
    cpi = got[items.item_id("bls", "cpi:2026-09")]
    assert cpi.occurred_at == datetime(2026, 10, 14, 12, 30)       # 08:30 EDT
    assert cpi.meta["status"] == "scheduled" and cpi.kind == "macro" and cpi.author == "template"
    nov = got[items.item_id("bls", "cpi:2026-10")]
    assert nov.occurred_at == datetime(2026, 11, 10, 13, 30)       # 08:30 EST
    jolts = got[items.item_id("bls", "jolts:2026-09")]             # released 3 Nov for September
    assert jolts.occurred_at == datetime(2026, 11, 3, 15, 0)
    assert items.item_id("bls", "payrolls:2026-10") in got and items.item_id("bls", "ppi:2026-09") in got


def test_calendar_window_is_45_days(ch):
    macro.refresh_calendar(ch, date(2026, 10, 12), fetch=_refresh_fetch())
    all_ = items.read_items(ch, kinds=("macro",), limit=500)
    assert all_ and max(i.occurred_at for i in all_) < datetime(2026, 11, 27)
    assert min(i.occurred_at for i in all_) >= datetime(2026, 10, 12)


def test_calendar_has_bea_fomc_and_auctions(ch):
    macro.refresh_calendar(ch, date(2026, 10, 12), fetch=_refresh_fetch())
    got = {i.id: i for i in items.read_items(ch, kinds=("macro",), limit=500)}
    gdp = got[items.item_id("bea", "gdp:2026Q3:advance")]
    assert gdp.occurred_at == datetime(2026, 10, 29, 12, 30) and gdp.meta["estimate"] == "advance"
    assert got[items.item_id("bea", "pce:2026-09")].occurred_at == datetime(2026, 10, 29, 12, 30)
    fomc = got[items.item_id("fed", "fomc_statement:2026-10-28")]
    assert fomc.occurred_at == datetime(2026, 10, 28, 18, 0)       # 14:00 EDT
    mins = got[items.item_id("fed", "fomc_minutes:2026-10-28")]
    assert mins.occurred_at == datetime(2026, 11, 18, 19, 0)       # three weeks later, 14:00 EST
    auction = [i for i in got.values() if i.meta.get("release") == "auction"]
    assert auction and all(a.source == "treasury" and a.meta["status"] == "scheduled" for a in auction)
    assert not any("Bill" in a.title for a in auction)
    assert {a.meta["auction_date"] for a in auction} >= {"2026-10-26", "2026-10-27"}


def test_refresh_calendar_is_idempotent_and_keeps_released_items(ch):
    macro.refresh_calendar(ch, date(2026, 10, 12), fetch=_refresh_fetch())
    cpi_id = items.item_id("bls", "cpi:2026-09")
    released = macro.parse_cpi(_json("bls_cpi.json"), next(
        i for i in items.read_items(ch, kinds=("macro",), limit=500) if i.id == cpi_id))
    items.write_items(ch, [released])
    macro.refresh_calendar(ch, date(2026, 10, 12), fetch=_refresh_fetch())
    rows = [i for i in items.read_items(ch, kinds=("macro",), limit=500) if i.id == cpi_id]
    assert len(rows) == 1 and rows[0].meta["status"] == "released"


def test_scheduled_and_released_share_an_id(ch):
    macro.refresh_calendar(ch, date(2026, 10, 12), fetch=_refresh_fetch())
    sched = next(i for i in items.read_items(ch, kinds=("macro",), limit=500)
                 if i.meta.get("release") == "cpi" and i.meta["period"] == "2026-09")
    rel = macro.parse_cpi(_json("bls_cpi.json"), sched)
    assert rel.id == sched.id == items.item_id("bls", "cpi:2026-09")
    items.write_items(ch, [rel])
    got = [i for i in items.read_items(ch, kinds=("macro",), limit=500) if i.id == sched.id]
    assert len(got) == 1 and got[0].meta["status"] == "released"


# --- run -------------------------------------------------------------------

NOW = datetime(2026, 10, 14, 12, 40)


def _seed(ch, *its):
    items.write_items(ch, list(its))


def test_run_releases_a_due_scheduled_item(ch):
    _seed(ch, _sched("cpi", "2026-09", ref="2026-09"))
    fetch = _fetch_for(**{"api.bls.gov": _json("bls_cpi.json")})
    assert macro.run(ch, NOW, fetch=fetch) == 1
    (it,) = items.read_items(ch, kinds=("macro",))
    assert it.meta["status"] == "released" and it.title.startswith("CPI +0.6%")
    url, params, body = fetch.calls[0]
    assert body["seriesid"] == ["CUSR0000SA0", "CUSR0000SA0L1E", "CUUR0000SA0"] and body["startyear"] == "2025"
    # a second run finds nothing scheduled
    assert macro.run(ch, NOW, fetch=fetch) == 0


def test_scheduled_release_that_never_arrives_stays_scheduled(ch):
    _seed(ch, _sched("jolts", "2026-09", at=datetime(2026, 10, 14, 14, 0), ref="2026-09"))
    fetch = _fetch_for(**{"api.bls.gov": _json("bls_jolts.json")})   # latest is August, every time
    assert macro.run(ch, datetime(2026, 10, 14, 14, 10), fetch=fetch) == 0
    (it,) = items.read_items(ch, kinds=("macro",))
    assert it.meta["status"] == "scheduled" and "figures" not in it.meta
    assert macro.run(ch, datetime(2026, 10, 14, 14, 15), fetch=fetch) == 0
    assert len(fetch.calls) == 2                                      # retried on the next tick


def test_run_ignores_items_not_due_or_past_the_window(ch):
    _seed(ch, _sched("cpi", "2026-09", at=datetime(2026, 10, 14, 12, 30), ref="2026-09"),
          _sched("cpi", "2026-10", at=datetime(2026, 11, 10, 13, 30), ref="2026-10"))
    fetch = _fetch_for(**{"api.bls.gov": _json("bls_cpi.json")})
    assert macro.run(ch, datetime(2026, 10, 14, 12, 29), fetch=fetch) == 0       # not yet due
    assert macro.run(ch, datetime(2026, 10, 14, 18, 31), fetch=fetch) == 0       # 6h01 after
    assert fetch.calls == []


def test_one_failing_source_does_not_stop_the_run(ch):
    _seed(ch, _sched("fomc_statement", "2026-10-14", at=datetime(2026, 10, 14, 12, 30)),
          _sched("cpi", "2026-09", ref="2026-09"))

    def fetch(url, params=None, json=None):
        if "federalreserve" in url:
            raise RuntimeError("boom")
        return _json("bls_cpi.json")
    assert macro.run(ch, NOW, fetch=fetch) == 1


def test_bls_key_selects_v2(ch, monkeypatch):
    monkeypatch.setenv("BLS_API_KEY", "k")
    _seed(ch, _sched("cpi", "2026-09", ref="2026-09"))
    fetch = _fetch_for(**{"api.bls.gov": _json("bls_cpi.json")})
    macro.run(ch, NOW, fetch=fetch)
    url, params, body = fetch.calls[0]
    assert "/v2/" in url and body["registrationkey"] == "k"
    monkeypatch.delenv("BLS_API_KEY")
    _seed(ch, _sched("ppi", "2026-09", ref="2026-09"))
    fetch2 = _fetch_for(**{"api.bls.gov": _json("bls_ppi.json")})
    macro.run(ch, NOW, fetch=fetch2)
    assert "/v1/" in fetch2.calls[0][0] and "registrationkey" not in fetch2.calls[0][2]


def test_missing_bea_key_keeps_bea_releases_scheduled_and_logs_once_per_process(ch, monkeypatch, caplog):
    monkeypatch.delenv("BEA_API_KEY", raising=False)
    monkeypatch.setattr(macro, "_BEA_KEY_WARNED", False)
    at = datetime(2026, 10, 29, 12, 30)
    _seed(ch, _sched("gdp", "2026Q3:advance", at=at, ref="2026Q3", estimate="advance"),
          _sched("pce", "2026-09", at=at, ref="2026-09"))
    fetch = _fetch_for()
    with caplog.at_level(logging.INFO, logger="src.news.macro"):
        assert macro.run(ch, at + timedelta(minutes=10), fetch=fetch) == 0
        assert macro.run(ch, at + timedelta(minutes=15), fetch=fetch) == 0
    assert fetch.calls == []
    assert sum("BEA_API_KEY" in r.getMessage() for r in caplog.records) == 1
    assert all(i.meta["status"] == "scheduled" for i in items.read_items(ch, kinds=("macro",)))


def test_bea_release_with_key(ch, monkeypatch):
    monkeypatch.setenv("BEA_API_KEY", "secret")
    at = datetime(2026, 10, 29, 12, 30)
    _seed(ch, _sched("pce", "2026-09", at=at, ref="2026-09"))
    fetch = _fetch_for(**{"apps.bea.gov": _json("bea_pce.json")})
    assert macro.run(ch, at + timedelta(minutes=10), fetch=fetch) == 1
    url, params, _ = fetch.calls[0]
    assert params["TableName"] == "T20804" and params["UserID"] == "secret"
    (it,) = items.read_items(ch, kinds=("macro",))
    assert it.title.startswith("PCE prices +0.2%")


def test_fomc_statement_and_auction_runs(ch):
    _seed(ch, _sched("fomc_statement", "2026-09-16", at=datetime(2026, 9, 16, 18, 0)),
          _sched("auction", "91282CRN3:2026-09-23", at=datetime(2026, 9, 23, 17, 0),
                 cusip="91282CRN3", auction_date="2026-09-23"))
    fetch = _fetch_for(**{"pressreleases/monetary20260916a": _text("fomc_statement_raise.htm"),
                          "auctions_query": _json("treasury_auctions.json")})
    assert macro.run(ch, datetime(2026, 9, 23, 18, 0), fetch=fetch) == 1   # FOMC is past the 6h window
    assert macro.run(ch, datetime(2026, 9, 16, 18, 5), fetch=fetch) == 1
    titles = {i.title for i in items.read_items(ch, kinds=("macro",))}
    assert titles == {"5-Year Note auction: high yield 5.033%, bid-to-cover 2.21",
                      "FOMC raises target range to 3.75–4.00%"}


def test_release_table_matches_the_brief():
    assert set(macro.RELEASES) == {"cpi", "payrolls", "ppi", "jolts", "gdp", "pce",
                                   "fomc_statement", "fomc_minutes", "auction"}
    assert macro.RELEASES["cpi"].series == ("CUSR0000SA0", "CUSR0000SA0L1E")
    assert macro.RELEASES["payrolls"].series == ("CES0000000001", "LNS14000000")
    assert macro.RELEASES["ppi"].series == ("WPSFD4",)
    assert macro.RELEASES["jolts"].series == ("JTS000000000000000JOL",)
    assert {k: macro.RELEASES[k].source for k in macro.RELEASES} == {
        "cpi": "bls", "payrolls": "bls", "ppi": "bls", "jolts": "bls", "gdp": "bea", "pce": "bea",
        "fomc_statement": "fed", "fomc_minutes": "fed", "auction": "treasury"}


# --- chdb store ------------------------------------------------------------

chdb = pytest.importorskip("chdb")
from src.load import migrate  # noqa: E402

_DT = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d")


def _lit(v):
    if v is None:
        return "NULL"
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_lit(x) for x in v) + "]"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, datetime):
        return f"'{v.strftime('%Y-%m-%d %H:%M:%S')}'"
    if isinstance(v, date):
        return f"'{v.isoformat()}'"
    return "'" + str(v).replace("\\", "\\\\").replace("'", "\\'") + "'"


class _Client:
    def __init__(self, sess):
        self.sess = sess

    def query(self, sql, parameters=None):
        for k, v in (parameters or {}).items():
            sql = re.sub(r"\{" + k + r":[^}]+\}", lambda _m, v=v: _lit(v), sql)
        out = str(self.sess.query(sql, "JSONEachRow")).strip()

        def conv(v):
            return datetime.fromisoformat(v) if isinstance(v, str) and _DT.fullmatch(v) else v
        return types.SimpleNamespace(result_rows=[
            tuple(conv(v) for v in json.loads(line).values()) for line in out.splitlines()] if out else [])

    def insert(self, table, data, column_names, settings=None):
        vals = ", ".join("(" + ", ".join(_lit(v) for v in row) + ")" for row in data)
        self.sess.query(f"INSERT INTO {table} ({', '.join(column_names)}) VALUES {vals}")


@pytest.fixture
def ch():
    from chdb import session
    s = session.Session()
    s.query("DROP DATABASE IF EXISTS news_m")
    s.query("CREATE DATABASE news_m ENGINE = Atomic")
    s.query("USE news_m")
    for f in ("045_news.sql", "049_news_on_request.sql", "056_macro.sql"):
        for stmt in migrate.statements(f"{migrate.DDL_DIR}/{f}"):
            s.query(stmt)
    return _Client(s)


# --- BLS quota ---------------------------------------------------------------

def test_never_arriving_cpi_backs_off_over_six_hours(ch):
    _seed(ch, _sched("cpi", "2026-09", at=datetime(2026, 10, 14, 12, 30), ref="2026-09"))
    payload = _json("bls_cpi.json")
    for s in payload["Results"]["series"]:
        s["data"] = [d for d in s["data"] if not (d["year"] == "2026" and d["period"] == "M09")]
    fetch = _fetch_for(**{"api.bls.gov": payload})
    t = datetime(2026, 10, 14, 12, 30)
    while t <= datetime(2026, 10, 14, 18, 30):
        assert macro.run(ch, t, fetch=fetch) == 0
        t += timedelta(minutes=5)
    # every tick for the first 30 minutes (12:30-12:55: 6), then hourly at :00 until the
    # window closes (13:00, 14:00, ..., 17:00, 18:00: 6; 18:30 is the window's end, excluded)
    assert len(fetch.calls) == 12 <= 16


def test_an_hourly_retry_runs_when_the_job_starts_minutes_late(ch):
    """The job shares a one-at-a-time lane with news:filings, due on the hour
    too: behind it, the 15:00 run started at 15:03 and skipped its retry."""
    _seed(ch, _sched("cpi", "2026-09", at=datetime(2026, 10, 14, 12, 30), ref="2026-09"))
    fetch = _fetch_for(**{"api.bls.gov": _json("bls_cpi.json")})
    assert macro.run(ch, datetime(2026, 10, 14, 15, 5), fetch=fetch) == 0 and fetch.calls == []
    assert macro.run(ch, datetime(2026, 10, 14, 15, 3), fetch=fetch) == 1


def test_two_due_bls_releases_share_one_request(ch):
    _seed(ch, _sched("cpi", "2026-09", ref="2026-09"), _sched("ppi", "2026-09", ref="2026-09"),
          _sched("payrolls", "2026-09", ref="2026-09"))
    payload = _json("bls_cpi.json")
    payload["Results"]["series"] += _json("bls_ppi.json")["Results"]["series"]
    payload["Results"]["series"] += _json("bls_payrolls.json")["Results"]["series"]
    fetch = _fetch_for(**{"api.bls.gov": payload})
    assert macro.run(ch, NOW, fetch=fetch) == 3
    assert len(fetch.calls) == 1
    body = fetch.calls[0][2]
    assert set(body["seriesid"]) == {"CUSR0000SA0", "CUSR0000SA0L1E", "CUUR0000SA0", "WPSFD4",
                                     "CES0000000001", "LNS14000000"}


def test_auction_window_is_72_hours(ch):
    for hours, tag in ((71, "a"), (73, "b")):
        at = datetime(2026, 10, 20, 16, 0)
        _seed(ch, _sched("auction", f"X{tag}:2026-10-20", at=at, cusip=f"X{tag}", auction_date="2026-10-20"))
    fetch = _fetch_for(**{"auctions_query": {"data": []}})
    macro.run(ch, datetime(2026, 10, 20, 16, 0) + timedelta(hours=71), fetch=fetch)
    assert len(fetch.calls) == 1
    macro.run(ch, datetime(2026, 10, 20, 16, 0) + timedelta(hours=73), fetch=fetch)
    assert len(fetch.calls) == 1                                   # past the window: not retried


def test_a_run_that_releases_nothing_does_not_raise(ch):
    assert macro.run(ch, NOW, fetch=_fetch_for()) == 0             # nothing scheduled at all


def test_refresh_calendar_raises_when_every_source_fails(ch):
    def down(url, params=None, json=None):
        raise RuntimeError("down")
    with pytest.raises(RuntimeError):
        macro.refresh_calendar(ch, date(2026, 10, 12), fetch=down)
    empty = _fetch_for(**{"bls.gov/schedule": "", "bea.gov/news/schedule": "",
                          "fomccalendars": "", "upcoming_auctions": {"data": []}})
    with pytest.raises(RuntimeError):
        macro.refresh_calendar(ch, date(2026, 10, 12), fetch=empty)


def test_refresh_calendar_survives_one_source_down(ch):
    ok = _refresh_fetch()

    def fetch(url, params=None, json=None):
        if "upcoming_auctions" in url:
            raise RuntimeError("down")
        return ok(url, params, json)
    assert macro.refresh_calendar(ch, date(2026, 10, 12), fetch=fetch) > 0


# --- backfill ----------------------------------------------------------------

def _backfill_fetch():
    return _fetch_for(**{"bls.gov/schedule": _text("bls.ics"),
                         "api.bls.gov": _json("bls_cpi.json"),
                         "bea.gov/news/schedule": _text("bea_schedule.htm"),
                         "apps.bea.gov": _json("bea_pce.json"),
                         "fomccalendars": _text("fomc_calendar.htm"),
                         "pressreleases/monetary20260916a": _text("fomc_statement_raise.htm"),
                         "feeds/press_monetary": _text("fed_monetary.xml"),
                         "auctions_query": _json("treasury_auctions.json")})


def test_backfill_writes_past_released_items_with_live_ids(ch, monkeypatch):
    monkeypatch.delenv("BEA_API_KEY", raising=False)
    fetch = _backfill_fetch()
    n = macro.backfill(ch, date(2026, 9, 1), date(2026, 10, 14), fetch=fetch)
    got = {i.id: i for i in items.read_items(ch, kinds=("macro",), limit=500)}
    assert n == len(got) >= 3
    assert all(i.meta["status"] == "released" for i in got.values())
    assert got[items.item_id("bls", "cpi:2026-09")].title.startswith("CPI")
    assert items.item_id("fed", "fomc_statement:2026-09-16") in got
    assert items.item_id("treasury", "auction:91282CRN3:2026-09-23") in got
    urls = [c[0] for c in fetch.calls]
    assert sum("api.bls.gov" in u for u in urls) == 1            # every BLS release shares one request
    assert not any("apps.bea.gov" in u or "bea.gov/news" in u for u in urls)   # no key: BEA skipped


def test_backfill_is_idempotent_and_skips_a_failing_source(ch, monkeypatch):
    monkeypatch.delenv("BEA_API_KEY", raising=False)
    routes = {"bls.gov/schedule": RuntimeError("down"), "fomccalendars": _text("fomc_calendar.htm"),
              "pressreleases/monetary20260916a": _text("fomc_statement_raise.htm"),
              "feeds/press_monetary": _text("fed_monetary.xml"),
              "auctions_query": _json("treasury_auctions.json")}
    macro.backfill(ch, date(2026, 9, 1), date(2026, 10, 14), fetch=_fetch_for(**routes))
    first = items.read_items(ch, kinds=("macro",), limit=500)
    assert first and not any(i.meta["release"] == "cpi" for i in first)
    macro.backfill(ch, date(2026, 9, 1), date(2026, 10, 14), fetch=_fetch_for(**routes))
    assert len(items.read_items(ch, kinds=("macro",), limit=500)) == len(first)


def test_backfill_with_bea_key_fetches_bea(ch, monkeypatch):
    monkeypatch.setenv("BEA_API_KEY", "k")
    macro.backfill(ch, date(2026, 9, 1), date(2026, 10, 30), fetch=_backfill_fetch())
    got = items.read_items(ch, kinds=("macro",), limit=500)
    pce = [i for i in got if i.meta["release"] == "pce"]
    assert [i.title for i in pce] == ["PCE prices +0.2% m/m, core +0.2% m/m in September"]


# --- macro observations from the release path (macro series spec §5.1) -----------------------

def test_a_released_cpi_also_writes_its_observations(ch):
    _seed(ch, _sched("cpi", "2026-09", ref="2026-09"))
    fetch = _fetch_for(**{"api.bls.gov": _json("bls_cpi.json")})
    assert macro.run(ch, NOW, fetch=fetch) == 1
    rows = ch.query("SELECT series_id, released_at, vintage_known FROM macro_observations "
                    "WHERE series_id IN ('cpi', 'cpi_core', 'cpi_nsa')").result_rows
    assert {r[0] for r in rows} == {"cpi", "cpi_core", "cpi_nsa"}
    assert all(r[1] == datetime(2026, 10, 14, 12, 30) and r[2] == 1 for r in rows)
    assert len(fetch.calls) == 1                     # no second call to the agency


def test_an_observation_write_failure_never_blocks_the_news_item(ch, monkeypatch):
    from src.ingest import macro_series
    monkeypatch.setattr(macro_series, "write_observations", lambda *a, **k: 1 / 0)
    _seed(ch, _sched("cpi", "2026-09", ref="2026-09"))
    fetch = _fetch_for(**{"api.bls.gov": _json("bls_cpi.json")})
    assert macro.run(ch, NOW, fetch=fetch) == 1
    (it,) = items.read_items(ch, kinds=("macro",))
    assert it.meta["status"] == "released"


def test_a_release_missed_in_an_outage_is_tried_again_once_a_day(ch):
    _seed(ch, _sched("cpi", "2026-09", at=datetime(2026, 10, 14, 12, 30), ref="2026-09"))
    fetch = _fetch_for(**{"api.bls.gov": _json("bls_cpi.json")})
    assert macro.run(ch, datetime(2026, 10, 20, 14, 0), fetch=fetch) == 0 and fetch.calls == []
    assert macro.run(ch, datetime(2026, 10, 20, 13, 0), fetch=fetch) == 1


def test_the_once_a_day_retry_runs_when_the_job_starts_minutes_late(ch):
    _seed(ch, _sched("cpi", "2026-09", at=datetime(2026, 10, 14, 12, 30), ref="2026-09"))
    fetch = _fetch_for(**{"api.bls.gov": _json("bls_cpi.json")})
    assert macro.run(ch, datetime(2026, 10, 20, 13, 4), fetch=fetch) == 1
