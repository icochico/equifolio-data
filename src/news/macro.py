"""Macro releases for the news feed: BLS, BEA, the Fed and Treasury.

A release has two lives, sharing one item id (`item_id(source, "{key}:{period}")`):

* *scheduled*: `refresh_calendar` reads each agency's calendar and writes an item
  with `meta.status="scheduled"` at the release time (Eastern converted to naive UTC);
* *released*: `run` fetches the numbers once the release is due, and `parse_<key>`
  turns them into a title from a fixed template (no model, `author="template"`),
  written over the scheduled item. If the numbers are not out yet the parser returns
  None and the item stays scheduled; the next tick tries again until the
  release's window closes.

`fetch(url, params=None, json=None) -> str | dict` is injectable. A call with `json`
is a POST (BLS's API takes its series list that way, so one release is one
request); otherwise a GET. It returns the decoded JSON for JSON responses and text
otherwise, and raises on a failed request. The default is `httpx_get`.
"""
from __future__ import annotations

import calendar as _cal
import html
import json as _json
import logging
import os
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from src.news import items as news_items
from src.news.items import Item, Link, item_id

_log = logging.getLogger(__name__)
_ET = ZoneInfo("America/New_York")
_UTC = timezone.utc

CALENDAR_DAYS = 45
DEFAULT_WINDOW = timedelta(hours=6)
RETRY_EVERY_TICK = timedelta(minutes=30)   # after this, an unreleased item is retried hourly

#: The not seasonally adjusted all-items CPI index: BLS's published 12-month change is
#: computed on it. Requested with the CPI series in the same BLS call.
CPI_NSA = "CUUR0000SA0"
_BEA_KEY_WARNED = False

BLS_V1 = "https://api.bls.gov/publicAPI/v1/timeseries/data/"
BLS_V2 = "https://api.bls.gov/publicAPI/v2/timeseries/data/"
BLS_ICS = "https://www.bls.gov/schedule/news_release/bls.ics"
BEA_API = "https://apps.bea.gov/api/data/"
BEA_SCHEDULE = "https://www.bea.gov/news/schedule"
FOMC_CALENDAR = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
FED_FEED = "https://www.federalreserve.gov/feeds/press_monetary.xml"
FED_STATEMENT = "https://www.federalreserve.gov/newsevents/pressreleases/monetary{d}a.htm"
FISCAL = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/od/"
AUCTIONS = FISCAL + "auctions_query"
UPCOMING = FISCAL + "upcoming_auctions"


@dataclass(frozen=True)
class Release:
    key: str
    source: str
    name: str
    series: tuple[str, ...] = ()
    importance: int = 2
    window: timedelta = DEFAULT_WINDOW   # how long after its time a release is still tried


RELEASES: dict[str, Release] = {r.key: r for r in (
    Release("cpi", "bls", "Consumer Price Index", ("CUSR0000SA0", "CUSR0000SA0L1E"), 4),
    Release("payrolls", "bls", "Employment Situation", ("CES0000000001", "LNS14000000"), 4),
    Release("ppi", "bls", "Producer Price Index", ("WPSFD4",), 2),
    Release("jolts", "bls", "Job Openings and Labor Turnover Survey", ("JTS000000000000000JOL",), 2),
    Release("gdp", "bea", "Gross Domestic Product", ("T10101:1",), 3),
    Release("pce", "bea", "Personal Income and Outlays", ("T20804:1", "T20804:25"), 3),
    Release("fomc_statement", "fed", "FOMC statement", (), 4),
    Release("fomc_minutes", "fed", "FOMC minutes", (), 2),
    # Treasury posts results to fiscaldata a day or two after the auction.
    Release("auction", "treasury", "Treasury auction", (), 1, timedelta(hours=72)),
)}

_LINKS = {
    "cpi": "https://www.bls.gov/cpi/", "payrolls": "https://www.bls.gov/ces/",
    "ppi": "https://www.bls.gov/ppi/", "jolts": "https://www.bls.gov/jlt/",
    "gdp": "https://www.bea.gov/data/gdp/gross-domestic-product",
    "pce": "https://www.bea.gov/data/personal-consumption-expenditures-price-index",
    "fomc_statement": "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",
    "fomc_minutes": "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",
    "auction": "https://fiscaldata.treasury.gov/datasets/treasury-securities-auctions-data/",
}
_ICS_RELEASES = {"Consumer Price Index": "cpi", "Employment Situation": "payrolls",
                 "Producer Price Index": "ppi", "Job Openings and Labor Turnover Survey": "jolts"}
# A BLS release covers the latest month that ended at least this many days earlier.
_LAG_DAYS = {"cpi": 1, "payrolls": 1, "ppi": 1, "jolts": 28}
_MONTHS = list(_cal.month_name)[1:]
_ABBR = list(_cal.month_abbr)[1:]


# --- transport ---------------------------------------------------------------

def _user_agent() -> str:
    from src.ingest import sec
    return os.environ.get("SEC_USER_AGENT", sec.UA)


def httpx_get(url: str, params: dict | None = None, json: dict | None = None) -> str | dict:
    """Default `fetch`: GET (POST when `json` is given) with the platform User-Agent."""
    import httpx
    resp = httpx.request("POST" if json is not None else "GET", url, params=params, json=json,
                         headers={"User-Agent": _user_agent()}, timeout=30.0, follow_redirects=True)
    resp.raise_for_status()
    if "json" in resp.headers.get("content-type", ""):
        return resp.json()
    return resp.text


def _as_json(payload) -> dict:
    return _json.loads(payload) if isinstance(payload, (str, bytes)) else payload


# --- small helpers -------------------------------------------------------------

def _utc_naive(d: date, t: time) -> datetime:
    return datetime.combine(d, t, tzinfo=_ET).astimezone(_UTC).replace(tzinfo=None)


def _to_naive_utc(dt: datetime) -> datetime:
    return dt.astimezone(_UTC).replace(tzinfo=None) if dt.tzinfo else dt


def _rnd(x: float | Decimal, nd: int) -> float:
    """Round half up on the decimal representation, so 7.335 reads 7.34; -0.0 reads 0.0."""
    q = Decimal(repr(x) if isinstance(x, float) else x).quantize(Decimal(1).scaleb(-nd), ROUND_HALF_UP)
    return float(q) + 0.0


def _pct(new: float, old: float) -> float:
    return (new / old - 1) * 100


def _month_name(period: str) -> str:
    return _MONTHS[int(period[5:7]) - 1]


def _prev_month(period: str) -> str:
    y, m = int(period[:4]), int(period[5:7])
    return f"{y - 1}-12" if m == 1 else f"{y}-{m - 1:02d}"


def _month_back(period: str, n: int) -> str:
    y, m = int(period[:4]), int(period[5:7])
    t = y * 12 + m - 1 - n
    return f"{t // 12}-{t % 12 + 1:02d}"


def _link(release: str) -> list[Link]:
    url = _LINKS[release]
    return [Link(url, url.split("/")[2].removeprefix("www."))]


def _scheduled(key: str, period: str, at: datetime, title: str, **meta) -> Item:
    rel = RELEASES[key]
    return Item(id=item_id(rel.source, f"{key}:{period}"), kind="macro", symbols=[],
                occurred_at=at, title=title, summary="", source=rel.source, links=_link(key),
                importance=rel.importance, author="template",
                meta={"status": "scheduled", "release": key, "period": period, **meta})


def _released(s: Item, title: str, figures: dict | None = None) -> Item:
    meta = {k: v for k, v in s.meta.items() if k != "figures"}
    meta["status"] = "released"
    if figures:
        meta["figures"] = figures
    return Item(id=s.id, kind="macro", symbols=[], occurred_at=s.occurred_at, title=title,
                summary="", source=s.source, links=s.links, importance=s.importance,
                author="template", meta=meta)


# --- BLS -------------------------------------------------------------------

def _bls_values(payload) -> dict[str, dict[str, float]]:
    """{series id: {"YYYY-MM": value}}; footnote-only or '-' values are absent."""
    out: dict[str, dict[str, float]] = {}
    for s in _as_json(payload)["Results"]["series"]:
        vals = {}
        for d in s["data"]:
            if re.fullmatch(r"M(0[1-9]|1[0-2])", d["period"]):
                try:
                    vals[f"{d['year']}-{d['period'][1:]}"] = float(d["value"])
                except ValueError:
                    continue
        out[s["seriesID"]] = vals
    return out


def _bls_series(payload, series_id: str, *periods: str) -> list[float] | None:
    vals = _bls_values(payload).get(series_id, {})
    got = [vals.get(p) for p in periods]
    return None if any(v is None for v in got) else got


def parse_cpi(payload, scheduled: Item) -> Item | None:
    ref = scheduled.meta["ref"]
    head, core = RELEASES["cpi"].series
    cur = _bls_series(payload, head, ref, _prev_month(ref), _month_back(ref, 2))
    cor = _bls_series(payload, core, ref, _prev_month(ref))
    nsa = _bls_series(payload, CPI_NSA, ref, _month_back(ref, 12))
    if cur is None or cor is None or nsa is None:
        return None
    now, prev, prev2 = cur
    mm, pmm = _rnd(_pct(now, prev), 1), _rnd(_pct(prev, prev2), 1)
    yy = _rnd(_pct(nsa[0], nsa[1]), 1)
    title = f"CPI {mm:+.1f}% m/m, {yy:.1f}% y/y in {_month_name(ref)} (prior {pmm:+.1f}% m/m)"
    return _released(scheduled, title, {"mm": mm, "yy": yy, "pmm": pmm,
                                        "core_mm": _rnd(_pct(cor[0], cor[1]), 1)})


def parse_payrolls(payload, scheduled: Item) -> Item | None:
    ref = scheduled.meta["ref"]
    jobs, rate = RELEASES["payrolls"].series
    lv = _bls_series(payload, jobs, ref, _prev_month(ref), _month_back(ref, 2))
    un = _bls_series(payload, rate, ref)
    if lv is None or un is None:
        return None
    d, pd = round(lv[0] - lv[1]), round(lv[1] - lv[2])
    u = _rnd(un[0], 1)
    title = f"Payrolls {d:+,}k in {_month_name(ref)}, unemployment {u:.1f}% (prior {pd:+,}k)"
    return _released(scheduled, title, {"change_k": d, "unemployment": u, "prior_change_k": pd})


def parse_ppi(payload, scheduled: Item) -> Item | None:
    ref = scheduled.meta["ref"]
    v = _bls_series(payload, RELEASES["ppi"].series[0], ref, _prev_month(ref), _month_back(ref, 2))
    if v is None:
        return None
    mm, pmm = _rnd(_pct(v[0], v[1]), 1), _rnd(_pct(v[1], v[2]), 1)
    title = f"PPI final demand {mm:+.1f}% m/m in {_month_name(ref)} (prior {pmm:+.1f}%)"
    return _released(scheduled, title, {"mm": mm, "pmm": pmm})


def parse_jolts(payload, scheduled: Item) -> Item | None:
    ref = scheduled.meta["ref"]
    v = _bls_series(payload, RELEASES["jolts"].series[0], ref, _prev_month(ref))
    if v is None:
        return None
    o, po = _rnd(Decimal(repr(v[0])) / 1000, 2), _rnd(Decimal(repr(v[1])) / 1000, 2)   # thousands
    title = f"Job openings {o:.2f}M in {_month_name(ref)} (prior {po:.2f}M)"
    return _released(scheduled, title, {"openings": o, "prior": po})


def _bls_fetch(due: list[Item], fetch) -> dict:
    """One BLS request for every due BLS release's series (the API's quota counts requests)."""
    series: list[str] = []
    for it in due:
        key = it.meta["release"]
        for sid in RELEASES[key].series + ((CPI_NSA,) if key == "cpi" else ()):
            if sid not in series:
                series.append(sid)
    years = [int(it.meta["ref"][:4]) for it in due]
    body = {"seriesid": series, "startyear": str(min(years) - 1), "endyear": str(max(years))}
    key = os.environ.get("BLS_API_KEY", "").strip()
    if key:
        body["registrationkey"] = key
    return _as_json(fetch(BLS_V2 if key else BLS_V1, None, json=body))


# --- BEA -------------------------------------------------------------------

def _bea_values(payload, line: int) -> tuple[dict[str, float], str | None]:
    res = _as_json(payload).get("BEAAPI", {}).get("Results", {})
    vals = {}
    for r in res.get("Data", []) if isinstance(res, dict) else []:
        if str(r.get("LineNumber")) == str(line):
            try:
                vals[r["TimePeriod"]] = float(str(r["DataValue"]).replace(",", ""))
            except ValueError:
                continue
    return vals, res.get("UTCProductionTime") if isinstance(res, dict) else None


def _bea_current(produced: str | None, scheduled: Item) -> bool:
    """False when the data was produced before the release day began (00:00 Eastern): a
    revised quarter or month already has a value, and that value is the previous vintage's.
    Unknown time passes."""
    if not produced:
        return True
    try:
        made = datetime.fromisoformat(produced.rstrip("Z"))
    except ValueError:
        return True
    day = scheduled.occurred_at.replace(tzinfo=_UTC).astimezone(_ET).date()
    return made >= _utc_naive(day, time(0))


def _prev_quarter(q: str) -> str:
    y, n = int(q[:4]), int(q[5])
    return f"{y - 1}Q4" if n == 1 else f"{y}Q{n - 1}"


def parse_gdp(payload, scheduled: Item) -> Item | None:
    q = scheduled.meta["ref"]
    vals, produced = _bea_values(payload, 1)
    if q not in vals or _prev_quarter(q) not in vals or not _bea_current(produced, scheduled):
        return None
    v, p = _rnd(vals[q], 1), _rnd(vals[_prev_quarter(q)], 1)
    est = scheduled.meta.get("estimate", "advance")
    title = f"Real GDP {v:+.1f}% annualized in Q{q[5]} {q[:4]}, {est} estimate (prior {p:+.1f}%)"
    return _released(scheduled, title, {"growth": v, "prior": p})


def parse_pce(payload, scheduled: Item) -> Item | None:
    ref = scheduled.meta["ref"]
    tp = lambda p: f"{p[:4]}M{p[5:]}"  # noqa: E731 - "2026-09" -> BEA's "2026M09"
    head, core = _bea_values(payload, 1), _bea_values(payload, 25)
    if (any(tp(p) not in head[0] or tp(p) not in core[0] for p in (ref, _prev_month(ref)))
            or not _bea_current(head[1], scheduled)):
        return None
    mm = _rnd(_pct(head[0][tp(ref)], head[0][tp(_prev_month(ref))]), 1)
    cmm = _rnd(_pct(core[0][tp(ref)], core[0][tp(_prev_month(ref))]), 1)
    title = f"PCE prices {mm:+.1f}% m/m, core {cmm:+.1f}% m/m in {_month_name(ref)}"
    return _released(scheduled, title, {"mm": mm, "core_mm": cmm})


def _bea_fetch(key: str, scheduled: Item, fetch, api_key: str) -> dict:
    ref = scheduled.meta["ref"]
    year = int(ref[:4])
    table, freq = ("T10101", "Q") if key == "gdp" else ("T20804", "M")
    params = {"UserID": api_key, "method": "GetData", "datasetname": "NIPA", "TableName": table,
              "Frequency": freq, "Year": f"{year - 1},{year}", "ResultFormat": "JSON"}
    return _as_json(fetch(BEA_API, params))


# --- the Fed ---------------------------------------------------------------

_FRAC = r"\d+(?:-\d+/\d+|/\d+)?"
_RANGE = re.compile(
    rf"decided to (raise|lower|maintain) the target range for the federal funds rate"
    rf"(?: by {_FRAC} percentage points?)? (at|to) ({_FRAC}) to ({_FRAC}) percent")


def _rate(tok: str) -> float:
    whole, _, frac = tok.partition("-") if "-" in tok else ("", "", tok)
    if "/" in frac:
        n, d = frac.split("/")
        return float(whole or 0) + int(n) / int(d)
    return float(frac)


def _plain(markup: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", markup))).strip()


def parse_fomc_statement(payload, scheduled: Item) -> Item | None:
    m = _RANGE.search(_plain(payload))
    if not m:
        return _released(scheduled, "FOMC statement released")
    verb, prep, lo, hi = m.group(1), m.group(2), _rate(m.group(3)), _rate(m.group(4))
    word = {"raise": "raises", "lower": "cuts", "maintain": "holds"}[verb]
    title = f"FOMC {word} target range {prep} {lo:.2f}–{hi:.2f}%"
    return _released(scheduled, title, {"low": lo, "high": hi})


def _minutes_meeting_dates(feed: str):
    """Meeting end dates of the minutes the feed lists, from titles such as
    'Minutes of the Federal Open Market Committee, September 15-16, 2026'."""
    for t in re.findall(r"<title>(.*?)</title>", html.unescape(feed)):
        m = re.match(r"Minutes of the Federal Open Market Committee, ([A-Z][a-z]+) (\d+)[-–](\d+), (\d{4})$", t)
        if m and m.group(1) in _MONTHS:
            yield date(int(m.group(4)), _MONTHS.index(m.group(1)) + 1, int(m.group(3)))


def parse_fomc_minutes(payload, scheduled: Item) -> Item | None:
    meeting = date.fromisoformat(scheduled.meta["period"])
    if meeting not in set(_minutes_meeting_dates(payload)):
        return None
    return _released(scheduled, f"Minutes of the {_ABBR[meeting.month - 1]} {meeting.day} FOMC meeting released")


# --- Treasury --------------------------------------------------------------

def _num(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def parse_auction(payload, scheduled: Item) -> Item | None:
    for r in _as_json(payload).get("data", []):
        if (r.get("cusip") == scheduled.meta["cusip"]
                and r.get("auction_date") == scheduled.meta["auction_date"]):
            y, b = _num(r.get("high_yield")), _num(r.get("bid_to_cover_ratio"))
            if y is None or b is None:
                return None
            y, b = _rnd(y, 3), _rnd(b, 2)
            title = f"{r['security_term']} {r['security_type']} auction: high yield {y:.3f}%, bid-to-cover {b:.2f}"
            return _released(scheduled, title, {"high_yield": y, "bid_to_cover": b})
    return None


PARSERS = {"cpi": parse_cpi, "payrolls": parse_payrolls, "ppi": parse_ppi, "jolts": parse_jolts,
           "gdp": parse_gdp, "pce": parse_pce, "fomc_statement": parse_fomc_statement,
           "fomc_minutes": parse_fomc_minutes, "auction": parse_auction}


# --- calendar --------------------------------------------------------------

def _ics_events(ics: str):
    """(summary, naive Eastern datetime) of each VEVENT; timed events only."""
    text = re.sub(r"\r?\n[ \t]", "", ics)
    for block in re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", text, re.S):
        summary = re.search(r"^SUMMARY:(.*)$", block, re.M)
        start = re.search(r"^DTSTART[^:]*:(\d{8}T\d{6})\s*$", block, re.M)
        if summary and start:
            yield summary.group(1).strip(), datetime.strptime(start.group(1), "%Y%m%dT%H%M%S")


def _bls_ref(key: str, released: date) -> str:
    """The reference month a BLS release dated `released` covers."""
    month = released.replace(day=1)
    while True:
        month = (month - timedelta(days=1)).replace(day=1)       # a month earlier
        end = month.replace(day=_cal.monthrange(month.year, month.month)[1])
        if end <= released - timedelta(days=_LAG_DAYS[key]):
            return f"{month.year}-{month.month:02d}"


def _bls_calendar(fetch, lo: date, hi: date) -> list[Item]:
    out = []
    for summary, local in _ics_events(fetch(BLS_ICS)):
        key = _ICS_RELEASES.get(summary)
        if key is None or not lo <= local.date() < hi:
            continue
        ref = _bls_ref(key, local.date())
        out.append(_scheduled(key, ref, _utc_naive(local.date(), local.time()),
                              f"{RELEASES[key].name}, {_month_name(ref)} {ref[:4]}", ref=ref))
    return out


_BEA_ROW = re.compile(r'release-date">([^<]+)</div>\s*<small[^>]*>([^<]+)</small>.*?'
                      r'release-title[^>]*>\s*([^<]+?)\s*</td>', re.S)
_ORD = {"1st": "Q1", "2nd": "Q2", "3rd": "Q3", "4th": "Q4"}


def _bea_calendar(fetch, lo: date, hi: date) -> list[Item]:
    page = fetch(BEA_SCHEDULE)
    year_m = re.search(r"Year (\d{4})", page)
    if not year_m:
        return []
    out = []
    for day, clock, title in _BEA_ROW.findall(page):
        title = html.unescape(title)
        try:
            d = datetime.strptime(f"{day.strip()} {year_m.group(1)}", "%B %d %Y").date()
            t = datetime.strptime(clock.strip(), "%I:%M %p").time()
        except ValueError:
            continue
        if not lo <= d < hi:
            continue
        at = _utc_naive(d, t)
        gdp = re.match(r"GDP \((Advance|Second|Third) Estimate\)[^,]*, (\d)(?:st|nd|rd|th) Quarter (\d{4})", title)
        pio = re.match(r"Personal Income and Outlays, ([A-Z][a-z]+) (\d{4})", title)
        if gdp:
            ref, est = f"{gdp.group(3)}Q{gdp.group(2)}", gdp.group(1).lower()
            out.append(_scheduled("gdp", f"{ref}:{est}", at, f"Gross domestic product, Q{gdp.group(2)} "
                                  f"{gdp.group(3)} ({est} estimate)", ref=ref, estimate=est))
        elif pio and pio.group(1) in _MONTHS:
            ref = f"{pio.group(2)}-{_MONTHS.index(pio.group(1)) + 1:02d}"
            out.append(_scheduled("pce", ref, at, f"Personal income and outlays, {pio.group(1)} {pio.group(2)}",
                                  ref=ref))
    return out


def _fomc_calendar(fetch, lo: date, hi: date) -> list[Item]:
    page = fetch(FOMC_CALENDAR)
    out = []
    for panel in re.split(r'<h4><a id="\d+">', page)[1:]:
        year_m = re.match(r"(\d{4}) FOMC Meetings", panel)
        if not year_m:
            continue
        year = int(year_m.group(1))
        for row in re.split(r"(?=fomc-meeting__month)", panel)[1:]:
            head = re.match(r"fomc-meeting__month[^>]*><strong>([A-Za-z]+)</strong>.*?"
                            r"fomc-meeting__date[^>]*>([^<]+)<", row, re.S)
            if not head:
                continue
            month, days = head.groups()
            m = re.match(r"(\d+)(?:-(\d+))?", days.strip())
            if month not in _MONTHS or not m:
                continue
            first, last = int(m.group(1)), int(m.group(2) or m.group(1))
            mi = _MONTHS.index(month) + 1
            end = date(year, mi, last) if last >= first else (
                date(year + (mi == 12), mi % 12 + 1, last))
            statement_at = _utc_naive(end, time(14, 0))
            minutes_day = end + timedelta(days=21)
            rel = re.search(r"Released ([A-Z][a-z]+) (\d+), (\d{4})", row)
            if rel and rel.group(1) in _MONTHS:
                minutes_day = date(int(rel.group(3)), _MONTHS.index(rel.group(1)) + 1, int(rel.group(2)))
            label = f"{_ABBR[end.month - 1]} {end.day}"
            if lo <= end < hi:
                out.append(_scheduled("fomc_statement", end.isoformat(), statement_at,
                                      f"FOMC statement, {label}"))
            if lo <= minutes_day < hi:
                out.append(_scheduled("fomc_minutes", end.isoformat(), _utc_naive(minutes_day, time(14, 0)),
                                      f"Minutes of the {label} FOMC meeting"))
    return out


_COUPON = ("Note", "Bond", "TIPS")


def _auction_calendar(fetch, lo: date, hi: date) -> list[Item]:
    params = {"filter": f"auction_date:gte:{lo.isoformat()},auction_date:lt:{hi.isoformat()}",
              "sort": "auction_date", "page[size]": "200"}
    out = []
    for r in _as_json(fetch(UPCOMING, params)).get("data", []):
        if r.get("security_type") not in _COUPON:
            continue                                  # bills are weekly noise
        d = date.fromisoformat(r["auction_date"])
        out.append(_scheduled("auction", f"{r['cusip']}:{r['auction_date']}", _utc_naive(d, time(13, 0)),
                              f"{r['security_term']} {r['security_type']} auction",
                              cusip=r["cusip"], auction_date=r["auction_date"]))
    return out


def refresh_calendar(ch, today: date, fetch=httpx_get) -> int:
    """Write scheduled items for the next 45 days from the four agency calendars. A source
    that fails is logged and skipped; items already released are left alone."""
    lo, hi = today, today + timedelta(days=CALENDAR_DAYS)
    found: list[Item] = []
    failed = 0
    for name, build in (("bls", _bls_calendar), ("bea", _bea_calendar),
                        ("fed", _fomc_calendar), ("treasury", _auction_calendar)):
        try:
            found += build(fetch, lo, hi)
        except Exception as exc:  # noqa: BLE001 - one agency down must not hide the others
            failed += 1
            _log.warning("news macro calendar: %s failed: %s", name, type(exc).__name__)
    if not found:
        raise RuntimeError(f"news macro calendar: no releases found ({failed} of 4 sources failed)")
    released = {i.id for i in news_items.read_items(
        ch, kinds=("macro",), since=_utc_naive(lo, time(0)) - timedelta(days=1),
        until=_utc_naive(hi, time(0)) + timedelta(days=1), limit=5000) if i.meta.get("status") == "released"}
    return news_items.write_items(ch, [i for i in found if i.id not in released])


def calendar(ch, start: date, end: date) -> list[Item]:
    """The macro items (scheduled, and released ones sharing the same id) from `start` to `end`
    inclusive, by release time (naive UTC), soonest first."""
    got = news_items.read_items(ch, kinds=("macro",), since=datetime.combine(start, time(0)),
                                until=datetime.combine(end + timedelta(days=1), time(0)), limit=5000)
    return sorted(got, key=lambda i: (i.occurred_at, i.id))


# --- run -------------------------------------------------------------------

#: A release missed in its window (an outage, a source down) is tried again once a
#: day for this long; it used to stay "scheduled" for good.
MISSED_FOR = timedelta(days=60)
MISSED_HOUR = 13   # UTC
#: The job is due every five minutes, and starts late when the lane is busy: the
#: hour's first run is any in its first five minutes, not only one at minute 0.
TICK_MINUTES = 5


def _worth_trying(it: Item, now: datetime) -> bool:
    """Every tick for the first 30 minutes after the release time, then hourly."""
    return now - it.occurred_at < RETRY_EVERY_TICK or now.minute < TICK_MINUTES


def run(ch, now: datetime, fetch=httpx_get) -> int:
    """Try the scheduled items that came due within their window (6 hours; 72 for auctions):
    fetch, parse and, when the numbers are out, write the released item over it. Returns the
    number released (0 is a normal, successful run). A failed fetch or a release not out yet
    leaves the item scheduled; it is retried every tick for 30 minutes and then hourly, which
    keeps a keyless BLS client (25 requests a day) inside its quota. All due BLS releases
    share one request per tick."""
    now = _to_naive_utc(now)
    missed = now.hour == MISSED_HOUR and now.minute < TICK_MINUTES
    recent = news_items.read_items(
        ch, kinds=("macro",),
        since=now - (MISSED_FOR if missed else max(r.window for r in RELEASES.values())),
        until=now + timedelta(seconds=1), limit=5000)
    due = []
    for it in recent:
        rel = RELEASES.get(it.meta.get("release", ""))
        if (rel and it.meta.get("status") == "scheduled"
                and (missed or now - it.occurred_at <= rel.window) and _worth_trying(it, now)):
            due.append(it)
    bea_key = os.environ.get("BEA_API_KEY", "").strip()
    global _BEA_KEY_WARNED
    if not bea_key and not _BEA_KEY_WARNED and any(i.meta["release"] in ("gdp", "pce") for i in due):
        _BEA_KEY_WARNED = True
        _log.warning("news macro: BEA_API_KEY is not set; BEA releases stay scheduled")
    pairs: list = []
    out = _resolve(due, fetch, bea_key, {}, pairs)
    written = news_items.write_items(ch, out)
    _write_observations(ch, pairs)
    return written


def _write_observations(ch, pairs: list) -> None:
    """The released items' values as macro series observations (src/ingest/macro_series.py),
    from the payloads already fetched. A failure here is logged and never touches the news."""
    try:
        from src.ingest import macro_series
        for it, payload in pairs:
            macro_series.write_release(ch, it, payload)
    except Exception as exc:  # noqa: BLE001
        _log.warning("news macro: observations not written: %s", type(exc).__name__)


def _resolve(due: list[Item], fetch, bea_key: str, memo: dict, pairs: list | None = None) -> list[Item]:
    """Fetch and parse each scheduled item; the released ones. A failed source or a release that
    is not out leaves the item out. All BLS items share one request. BEA needs `bea_key`.
    `pairs`, when given, collects (released item, payload) for the macro series."""
    out = []
    bls_due = [i for i in due if RELEASES[i.meta["release"]].source == "bls"]
    if bls_due and "bls" not in memo:
        try:
            memo["bls"] = _bls_fetch(bls_due, fetch)
        except Exception as exc:  # noqa: BLE001
            _log.warning("news macro: BLS fetch failed: %s", type(exc).__name__)
            due = [i for i in due if i not in bls_due]
    for it in sorted(due, key=lambda i: i.occurred_at):
        key = it.meta["release"]
        if RELEASES[key].source == "bea" and not bea_key:
            continue
        try:
            payload = _payload(key, it, fetch, bea_key, memo)
            released = PARSERS[key](payload, it)
        except Exception as exc:  # noqa: BLE001 - one release must not stop the others
            _log.warning("news macro: %s %s failed: %s", key, it.meta.get("period"), type(exc).__name__)
            continue
        if released is not None:
            out.append(released)
            if pairs is not None:
                pairs.append((released, payload))
    return out


def _payload(key: str, it: Item, fetch, bea_key: str, memo: dict):
    rel = RELEASES[key]
    if rel.source == "bls":
        return memo["bls"]
    if rel.source == "bea":
        return _bea_fetch(key, it, fetch, bea_key)
    if key == "fomc_statement":
        return fetch(FED_STATEMENT.format(d=it.meta["period"].replace("-", "")))
    if key == "fomc_minutes":
        if "feed" not in memo:
            memo["feed"] = fetch(FED_FEED)
        return memo["feed"]
    if "auctions" not in memo:                       # one query serves every due auction
        day = date.fromisoformat(it.meta["auction_date"])
        memo["auctions"] = fetch(AUCTIONS, {
            "filter": f"auction_date:gte:{(day - timedelta(days=3)).isoformat()}",
            "sort": "-auction_date", "page[size]": "200",
            "fields": "cusip,security_type,security_term,auction_date,high_yield,bid_to_cover_ratio"})
    return memo["auctions"]


# --- backfill --------------------------------------------------------------

def _auction_history(fetch, lo: date, hi: date) -> tuple[list[Item], dict]:
    """Past coupon auctions in [lo, hi) from fiscaldata's results table, as scheduled items (the
    same ids the live calendar uses), and the payload they were built from."""
    params = {"filter": f"auction_date:gte:{lo.isoformat()},auction_date:lt:{hi.isoformat()}",
              "sort": "auction_date", "page[size]": "10000",
              "fields": "cusip,security_type,security_term,auction_date,high_yield,bid_to_cover_ratio"}
    payload = _as_json(fetch(AUCTIONS, params))
    out = []
    for r in payload.get("data", []):
        if r.get("security_type") not in _COUPON:
            continue
        d = date.fromisoformat(r["auction_date"])
        out.append(_scheduled("auction", f"{r['cusip']}:{r['auction_date']}", _utc_naive(d, time(13, 0)),
                              f"{r['security_term']} {r['security_type']} auction",
                              cusip=r["cusip"], auction_date=r["auction_date"]))
    return out, payload


def _memoised(fetch):
    """`fetch` that answers an identical request once (BLS and BEA calls repeat across items)."""
    seen: dict = {}

    def get(url, params=None, json=None):
        k = (url, _json.dumps(params, sort_keys=True), _json.dumps(json, sort_keys=True))
        if k not in seen:
            seen[k] = fetch(url, params, json=json)
        return seen[k]
    return get


def backfill(ch, start: date, end: date, fetch=httpx_get) -> int:
    """Write the released macro items for releases dated `start` to `end` inclusive. Past release
    dates come from BLS's iCalendar (its year), the FOMC calendar page (its listed years),
    BEA's schedule page (the current year only, and only with BEA_API_KEY set) and fiscaldata's
    auction results; each item is then fetched and parsed as in `run`, whatever its window. The
    ids match the live ones, so a run is idempotent. A source that fails is logged and skipped;
    the figures are the sources' current vintage. Returns the number of items written."""
    lo, hi = start, end + timedelta(days=1)
    fetch = _memoised(fetch)
    bea_key = os.environ.get("BEA_API_KEY", "").strip()
    memo: dict = {}
    found: list[Item] = []
    builders = [("bls", _bls_calendar), ("fed", _fomc_calendar)]
    if bea_key:
        builders.append(("bea", _bea_calendar))
    else:
        _log.warning("news macro backfill: BEA_API_KEY is not set; BEA releases skipped")
    for name, build in builders:
        try:
            found += build(fetch, lo, hi)
        except Exception as exc:  # noqa: BLE001 - one agency down must not hide the others
            _log.warning("news macro backfill: %s calendar failed: %s", name, type(exc).__name__)
    try:
        auctions, memo["auctions"] = _auction_history(fetch, lo, hi)
        found += auctions
    except Exception as exc:  # noqa: BLE001
        _log.warning("news macro backfill: treasury failed: %s", type(exc).__name__)
    pairs: list = []
    written = news_items.write_items(ch, _resolve(found, fetch, bea_key, memo, pairs))
    _write_observations(ch, pairs)
    return written
