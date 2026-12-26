"""Yahoo Finance EOD adapter: raw fetch + pure parse (an `eod.EodProvider`).

    GET https://query1.finance.yahoo.com/v8/finance/chart/{symbol}
        ?period1=<epoch>&period2=<epoch>&interval=1d&events=div,split
    -> {"chart":{"result":[{"timestamp":[...],
                            "indicators":{"quote":[{open,high,low,close,volume}],
                                          "adjclose":[{"adjclose":[...]}]}}]}}

Chosen because it needs no account and returns full daily OHLCV plus a real
adjusted close and corporate actions — enough to unblock EOD history, moving
averages and every price-derived metric.

LICENSING: registered `redistributable=False`. Yahoo's terms grant no
redistribution right, so this is usable for internal serving and gated out of
anything sold onward. A redistributable product needs a licensed feed
(Databento's 24-hour delayed redistribution or an EODHD/QUODD agreement); that
adapter registers `redistributable=True` and nothing else has to change.

NOTE: `range=max` silently downsamples — AAPL returns ~168 quarterly bars rather
than daily. Always request an explicit period1/period2 window with interval=1d.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta

BASE = "https://query1.finance.yahoo.com/v8/finance/chart/"

#: Yahoo serves an empty body to obviously-scripted clients; identify as a
#: browser-ish client but do not pretend to be a specific real browser build.
UA = "Mozilla/5.0 (compatible; findata/0.1; +eod-ingest)"

#: How far back a full-history request reaches. 1970 is before any listing, so
#: Yahoo returns everything it holds.
_EPOCH_START = int(datetime(1970, 1, 2, tzinfo=UTC).timestamp())

#: Politeness between requests; Yahoo publishes no documented rate limit, so
#: this is deliberately conservative rather than tuned to the edge of failure.
REQUEST_DELAY_SECONDS = 0.4

_MAX_ATTEMPTS = 3

#: How many trailing days a daily run requests.
#:
#: The window is what heals gaps: a run recovers any hole shorter than this, so
#: it needs to exceed the longest plausible outage rather than the longest
#: weekend. Raise it via the env for a one-off catch-up after a longer failure —
#: this job was down for 26 days and 10 was not enough to close what it left.
EOD_WINDOW_DAYS = int(os.environ.get("EOD_WINDOW_DAYS", "10"))

# A rate limit is not a network blip. Yahoo answers 429 for tens of seconds, so
# the generic 1.5s/3s/4.5s ladder burns all three attempts inside five seconds
# and reports failure while the limit is still in force. Backing off in tens of
# seconds is the difference between a symbol recovering and a run losing it.
_RATE_LIMIT_BACKOFF_SECONDS = (5.0, 20.0, 60.0)


def _window(as_of: str, full_history: bool) -> tuple[int, int]:
    """(period1, period2) epochs for a request.

    A daily run still asks for a short trailing window rather than a single day:
    a market holiday or a late correction would otherwise leave a permanent hole.
    """
    end = datetime.fromisoformat(as_of).replace(tzinfo=UTC) + timedelta(days=1)
    if full_history:
        return _EPOCH_START, int(end.timestamp())
    return int((end - timedelta(days=EOD_WINDOW_DAYS)).timestamp()), int(end.timestamp())


def build_url(symbol: str, as_of: str, full_history: bool) -> str:
    p1, p2 = _window(as_of, full_history)
    return (f"{BASE}{symbol.upper()}?period1={p1}&period2={p2}"
            f"&interval=1d&events=div%2Csplit")


def _get(symbol: str, as_of: str, full_history: bool) -> str:
    url = build_url(symbol, as_of, full_history)
    last: Exception | None = None
    for attempt in range(_MAX_ATTEMPTS):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=30) as r:
                body = r.read().decode("utf-8", "replace")
            time.sleep(REQUEST_DELAY_SECONDS)
            return body
        except urllib.error.HTTPError as e:
            # 404 means "no such symbol" — a fact, not a transient failure.
            if e.code == 404:
                return json.dumps({"chart": {"result": None, "error": "not found"}})
            last = e
            if e.code == 429:
                time.sleep(_RATE_LIMIT_BACKOFF_SECONDS[min(attempt, len(_RATE_LIMIT_BACKOFF_SECONDS) - 1)])
                continue
        except Exception as e:  # noqa: BLE001 - network flakiness is expected
            last = e
        time.sleep(1.5 * (attempt + 1))
    raise last if last else RuntimeError("yahoo eod fetch failed")


def session_closed(day: str, now: datetime | None = None) -> bool:
    """Whether the US session dated `day` is over (16:30 New York, a margin
    past the close). A bar for an open session is an intraday print."""
    from zoneinfo import ZoneInfo

    ny = (now or datetime.now(UTC)).astimezone(ZoneInfo("America/New_York"))
    today = ny.date().isoformat()
    return day < today or (day == today and (ny.hour, ny.minute) >= (16, 30))


def parse_yahoo_json(doc: dict, symbol: str, now: datetime | None = None) -> list[dict]:
    """Chart payload -> canonical EOD rows. Pure, so it is fixture-testable.

    Yahoo pads its arrays with nulls for sessions it has no data for (halts,
    partial days). A row is emitted only when a close exists — a bar with no
    close is not a bar, and inserting zero would corrupt every derived metric.

    Nor is a bar for a session still trading: Yahoo serves today's bar live,
    and a run that ran past the open (a slow completion run, 28 September)
    stored 2,356 intraday prints as closes. Such a bar is dropped; the next
    run takes it once the session has closed.
    """
    chart = (doc or {}).get("chart") or {}
    results = chart.get("result")
    if not results:
        return []
    r = results[0] or {}
    stamps = r.get("timestamp") or []
    indicators = r.get("indicators") or {}
    quote = (indicators.get("quote") or [{}])[0] or {}
    adj_list = (indicators.get("adjclose") or [{}])[0] or {}

    opens = quote.get("open") or []
    highs = quote.get("high") or []
    lows = quote.get("low") or []
    closes = quote.get("close") or []
    vols = quote.get("volume") or []
    adjs = adj_list.get("adjclose") or []

    def at(seq, i):
        return seq[i] if i < len(seq) else None

    # When the payload was taken decides whether its last bar is final, not
    # when it is parsed. A response fetched at 10:01 New York carries that
    # morning's bar; parsed the next day (a reload, a reparse), the old test
    # judged the session over and stored the 10:01 price as the close. CRDO's
    # 7 October close was stored as 211.34 that way, against an actual 220.01.
    meta = r.get("meta") or {}
    snap = meta.get("regularMarketTime")
    # The session's own end, where the payload states it: on a half day the
    # market closes at 13:00, and a 16:00 rule took the final price for an
    # intraday one (24 December 2026: a bar for 1,163 of ~14,700 symbols).
    ends = ((meta.get("currentTradingPeriod") or {}).get("regular") or {}).get("end")
    snapshot_closed = None
    if isinstance(snap, (int, float)):
        from zoneinfo import ZoneInfo

        ny = datetime.fromtimestamp(snap, UTC).astimezone(ZoneInfo("America/New_York"))
        snap_day, after_close = ny.date().isoformat(), (ny.hour, ny.minute) >= (16, 0)
        if isinstance(ends, (int, float)):
            end = datetime.fromtimestamp(ends, UTC).astimezone(ZoneInfo("America/New_York"))
            after_close = after_close or (end.date() == ny.date() and snap >= ends)

        def snapshot_closed(day: str) -> bool:
            return day < snap_day or (day == snap_day and after_close)

    rows: list[dict] = []
    for i, ts in enumerate(stamps):
        close = at(closes, i)
        if close is None:
            continue
        day = datetime.fromtimestamp(ts, UTC).date().isoformat()
        if snapshot_closed is not None and not snapshot_closed(day):
            continue
        if not session_closed(day, now):
            continue
        adj = at(adjs, i)
        volume = at(vols, i)
        rows.append({
            "symbol": symbol.upper(),
            # Yahoo stamps each bar at the session open in exchange time; UTC
            # is what the rest of the pipeline stores.
            "dt": datetime.fromtimestamp(ts, UTC).date().isoformat(),
            "open": at(opens, i),
            "high": at(highs, i),
            "low": at(lows, i),
            "close": close,
            "volume": int(volume) if volume is not None else 0,
            # Fall back to close when Yahoo omits adjclose, so the column is
            # always populated; it means "unadjusted", not "missing".
            "adj_close": adj if adj is not None else close,
            "source": "yahoo",
        })
    return rows


def settled(text: str, now: datetime | None = None) -> bool:
    """Whether a stored payload's newest session yields a bar.

    Yahoo stamps a session as soon as it closes, but for an hour or more after
    it can serve the bar with a null close (NVDA at 01:57 UTC on 4 November
    2026, `meta` already at 206.69). Such a payload, or one taken while the
    session still traded, is unsettled: a later run should fetch it again.
    A payload with no bars at all has nothing to wait for.
    """
    try:
        doc = json.loads(text)
    except ValueError:
        return True
    results = ((doc or {}).get("chart") or {}).get("result") or []
    stamps = (results[0] or {}).get("timestamp") if results else None
    if not stamps:
        return True
    last = datetime.fromtimestamp(stamps[-1], UTC).date().isoformat()
    return any(r["dt"] == last for r in parse_yahoo_json(doc, "_", now))


def fetch_raw(symbol: str, as_of: str, full_history: bool) -> str:
    return _get(symbol, as_of, full_history)


def parse(text: str, symbol: str) -> list[dict]:
    try:
        doc = json.loads(text)
    except ValueError:
        return []
    return parse_yahoo_json(doc, symbol)
