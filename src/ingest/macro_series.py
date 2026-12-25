"""U.S. macro series, point in time, from the agencies that publish them.

Spec: docs/superpowers/specs/2026-11-03-macro-series-design.md. FRED is excluded
platform-wide (its terms bar commercial use without consent, caching and AI use), so
every series here comes from its publisher: Treasury, the Fed Board, BLS, BEA, the
Census Bureau and the Labor Department, all public-domain U.S. government data.

An observation records when its value became public (`released_at`, naive UTC) and so
its vintage (the Eastern date). A revision is a new row; `pick_vintage` reads a period
as it stood on a date. History backfilled from APIs that return only today's revised
values has no known vintage: it is stored with `vintage_known=False` and `released_at`
estimated as period end plus the series' usual lag.

Parsers are pure and fixture-tested; fetchers take an injectable `fetch` (the news
macro module's `httpx_get` by default) and hit the network.
"""
from __future__ import annotations

import calendar as _cal
import logging
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

_log = logging.getLogger(__name__)
_ET = ZoneInfo("America/New_York")
_UTC = timezone.utc

CREDITS = {
    "treasury": "Source: U.S. Department of the Treasury",
    "fed": "Source: Board of Governors of the Federal Reserve System",
    "bls": ("Source: U.S. Bureau of Labor Statistics. BLS.gov cannot vouch for the data or "
            "analyses derived from these data after the data have been retrieved"),
    "bea": ("Source: U.S. Bureau of Economic Analysis. This product uses the Bureau of Economic "
            "Analysis (BEA) Data API but is not endorsed or certified by BEA."),
    "census": "Source: U.S. Census Bureau",
    "dol": "Source: U.S. Department of Labor, Employment and Training Administration",
}
NO_ENDORSEMENT = "Public-domain U.S. government data; no agency endorses this product."


@dataclass(frozen=True)
class Series:
    id: str
    name: str
    unit: str
    frequency: str        # D, W, M, Q
    seasonal: str         # SA, NSA
    source: str           # treasury, fed, bls, bea, census, dol
    source_series: str
    lag_days: int = 0     # usual days from period end to release (backfill estimate)


def _s(*args, **kw) -> tuple[str, Series]:
    s = Series(*args, **kw)
    return s.id, s


_PAR = (("1m", "BC_1MONTH", "1-month"), ("1_5m", "BC_1_5MONTH", "6-week"), ("2m", "BC_2MONTH", "2-month"),
        ("3m", "BC_3MONTH", "3-month"), ("4m", "BC_4MONTH", "4-month"), ("6m", "BC_6MONTH", "6-month"),
        ("1y", "BC_1YEAR", "1-year"), ("2y", "BC_2YEAR", "2-year"), ("3y", "BC_3YEAR", "3-year"),
        ("5y", "BC_5YEAR", "5-year"), ("7y", "BC_7YEAR", "7-year"), ("10y", "BC_10YEAR", "10-year"),
        ("20y", "BC_20YEAR", "20-year"), ("30y", "BC_30YEAR", "30-year"))
_REAL = (("5y", "TC_5YEAR", "5-year"), ("7y", "TC_7YEAR", "7-year"), ("10y", "TC_10YEAR", "10-year"),
         ("20y", "TC_20YEAR", "20-year"), ("30y", "TC_30YEAR", "30-year"))

SERIES: dict[str, Series] = dict(
    [_s(f"ust_par_{k}", f"Treasury par yield, {n}", "percent", "D", "NSA", "treasury", f)
     for k, f, n in _PAR]
    + [_s(f"ust_real_{k}", f"Treasury real par yield, {n}", "percent", "D", "NSA", "treasury", f)
       for k, f, n in _REAL]
    + [
        _s("effr", "Effective federal funds rate", "percent", "D", "NSA", "fed", "RIFSPFF_N.B"),
        _s("fomc_target_lo", "FOMC target range, lower bound", "percent", "D", "NSA", "fed",
           "FOMC statement"),
        _s("fomc_target_hi", "FOMC target range, upper bound", "percent", "D", "NSA", "fed",
           "FOMC statement"),
        _s("cpi", "CPI-U, all items", "index", "M", "SA", "bls", "CUSR0000SA0", 13),
        _s("cpi_core", "CPI-U, all items less food and energy", "index", "M", "SA", "bls",
           "CUSR0000SA0L1E", 13),
        _s("cpi_nsa", "CPI-U, all items", "index", "M", "NSA", "bls", "CUUR0000SA0", 13),
        _s("unrate", "Unemployment rate", "percent", "M", "SA", "bls", "LNS14000000", 5),
        _s("payrolls", "Nonfarm payrolls", "thousands", "M", "SA", "bls", "CES0000000001", 5),
        _s("ppi_fd", "PPI, final demand", "index", "M", "SA", "bls", "WPSFD4", 14),
        _s("jolts_openings", "Job openings", "thousands", "M", "SA", "bls",
           "JTS000000000000000JOL", 35),
        _s("gdp_real_saar", "Real GDP growth, annualized", "percent_saar", "Q", "SA", "bea",
           "T10101:1", 28),
        _s("gdp_nominal", "Nominal GDP", "millions_usd_saar", "Q", "SA", "bea", "T10105:1", 28),
        _s("pce_price", "PCE price index", "index", "M", "SA", "bea", "T20804:1", 28),
        _s("pce_core_price", "PCE price index less food and energy", "index", "M", "SA", "bea",
           "T20804:25", 28),
        _s("retail_sales", "Advance retail and food services sales", "millions_usd", "M", "SA",
           "census", "marts:44X72:SM", 15),
        _s("housing_starts", "Housing starts", "thousands_saar", "M", "SA", "census",
           "resconst:TOTAL:STARTS", 17),
        _s("claims_initial", "Initial jobless claims", "count", "W", "NSA", "dol", "ETA 539", 5),
    ])


@dataclass(frozen=True)
class Obs:
    series_id: str
    period: date
    value: float
    released_at: datetime   # naive UTC
    vintage_known: bool

    @property
    def vintage(self) -> date:
        return self.released_at.replace(tzinfo=_UTC).astimezone(_ET).date()


def _et_to_utc(d: date, t: time) -> datetime:
    return datetime.combine(d, t, tzinfo=_ET).astimezone(_UTC).replace(tzinfo=None)


def period_end(series_id: str, period: date) -> date:
    """The last day a period covers: month end for M, quarter end for Q, the day for D/W."""
    f = SERIES[series_id].frequency
    if f == "M":
        return date(period.year, period.month, _cal.monthrange(period.year, period.month)[1])
    if f == "Q":
        m = (period.month - 1) // 3 * 3 + 3
        return date(period.year, m, _cal.monthrange(period.year, m)[1])
    return period


def estimated_release(series_id: str, period: date) -> datetime:
    """When a backfilled value probably became public: period end plus the series' lag, at
    08:30 Eastern (most BLS, BEA and Census releases), as naive UTC."""
    return _et_to_utc(period_end(series_id, period) + timedelta(days=SERIES[series_id].lag_days),
                      time(8, 30))


def pick_vintage(rows: list[tuple[date, date, float]], as_of: date | None) -> dict[date, float]:
    """{period: value} as known on `as_of` (None = latest): per period, the row with the
    greatest vintage on or before it. `rows` are (period, vintage, value)."""
    best: dict[date, tuple[date, float]] = {}
    for period, vintage, value in rows:
        if as_of is not None and vintage > as_of:
            continue
        if period not in best or vintage > best[period][0]:
            best[period] = (vintage, value)
    return {p: v for p, (_, v) in sorted(best.items())}


def catalog_rows() -> list[tuple]:
    return [(s.id, s.name, s.unit, s.frequency, s.seasonal, s.source, s.source_series,
             CREDITS[s.source]) for s in SERIES.values()]


def sync_catalog(ch) -> int:
    rows = catalog_rows()
    ch.insert("macro_series", rows, column_names=[
        "id", "name", "unit", "frequency", "seasonal", "source", "source_series", "credit"])
    return len(rows)


def write_observations(ch, obs: list[Obs]) -> int:
    if not obs:
        return 0
    ch.insert("macro_observations",
              [(o.series_id, o.period, o.vintage, float(o.value), o.released_at, int(o.vintage_known))
               for o in obs],
              column_names=["series_id", "period", "vintage", "value", "released_at", "vintage_known"])
    return len(obs)


# --- transport ---------------------------------------------------------------

def httpx_get(url: str, params: dict | None = None, json: dict | None = None):
    """Default `fetch`: the news macro module's GET/POST with the platform User-Agent."""
    from src.news import macro as news_macro
    return news_macro.httpx_get(url, params, json=json)


def _num(v) -> float | None:
    try:
        x = float(str(v).replace(",", "").strip())
    except (TypeError, ValueError):
        return None
    return x if x == x else None


# --- Treasury ------------------------------------------------------------------

TREASURY_XML = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml"
_TREASURY_DATA = {False: "daily_treasury_yield_curve", True: "daily_treasury_real_yield_curve"}
_TREASURY_FIELDS = {False: {f: f"ust_par_{k}" for k, f, _ in _PAR},
                    True: {f: f"ust_real_{k}" for k, f, _ in _REAL}}
_CLOSE = time(18, 0)   # Treasury posts the day's curve after the close


def parse_treasury(xml: str, real: bool) -> list[Obs]:
    """The daily par (or real) yield curve feed: one observation per maturity per day, in
    percent. A blank or null maturity (the 6-week bill before it existed, a short day) is
    skipped and the others kept. Values are final on the day."""
    import xml.etree.ElementTree as ET
    fields = _TREASURY_FIELDS[real]
    out: list[Obs] = []
    for props in ET.fromstring(xml.encode() if isinstance(xml, str) else xml).iter():
        if not props.tag.endswith("}properties"):
            continue
        vals = {el.tag.rsplit("}", 1)[-1]: (el.text or "") for el in props}
        day = vals.get("NEW_DATE", "")[:10]
        if not day:
            continue
        d = date.fromisoformat(day)
        at = _et_to_utc(d, _CLOSE)
        for field, sid in fields.items():
            v = _num(vals.get(field))
            if v is not None:
                out.append(Obs(sid, d, v, at, True))
    return out


def fetch_treasury_month(yyyymm: str, real: bool, fetch=httpx_get) -> list[Obs]:
    return parse_treasury(fetch(TREASURY_XML, {"data": _TREASURY_DATA[real],
                                               "field_tdr_date_value_month": yyyymm}), real)


def fetch_treasury_year(year: int, real: bool, fetch=httpx_get) -> list[Obs]:
    return parse_treasury(fetch(TREASURY_XML, {"data": _TREASURY_DATA[real],
                                               "field_tdr_date_value": str(year)}), real)


# --- the Fed Board (H.15) ---------------------------------------------------------
#
# The Board is retiring its Data Download Program (the H15 file says so: "Build Your
# Package" goes the week of 2026-11-09). The release page carries the last five
# business days and is the daily source; the full DDP package, while it lasts, is the
# history (backfill only).

H15_RELEASE = "https://www.federalreserve.gov/releases/h15/"
H15_DDP_ZIP = "https://www.federalreserve.gov/datadownload/Output.aspx?rel=H15&filetype=zip"
EFFR_SERIES = "RIFSPFF_N.B"
_MON = {m: i for i, m in enumerate(_cal.month_abbr) if m}


def parse_h15_release(html: str) -> list[Obs]:
    """The "Federal funds (effective)" row of the H.15 release table, one observation per
    business-day column; a blank or "ND" cell is skipped."""
    import re
    cols = {c: date(int(y), _MON[m], int(d)) for c, y, m, d in re.findall(
        r'<th id="(col\d+)" class="colhead">(\d{4})<br>(\w{3})<br>(\d{1,2})</th>', html)}
    m = re.search(r'<th[^>]*id="([^"]+)"[^>]*class="stub">\s*Federal funds \(effective\)', html)
    if not m:
        return []
    out = []
    for col, raw in re.findall(rf'<td class="data" headers="{re.escape(m.group(1))} (col\d+)"[^>]*>([^<]*)</td>',
                               html):
        v = _num(raw.replace("&nbsp;", ""))
        if col in cols and v is not None:
            out.append(Obs("effr", cols[col], v, _et_to_utc(cols[col], _CLOSE), True))
    return sorted(out, key=lambda o: o.period)


def parse_h15_sdmx(xml: str | bytes, series_name: str = EFFR_SERIES, series_id: str = "effr") -> list[Obs]:
    """One series out of the H.15 DDP package (SDMX): every observation with status "A";
    "ND" (no data, value -9999) is skipped."""
    import xml.etree.ElementTree as ET
    out, inside = [], False
    for event, el in ET.iterparse(__import__("io").BytesIO(xml.encode() if isinstance(xml, str) else xml),
                                  events=("start", "end")):
        tag = el.tag.rsplit("}", 1)[-1]
        if tag == "Series" and event == "start":
            inside = el.get("SERIES_NAME") == series_name
        elif tag == "Series" and event == "end":
            inside = False
            el.clear()
        elif tag == "Obs" and event == "end" and inside:
            v = _num(el.get("OBS_VALUE"))
            if el.get("OBS_STATUS") == "A" and v is not None:
                d = date.fromisoformat(el.get("TIME_PERIOD"))
                out.append(Obs(series_id, d, v, _et_to_utc(d, _CLOSE), True))
    return out


def _get_bytes(url: str) -> bytes:
    import httpx
    resp = httpx.get(url, timeout=120.0, follow_redirects=True,
                     headers={"User-Agent": _user_agent()})
    resp.raise_for_status()
    return resp.content


def _user_agent() -> str:
    import os

    from src.ingest import sec
    return os.environ.get("SEC_USER_AGENT", sec.UA)


def fetch_effr_recent(fetch=httpx_get) -> list[Obs]:
    return parse_h15_release(fetch(H15_RELEASE))


def fetch_effr_history(start: date, fetch_bytes=_get_bytes) -> list[Obs]:
    """The full H.15 package (about 4 MB zipped), effr on or after `start`."""
    import io
    import zipfile
    with zipfile.ZipFile(io.BytesIO(fetch_bytes(H15_DDP_ZIP))) as z:
        return [o for o in parse_h15_sdmx(z.read("H15_data.xml")) if o.period >= start]


# --- BLS, BEA and the FOMC: the payloads the news macro job already fetched ---------

BLS_IDS = {s.source_series: s.id for s in SERIES.values() if s.source == "bls"}
#: release key -> [(NIPA line, our series id)]
BEA_LINES = {"gdp": [(1, "gdp_real_saar")], "pce": [(1, "pce_price"), (25, "pce_core_price")],
             "gdp_nominal": [(1, "gdp_nominal")]}


def _bea_period(tp: str) -> date | None:
    """BEA's "2026Q3" (quarter start) or "2026M09" (month start)."""
    try:
        if len(tp) == 6 and tp[4] == "Q":
            return date(int(tp[:4]), (int(tp[5]) - 1) * 3 + 1, 1)
        if len(tp) == 7 and tp[4] == "M":
            return date(int(tp[:4]), int(tp[5:]), 1)
    except ValueError:
        return None
    return None


def obs_from_bls(payload, released_at: datetime, vintage_known: bool) -> list[Obs]:
    from src.news import macro as news_macro
    out = []
    for sid, vals in news_macro._bls_values(payload).items():
        if sid not in BLS_IDS:
            continue
        for ym, v in sorted(vals.items()):
            out.append(Obs(BLS_IDS[sid], date(int(ym[:4]), int(ym[5:7]), 1), v, released_at, vintage_known))
    return out


def obs_from_bea(release: str, payload, released_at: datetime, vintage_known: bool) -> list[Obs]:
    from src.news import macro as news_macro
    out = []
    for line, sid in BEA_LINES[release]:
        vals, _ = news_macro._bea_values(payload, line)
        for tp, v in sorted(vals.items()):
            p = _bea_period(tp)
            if p is not None:
                out.append(Obs(sid, p, v, released_at, vintage_known))
    return out


def obs_from_released_item(item, payload) -> list[Obs]:
    """The observations a released news macro item carries: its BLS/BEA payload's series
    as of the release, or the FOMC target range from the statement's figures."""
    key, at = item.meta.get("release"), item.occurred_at
    if key == "fomc_statement":
        f = item.meta.get("figures") or {}
        if "low" not in f or "high" not in f:
            return []
        d = date.fromisoformat(item.meta["period"])
        return [Obs("fomc_target_lo", d, float(f["low"]), at, True),
                Obs("fomc_target_hi", d, float(f["high"]), at, True)]
    if payload is None:
        return []
    from src.news import macro as news_macro
    rel = news_macro.RELEASES.get(key)
    if rel is None:
        return []
    if rel.source == "bls":
        return obs_from_bls(payload, at, True)
    if rel.source == "bea" and key in BEA_LINES:
        return obs_from_bea(key, payload, at, True)
    return []


# --- Census (EITS) -----------------------------------------------------------------

CENSUS_API = "https://api.census.gov/data/timeseries/eits/"
#: series -> (dataset, category_code, data_type_code); seasonally adjusted rows only.
#: The codes follow Census's EITS documentation and are confirmed on the first keyed run.
CENSUS = {"retail_sales": ("marts", "44X72", "SM"), "housing_starts": ("resconst", "TOTAL", "STARTS")}
_CENSUS_KEY_WARNED = False


def parse_census(rows: list[list[str]], series_id: str) -> list[Obs]:
    """An EITS response (a header row, then rows): the seasonally adjusted total at the level
    data type, one observation per month. Suppressed values such as "(S)" are skipped.
    `released_at` is the series' estimate; the scheduled poll dates new months itself."""
    _, cat, dtype = CENSUS[series_id]
    if not rows:
        return []
    head = {k: i for i, k in enumerate(rows[0])}
    out = {}
    for r in rows[1:]:
        if (r[head["category_code"]] != cat or r[head["data_type_code"]] != dtype
                or r[head["seasonally_adj"]] != "yes"):
            continue
        v = _num(r[head["cell_value"]])
        t = r[head["time"]]
        if v is None or len(t) < 7:
            continue
        p = date(int(t[:4]), int(t[5:7]), 1)
        out[p] = Obs(series_id, p, v, estimated_release(series_id, p), False)
    if rows[1:] and not out:
        _log.warning("macro: census %s matched no rows; check category/data type codes", series_id)
    return [out[p] for p in sorted(out)]


def fetch_census(series_id: str, since: date, fetch=httpx_get) -> list[Obs]:
    import os
    global _CENSUS_KEY_WARNED
    key = os.environ.get("CENSUS_API_KEY", "").strip()
    if not key:
        if not _CENSUS_KEY_WARNED:
            _CENSUS_KEY_WARNED = True
            _log.warning("macro: CENSUS_API_KEY is not set; retail sales and housing starts are skipped")
        return []
    dataset = CENSUS[series_id][0]
    rows = fetch(CENSUS_API + dataset, {
        "get": "cell_value,data_type_code,time_slot_id,error_data,category_code,seasonally_adj",
        "time": f"from {since.year}-{since.month:02d}", "key": key})
    return parse_census(rows if isinstance(rows, list) else __import__("json").loads(rows), series_id)


# --- the Labor Department: weekly claims (ETA 539) ---------------------------------

DOL_AR539 = "https://oui.doleta.gov/unemploy/csv/ar539.csv"


def parse_ar539(text: str, since: date) -> list[Obs]:
    """National initial claims, not seasonally adjusted: the states' initial claims (column
    c3 of the ETA 539 report) summed per week ending `rptdate`, from `since` on.

    The file gains a week before every state is in it: the week of 7 November 2026 was
    stored as 4,557 and stood eight days before it read 208,526. So the newest two weeks
    count only with at least as many areas as the week before them."""
    import csv
    import io
    total: dict[date, float] = {}
    areas: dict[date, int] = {}
    for r in csv.DictReader(io.StringIO(text)):
        try:
            d = date.fromisoformat(r["rptdate"])
            v = float(r["c3"])
        except (KeyError, ValueError, TypeError):
            continue
        areas[d] = areas.get(d, 0) + 1
        if d >= since:
            total[d] = total.get(d, 0.0) + v
    weeks = sorted(areas)
    for i in range(max(1, len(weeks) - 2), len(weeks)):
        if areas[weeks[i]] < areas[weeks[i - 1]]:
            for d in weeks[i:]:
                total.pop(d, None)
            break
    return [Obs("claims_initial", d, total[d], estimated_release("claims_initial", d), False)
            for d in sorted(total)]


def fetch_claims(since: date, fetch=httpx_get) -> list[Obs]:
    """The whole ETA 539 file (about 13 MB, every state since 1986), weeks from `since`."""
    return parse_ar539(fetch(DOL_AR539), since)


# --- runs: scheduled jobs, the catch-up, the backfill ---------------------------------

def stored_latest(ch, series_ids: list[str], since: date) -> dict[tuple[str, date], float]:
    """The latest stored vintage's value of each (series, period) from `since` on."""
    rows = ch.query(
        "SELECT series_id, period, argMax(value, vintage) FROM macro_observations FINAL "
        "WHERE series_id IN {ids:Array(String)} AND period >= {since:Date} GROUP BY series_id, period",
        parameters={"ids": list(series_ids), "since": since}).result_rows
    return {(s, p): v for s, p, v in rows}


def new_or_revised(stored: dict[tuple[str, date], float], fetched: list[Obs]) -> list[Obs]:
    """The fetched observations not stored yet, or whose value moved off the latest stored one."""
    return [o for o in fetched
            if (o.series_id, o.period) not in stored or abs(stored[(o.series_id, o.period)] - o.value) > 1e-9]


def _latest_periods(stored: dict[tuple[str, date], float]) -> dict[str, date]:
    out: dict[str, date] = {}
    for sid, period in stored:
        if sid not in out or period > out[sid]:
            out[sid] = period
    return out


def dated_by_poll(obs: list[Obs], stored: dict[tuple[str, date], float], now: datetime) -> list[Obs]:
    """A daily poll dates what it finds by its own run only when it can know: a period newer
    than the latest one stored for a series with history was released since the last poll
    (a known vintage, to within a day). Anything else, a series with no history yet (before
    the backfill) or an older period, gets the estimated release, or the poll's time for a
    revision, with an unknown vintage."""
    latest = _latest_periods(stored)
    out = []
    for o in obs:
        if o.series_id in latest and o.period > latest[o.series_id]:
            out.append(Obs(o.series_id, o.period, o.value, now, True))
        elif (o.series_id, o.period) in stored:
            out.append(Obs(o.series_id, o.period, o.value, now, False))
        else:
            out.append(Obs(o.series_id, o.period, o.value, estimated_release(o.series_id, o.period), False))
    return out


def release_observations(obs: list[Obs], ref: date | None, stored: dict[tuple[str, date], float]) -> list[Obs]:
    """What a released news item writes: its own reference period at the release time (a
    known vintage), and any earlier period the payload revised against what is stored, at
    the release time with an unknown vintage. Periods never stored are the backfill's: a
    release carries two years of history that was public long before it."""
    out = []
    for o in obs:
        key = (o.series_id, o.period)
        if o.period == ref:
            if key not in stored or abs(stored[key] - o.value) > 1e-9:
                out.append(o)
        elif key in stored and abs(stored[key] - o.value) > 1e-9:
            out.append(Obs(o.series_id, o.period, o.value, o.released_at, False))
    return out


def catchup_observations(obs: list[Obs], stored: dict[tuple[str, date], float]) -> list[Obs]:
    """The catch-up's writes: new or revised values of series that already have history.
    A series with none is left to the backfill, which dates it properly."""
    have = {sid for sid, _ in stored}
    return [o for o in new_or_revised(stored, obs) if o.series_id in have]


def write_release(ch, item, payload) -> int:
    """The news release path's observations (`release_observations`)."""
    obs = obs_from_released_item(item, payload)
    if not obs:
        return 0
    ref = item.meta.get("ref") or item.meta.get("period")
    ref_date = None
    if isinstance(ref, str):
        if len(ref) == 7 and ref[4] == "-":
            ref_date = date(int(ref[:4]), int(ref[5:7]), 1)
        elif len(ref) == 6 and ref[4] == "Q":
            ref_date = date(int(ref[:4]), (int(ref[5]) - 1) * 3 + 1, 1)
        elif len(ref) == 10:
            ref_date = date.fromisoformat(ref)
    ids = sorted({o.series_id for o in obs})
    stored = stored_latest(ch, ids, min(o.period for o in obs))
    return write_observations(ch, release_observations(obs, ref_date, stored))


def _write_new(ch, fetched: list[Obs], since: date, poll_now: datetime | None = None) -> int:
    sync_catalog(ch)
    ids = sorted({o.series_id for o in fetched})
    if not ids:
        return 0
    stored = stored_latest(ch, ids, since)
    one = {(o.series_id, o.period): o for o in fetched if o.period >= since}   # last fetched wins
    fresh = new_or_revised(stored, list(one.values()))
    if poll_now is not None:
        fresh = dated_by_poll(fresh, stored, poll_now)
    return write_observations(ch, fresh)


def _now() -> datetime:
    return datetime.now(_UTC).replace(tzinfo=None)


def run_treasury(ch, today: date, fetch=httpx_get) -> int:
    """Last month's and this month's nominal and real curves: days missed in an outage at a
    month's end were never asked for again (five days of late November 2026)."""
    months = [(today.replace(day=1) - timedelta(days=1)).strftime("%Y%m"), today.strftime("%Y%m")]
    obs = [o for m in months for real in (False, True) for o in fetch_treasury_month(m, real, fetch)]
    return _write_new(ch, obs, date(int(months[0][:4]), int(months[0][4:]), 1))


def run_h15(ch, today: date, fetch=httpx_get, fetch_bytes=_get_bytes) -> int:
    """The H.15 page, which holds the last five business days, and on Mondays the last
    fifty days of the full package too: a day missed for longer than the page reaches
    back (20, 23 and 24 November 2026) was never asked for again."""
    since = today - timedelta(days=50)
    obs: list[Obs] = []
    if today.weekday() == 0:
        try:
            obs = fetch_effr_history(since, fetch_bytes)
        except Exception as exc:  # noqa: BLE001 - the page still has the newest days
            _log.warning("macro: H.15 package failed: %s", type(exc).__name__)
    return _write_new(ch, obs + fetch_effr_recent(fetch), since)


def run_census(ch, today: date, fetch=httpx_get, now: datetime | None = None) -> int:
    since = (today - timedelta(days=120)).replace(day=1)
    obs = [o for sid in CENSUS for o in fetch_census(sid, since, fetch)]
    return _write_new(ch, obs, since, poll_now=now or _now())


def run_claims(ch, today: date, fetch=httpx_get, now: datetime | None = None) -> int:
    since = today - timedelta(days=35)
    return _write_new(ch, fetch_claims(since, fetch), since, poll_now=now or _now())


def bls_chunks(start_year: int, end_year: int) -> list[tuple[int, int]]:
    """Year ranges for one BLS request each: 20 years with a registration key, 10 without."""
    import os
    span = 20 if os.environ.get("BLS_API_KEY", "").strip() else 10
    return [(y, min(y + span - 1, end_year)) for y in range(start_year, end_year + 1, span)]


def check_bls(payload: dict) -> dict:
    """BLS answers a refused or shortened request with a status and messages, not an HTTP
    error; a backfill must not take a truncated answer for the whole range."""
    status = payload.get("status")
    msgs = [m for m in payload.get("message") or [] if m]
    if status != "REQUEST_SUCCEEDED" or any("reduced" in m.lower() or "exceed" in m.lower() for m in msgs):
        raise RuntimeError(f"BLS request not served in full: {status}: {'; '.join(msgs)[:300]}")
    return payload


def _bls_request(series: list[str], start_year: int, end_year: int, fetch) -> dict:
    import os

    from src.news import macro as news_macro
    body = {"seriesid": series, "startyear": str(start_year), "endyear": str(end_year)}
    key = os.environ.get("BLS_API_KEY", "").strip()
    if key:
        body["registrationkey"] = key
    out = fetch(news_macro.BLS_V2 if key else news_macro.BLS_V1, None, json=body)
    return news_macro._as_json(out)


#: release key -> (NIPA table, frequency)
_BEA_TABLES = {"gdp": ("T10101", "Q"), "pce": ("T20804", "M"), "gdp_nominal": ("T10105", "Q")}


def _bea_request(release: str, years: str, fetch) -> dict | None:
    import os

    from src.news import macro as news_macro
    key = os.environ.get("BEA_API_KEY", "").strip()
    if not key:
        return None
    table, freq = _BEA_TABLES[release]
    return news_macro._as_json(fetch(news_macro.BEA_API, {
        "UserID": key, "method": "GetData", "datasetname": "NIPA", "TableName": table,
        "Frequency": freq, "Year": years, "ResultFormat": "JSON"}))


def run_catchup(ch, today: date, fetch=httpx_get, now: datetime | None = None) -> int:
    """Re-read recent BLS and BEA values and store any the release path missed or that were
    revised since: the news job tries a release only inside its six-hour window. What this
    finds was public by now, but when exactly is not known, so `vintage_known` is False."""
    now = now or _now()
    obs: list[Obs] = []
    try:
        obs += obs_from_bls(_bls_request(list(BLS_IDS), today.year - 1, today.year, fetch), now, False)
    except Exception as exc:  # noqa: BLE001 - one agency down must not stop the other
        _log.warning("macro catch-up: BLS failed: %s", type(exc).__name__)
    for release in _BEA_TABLES:
        try:
            payload = _bea_request(release, f"{today.year - 1},{today.year}", fetch)
            if payload is not None:
                obs += obs_from_bea(release, payload, now, False)
        except Exception as exc:  # noqa: BLE001
            _log.warning("macro catch-up: BEA %s failed: %s", release, type(exc).__name__)
    recent = [o for o in obs if o.period >= today - timedelta(days=200 if SERIES[o.series_id].frequency == "Q"
                                                             else 100)]
    if not recent:
        return 0
    sync_catalog(ch)
    one = {(o.series_id, o.period): o for o in recent}        # last fetched wins
    # Whole history, so a series with none is recognised and left to the backfill.
    stored = stored_latest(ch, sorted({o.series_id for o in recent}), date(1900, 1, 1))
    return write_observations(ch, catchup_observations(list(one.values()), stored))


def _estimated(obs: list[Obs]) -> list[Obs]:
    return [Obs(o.series_id, o.period, o.value, estimated_release(o.series_id, o.period), False) for o in obs]


def backfill(ch, start: date, fetch=httpx_get, fetch_bytes=_get_bytes, today: date | None = None) -> int:
    """History from `start`: Treasury nominal from 1990 and real from 2003 at the latest,
    effr from the H.15 package, BLS in 20-year requests, BEA, Census and claims. Daily
    rates are exact; the rest carry estimated release dates (`vintage_known=False`)."""
    today = today or date.today()
    n = 0
    for real, first in ((False, 1990), (True, 2003)):     # Treasury's whole history (spec §5.1)
        for y in range(first, today.year + 1):
            n += _write_new(ch, fetch_treasury_year(y, real, fetch), date(first, 1, 1))
    try:
        n += _write_new(ch, fetch_effr_history(start, fetch_bytes), start)
    except Exception as exc:  # noqa: BLE001 - the DDP package is being retired
        _log.warning("macro backfill: H.15 package failed: %s", type(exc).__name__)
    for y0, y1 in bls_chunks(start.year, today.year):
        payload = check_bls(_bls_request(list(BLS_IDS), y0, y1, fetch))
        n += _write_new(ch, _estimated(obs_from_bls(payload, _now(), False)), start)
    years = ",".join(str(y) for y in range(start.year, today.year + 1))
    for release in _BEA_TABLES:
        payload = _bea_request(release, years, fetch)
        if payload is not None:
            n += _write_new(ch, _estimated(obs_from_bea(release, payload, _now(), False)), start)
    for sid in CENSUS:
        n += _write_new(ch, fetch_census(sid, start, fetch), start)
    n += _write_new(ch, fetch_claims(start, fetch), start)
    return n


if __name__ == "__main__":  # pragma: no cover - CLI
    import sys

    from src.cli import _ch_client
    if len(sys.argv) != 3 or sys.argv[1] != "backfill":
        sys.exit("usage: python -m src.ingest.macro_series backfill YYYY-MM-DD")
    print(backfill(_ch_client(), date.fromisoformat(sys.argv[2])))
