"""What officials hold and trade: fetch their disclosures, read them, and
rebuild the portfolio they add up to.

CLI:  python -m src.investors.officials            # new documents, then rebuild
      python -m src.investors.officials reread     # read every kept document again
"""
from __future__ import annotations

import os
import sys
import time
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from src.investors import house, oge
from src.investors.roster import roster

FIRST_YEAR = 2021
OGE_API = "https://extapps2.oge.gov/201/Presiden.nsf/API.xsp/v3/rest"
_AGENT = {"User-Agent": "Mozilla/5.0 (compatible; equifolio-data)"}
#: A position under this is what rounding leaves of one that was sold.
DUST = 1000.0
#: Companies that changed ticker since a report was written.
RENAMED = {"SQ": "XYZ", "FB": "META", "BRK.B": "BRK-B", "BRKB": "BRK-B"}


# --- the documents ------------------------------------------------------------

def _dir() -> Path:
    d = Path(os.environ.get("DATA_DIR", "./data")) / "bronze" / "officials"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _get(client, url: str, params: dict | None = None, pause: float = 0.3) -> bytes:
    for attempt in range(3):
        try:
            r = client.get(url, params=params)
            r.raise_for_status()
            time.sleep(pause)
            return r.content
        except Exception:
            if attempt == 2:
                raise
            time.sleep(5 * (attempt + 1))
    raise AssertionError


def house_documents(client, people: list[dict], years: range) -> list[dict]:
    """Every trade report, and yearly report, of the House members we follow."""
    want = {tuple(p["house"].split("/")): p["slug"] for p in people if p.get("house")}
    by = {(last, seat[:2]): slug for (last, seat), slug in want.items()}
    out = []
    for y in years:
        for r in house.index(_get(client, house.INDEX.format(year=y))):
            slug = by.get((r["last"], r["seat"][:2]))
            if slug and r["type"] in ("P", "O", "A"):
                annual = r["type"] != "P"
                out.append({"official": slug, "doc_id": r["doc_id"], "kind": "annual" if annual else "trades",
                            "filed": r["filed"], "as_of": date(r["year"], 12, 31) if annual else r["filed"],
                            "url": house.url(r), "source": "house"})
    return out


def oge_documents(client, people: list[dict]) -> list[dict]:
    """The President's reports, from the ethics office's own list."""
    import json
    import re
    from urllib.parse import quote, unquote

    out = []
    for p in people:
        if not p.get("oge"):
            continue
        got = json.loads(_get(client, OGE_API, {"draw": 1, "start": 0, "length": 200, "search[value]": p["oge"]}))
        for r in got["data"]:
            m = re.search(r"href='([^']+\$FILE[^']+\.pdf)'", r["type"])
            filed = date.fromisoformat(r["docDate"][:10])
            if not m or r["name"] != p["oge"] or filed.year < 2025:
                continue
            annual = "Annual" in r["type"]
            out.append({"official": p["slug"], "doc_id": re.search(r"/([0-9A-F]{32})/", m[1])[1],  # type: ignore[index]
                        "kind": "annual" if annual else "trades", "filed": filed,
                        "as_of": date(filed.year - 1, 12, 31) if annual else filed,
                        "url": quote(unquote(m[1]), safe=":/$+()"), "source": "oge"})
    return out


def _read(doc: dict, pdf: bytes, find) -> dict:
    """A document's rows: {trades, holdings, unread, readable}."""
    text = house.text_of(pdf)
    if doc["source"] == "house":
        if len(text) < 400:
            return {"trades": [], "holdings": [], "unread": 0, "readable": False}
        if doc["kind"] == "annual":
            return {"trades": [], "holdings": house.holdings(text), "unread": 0, "readable": True}
        rows, bad = house.trades(text, doc["filed"])
        return {"trades": rows, "holdings": [], "unread": bad, "readable": True}
    if doc["kind"] == "annual":
        held, traded, unread = oge.annual(text)
        if n := oge.trump_media(text):
            held.append({"line": 0, "asset": "Trump Media & Technology Group Corp.", "kind": "stock", "symbol": "DJT",
                         "low": 50000001, "high": None, "shares": float(n)})
        rows = traded
    else:
        held = []
        rows, unread = oge.merge(oge.read(oge.ocr(pdf), doc["filed"]), oge.read(text, doc["filed"]))
    for r in [*held, *rows]:
        if r["kind"] != "bond" and "symbol" not in r:
            r["symbol"] = find(r["asset"])
            if not r["symbol"]:
                r["kind"] = "other"
    return {"trades": rows, "holdings": held, "unread": unread, "readable": bool(rows or held)}


def issuer_names(ch):
    """Company names as fund filings write them, for matching the President's."""
    return oge.tickers({n: (s, v) for n, s, v in ch.query(
        "SELECT issuer, argMax(s, v), sum(v) FROM (SELECT issuer, symbol s, sum(value) v FROM investor_positions "
        "WHERE symbol != '' AND period_end >= today() - 550 GROUP BY 1, 2) GROUP BY issuer").result_rows})


def collect(ch, reread: bool = False) -> int:
    """Read the documents we have not read. Returns how many were."""
    import httpx

    people = [p for p in roster() if p["kind"] == "official"]
    known = {(o, d) for o, d in ch.query("SELECT official, doc_id FROM official_filings FINAL").result_rows}
    this = date.today().year
    first = FIRST_YEAR if reread or not known else this - 1
    find, n = issuer_names(ch), 0
    with httpx.Client(headers=_AGENT, timeout=120, follow_redirects=True) as client:
        docs = house_documents(client, people, range(first, this + 1)) + oge_documents(client, people)
        for doc in docs:
            if (doc["official"], doc["doc_id"]) in known and not reread:
                continue
            path = _dir() / f"{doc['source']}_{doc['doc_id']}.pdf"
            try:
                if not path.exists():
                    path.write_bytes(_get(client, doc["url"]))
                got = _read(doc, path.read_bytes(), find)
            except Exception as exc:  # noqa: BLE001 - one bad document must not stop the rest; it is tried again next time
                print(f"[officials] {doc['official']} {doc['doc_id']}: {type(exc).__name__} {str(exc)[:80]}", flush=True)
                continue
            _store(ch, doc, got)
            n += 1
    return n


def _store(ch, doc: dict, got: dict) -> None:
    now = datetime.now(UTC).replace(tzinfo=None, microsecond=0)

    def sym(r):
        s = r.get("symbol", "")
        return RENAMED.get(s, s)

    for table in ("official_trades", "official_holdings"):
        ch.command(f"DELETE FROM {table} WHERE official = {{o:String}} AND doc_id = {{d:String}}",
                   parameters={"o": doc["official"], "d": doc["doc_id"]})
    if got["trades"]:
        ch.insert("official_trades", [[doc["official"], doc["doc_id"], i, sym(r), r["asset"][:200], r["kind"], r["side"], r["traded"],
                                       doc["filed"], r["low"], r["high"], r.get("owner", ""), r.get("status", ""), now]
                                      for i, r in enumerate(got["trades"], 1)])
    if got["holdings"]:
        ch.insert("official_holdings", [[doc["official"], doc["doc_id"], i, sym(r), r["asset"][:200], r["kind"], doc["as_of"],
                                         r["low"], r["high"], r.get("shares"), r.get("owner", ""), now]
                                        for i, r in enumerate(got["holdings"], 1)])
    ch.insert("official_filings", [[doc["official"], doc["doc_id"], doc["kind"], doc["filed"], doc["as_of"], doc["url"],
                                    len(got["trades"]) + len(got["holdings"]), got["unread"], got["readable"], now]])


# --- the portfolio ------------------------------------------------------------

def rebuild(holdings: list[dict], trades: list[dict], price, today: date) -> list[dict]:
    """Holdings on the report's date, then each trade since, as shares at the
    day's price. `price(symbol, day)` is the split-adjusted close or None.

    Every range is taken at its middle, and its two ends are carried along. A
    House member's "S" is a sale of the whole holding, "S (partial)" of some;
    the President's form does not say, so his sales take off what they sold.
    Options and bonds are left out. Pure.
    """
    lots: dict[tuple[str, str], list[float]] = {}
    about: dict[str, dict] = {}

    def ends(r):
        high = r["high"] if r["high"] is not None else r["low"]
        return (r["low"] + high) / 2, r["low"], high

    for h in holdings:
        p = price(h["symbol"], h["as_of"]) if h["symbol"] and h["kind"] in ("stock", "fund") else None
        if not p:
            continue
        lot = lots.setdefault((h["symbol"], h["owner"]), [0.0, 0.0, 0.0])
        add = (h["shares"],) * 3 if h.get("shares") else tuple(v / p for v in ends(h))
        for i in range(3):
            lot[i] += add[i]
        about.setdefault(h["symbol"], {"asset": h["asset"], "kind": h["kind"], "last_trade": None})
    for t in sorted(trades, key=lambda t: (t["traded"], t["side"] != "buy")):
        p = price(t["symbol"], t["traded"]) if t["symbol"] and t["kind"] in ("stock", "fund") else None
        if not p or t["side"] == "exchange":
            continue
        mid, low, high = (v / p for v in ends(t))
        info = about.setdefault(t["symbol"], {"asset": t["asset"], "kind": t["kind"], "last_trade": None})
        info["last_trade"] = max(filter(None, (info["last_trade"], t["traded"])))
        key = (t["symbol"], t["owner"])
        lot = lots.setdefault(key, [0.0, 0.0, 0.0])
        if t["side"] == "buy":
            lots[key] = [lot[0] + mid, lot[1] + low, lot[2] + high]
        elif t["side"] == "sell" and t.get("whole"):
            lots[key] = [0.0, 0.0, 0.0]
        else:
            lots[key] = [max(0.0, lot[0] - mid), max(0.0, lot[1] - high), max(0.0, lot[2] - low)]
    total: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0])
    for (symbol, _), lot in lots.items():
        for i in range(3):
            total[symbol][i] += lot[i]
    out = []
    for symbol, lot in total.items():
        p = price(symbol, today)
        if p and lot[0] * p >= DUST:
            out.append({"symbol": symbol, **about[symbol], "shares": lot[0], "value": lot[0] * p, "value_low": lot[1] * p,
                        "value_high": lot[2] * p})
    return sorted(out, key=lambda r: -r["value"])


def buys_since(trades: list[dict], price, spy, today: date) -> dict:
    """How a year of stock purchases have done, each against the S&P 500 over
    the same days. Pure."""
    from statistics import median

    own, market, excess = [], [], []
    for t in trades:
        if t["side"] != "buy" or t["kind"] not in ("stock", "fund") or t["traded"] < today - timedelta(days=365):
            continue
        a, b, m0, m1 = price(t["symbol"], t["traded"]), price(t["symbol"], today), spy(t["traded"]), spy(today)
        if a and b and m0 and m1:
            own.append((b / a - 1) * 100)
            market.append((m1 / m0 - 1) * 100)
            excess.append(own[-1] - market[-1])
    n = len(own)
    return {"n": n, "ret": median(own) if n else None, "market": median(market) if n else None, "excess": median(excess) if n else None,
            "beat": sum(e > 0 for e in excess) / n * 100 if n else None}


def _prices(ch, symbols: list[str]):
    from bisect import bisect_right

    days: dict[str, list[date]] = defaultdict(list)
    closes: dict[str, list[float]] = defaultdict(list)
    for s, d, c in ch.query("SELECT symbol, dt, close FROM eod_bars FINAL WHERE symbol IN {s:Array(String)} AND close > 0 "
                            "AND dt >= '2020-12-15' ORDER BY symbol, dt", parameters={"s": symbols or [""]}).result_rows:
        days[s].append(d)
        closes[s].append(c)

    def price(symbol: str, day: date) -> float | None:
        i = bisect_right(days.get(symbol, []), day) - 1
        return closes[symbol][i] if i >= 0 and day - days[symbol][i] <= timedelta(days=10) else None

    return price


def latest_rows(ch, table: str, official: str, cols: str) -> list[dict]:
    r = ch.query(f"SELECT {cols} FROM {table} FINAL WHERE official = {{o:String}}", parameters={"o": official})
    return [dict(zip(r.column_names, row, strict=True)) for row in r.result_rows]


def trades_of(ch, official: str) -> list[dict]:
    """Every trade once."""
    return once(latest_rows(ch, "official_trades", official, "symbol, asset, kind, side, traded, filed, low, high, owner, status, doc_id"),
                latest_rows(ch, "official_filings", official, "doc_id, kind, as_of, rows_read, rows_unread"))


#: A yearly report stands for the year's periodic ones when this much of it was read.
WELL_READ = 0.98


def once(rows: list[dict], filings: list[dict]) -> list[dict]:
    """Trades without those told twice. The President's yearly report repeats
    the year's own periodic reports, and is typed where they are scans: it
    wins, if it could be read. A House amendment takes the place of the earlier
    report of the same trade, and one marked deleted takes it away. Pure."""
    annual = {d["doc_id"]: d["as_of"].year for d in filings if d["kind"] == "annual"}
    well = {d["doc_id"] for d in filings if d["rows_read"] >= WELL_READ * (d["rows_read"] + d["rows_unread"])}
    covered = {annual[r["doc_id"]] for r in rows if r["doc_id"] in annual and r["doc_id"] in well}
    # Of a year told twice, one telling: the yearly report's or the others'.
    rows = [r for r in rows if (r["doc_id"] in annual and annual[r["doc_id"]] in covered)
            or (r["doc_id"] not in annual and r["traded"].year not in covered)]

    def trade(r):
        return r["symbol"] or r["asset"], r["side"].split("_")[0], r["traded"], r["owner"]

    changed: dict[tuple, tuple[date, str]] = {}
    for r in rows:
        if r["status"] in ("amended", "deleted"):
            changed[trade(r)] = max(changed.get(trade(r), (date.min, "")), (r["filed"], r["doc_id"]))
    return [r for r in rows if r["status"] != "deleted" and (r["filed"], r["doc_id"]) >= changed.get(trade(r), (date.min, ""))]


def compute(ch) -> int:
    symbols = [r[0] for r in ch.query("SELECT DISTINCT symbol FROM (SELECT symbol FROM official_trades UNION ALL "
                                      "SELECT symbol FROM official_holdings) WHERE symbol != ''").result_rows] + ["SPY"]
    price = _prices(ch, symbols)
    today = ch.query("SELECT max(dt) FROM eod_bars WHERE symbol = 'SPY'").result_rows[0][0]
    now, rows, summary = datetime.now(UTC).replace(tzinfo=None, microsecond=0), [], []
    for p in roster():
        if p["kind"] != "official":
            continue
        held = latest_rows(ch, "official_holdings", p["slug"], "doc_id, symbol, asset, kind, as_of, low, high, shares, owner")
        # The latest year, and in it the fullest report: an amendment is often
        # only the lines it corrects.
        by: dict[tuple[date, str], list[dict]] = defaultdict(list)
        for h in held:
            by[(h["as_of"], h["doc_id"])].append(h)
        start = max(by, key=lambda k: (k[0], len(by[k])), default=None)
        base = by[start] if start else []
        every = trades_of(ch, p["slug"])
        trades = [t | {"whole": bool(p.get("house"))} for t in every if not start or t["traded"] > start[0]]
        built = rebuild(base, trades, price, today)
        filed = latest_rows(ch, "official_filings", p["slug"], "filed, kind, rows_unread, readable")
        # Trades in the stock market: not a rollover of treasury bills.
        year = [t for t in every if t["traded"] >= today - timedelta(days=365) and t["kind"] in ("stock", "fund", "option")]
        since = buys_since(year, price, lambda d: price("SPY", d), today)
        total = sum(r["value"] for r in built)
        summary.append([p["slug"], total, sum(r["value_low"] for r in built), sum(r["value_high"] for r in built), len(built),
                        start[0] if start else None, sum(t["side"] == "buy" for t in year),
                        sum(t["side"].startswith("sell") for t in year), since["n"], since["ret"], since["market"], since["excess"], since["beat"],
                        max((t["traded"] for t in every), default=None), max((f["filed"] for f in filed), default=None),
                        sum(f["rows_unread"] for f in filed), sum(not f["readable"] for f in filed),
                        [(r["symbol"], r["asset"], r["value"] / total * 100) for r in built[:5]], today, now])
        for r in built:
            rows.append([p["slug"], r["symbol"], r["asset"], r["kind"], start[0] if start else None, r["shares"], r["value"],
                         r["value_low"], r["value_high"], r["last_trade"], today, now])
    for table, new in (("official_positions", rows), ("official_summary", summary)):
        ch.command(f"DROP TABLE IF EXISTS {table}__new")
        ch.command(f"CREATE TABLE {table}__new AS {table}")
        if new:
            ch.insert(f"{table}__new", new)
            ch.command(f"EXCHANGE TABLES {table}__new AND {table}")
        ch.command(f"DROP TABLE {table}__new")
    return len(rows)


def main(argv: list[str]) -> int:  # pragma: no cover - operator entry point
    from src.cli import _ch_client

    ch = _ch_client()
    print("documents", collect(ch, reread="reread" in argv))
    print("positions", compute(ch))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main(sys.argv[1:]))
