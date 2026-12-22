"""Assemble the compare-overlap answer from rows already read.

The route (`GET /v1/compare-overlap`) reads ClickHouse; everything here is
pure, so the figures can be checked without a database. Each company gets its
market mix (its current product or segment split mapped onto the shared
market list, see `segment_markets`) and its region mix (its annual revenue by
place, mapped onto the country groups); each pair gets the overlap of those
mixes plus shared holders, correlation of daily returns, competitors named in
either 10-K, ETFs holding both and the similarity of their business
descriptions.
"""
from __future__ import annotations

from datetime import date
from itertools import combinations

from src.transform import business_peers
from src.transform.market_map import REGION_SPANS, region_group
from src.transform.overlap import (
    ALL_UNSPLIT,
    UNSPLIT,
    holders_overlap,
    mix_overlap,
    same_company,
    shares,
)
from src.transform.risk_profile import _corr, _log_returns
from src.transform.segment_markets import UNNAMED, Split

Bar = tuple[date, float]
#: Fewer paired daily returns than this and a correlation is noise.
MIN_CORR_DAYS = 20
#: ETFs listed per pair.
ETF_LIMIT = 5
#: 13F quarters looked at when deciding which ones a symbol "has".
QUARTERS = 8


def _iso(d) -> str | None:
    return d.isoformat() if isinstance(d, date) else (str(d) if d else None)


def region_mix(items: list[tuple[str, float]]) -> dict[str, float]:
    """Share of revenue per country group or broad region (`REGION_SPANS`)."""
    return shares([(region_group(label), value) for label, value in items])


def company_entry(symbol: str, cik: int | None, split: Split | None,
                  mapping: dict[tuple[str, str], str],
                  regions: tuple[date, list[tuple[str, float]]] | None,
                  usd: float | None = 1.0) -> dict:
    """One company's mixes and mapping status.

    `split` is its latest year (`segment_markets.annual_split`); `mapping` its
    stored (kind, label) -> market rows, newest per label. Only the lines of
    the current split count: rows for a line the filing no longer reports, or
    for the other kind of split, are stale. "pending" when any current line has
    no market yet; "no_segment_data" also when the filing gives no split and
    its one line spans markets. `usd` is dollars per unit of the filing's
    currency; without a rate the shares stand and `dollars` is null."""
    out = {"symbol": symbol, "cik": cik, "status": "no_segment_data", "split_kind": None,
           "fiscal_period_end": None, "markets": {}, "regions": {}, "regions_period_end": None}
    if regions is not None:
        out["regions"] = region_mix(regions[1])
        out["regions_period_end"] = _iso(regions[0]) if out["regions"] else None
    if cik is None or split is None:
        return out
    out["split_kind"], out["fiscal_period_end"] = split.kind, _iso(split.period_end)
    amounts: dict[str, float] = {}
    for label, value in split.lines:
        market = mapping.get((split.kind, label))
        if market is None:
            out["status"] = "pending"
            return out
        amounts[market] = amounts.get(market, 0.0) + value
    gap = split.total - sum(amounts.values())
    if gap > UNNAMED * split.total:
        amounts[UNSPLIT] = amounts.get(UNSPLIT, 0.0) + gap
    share = shares(list(amounts.items()))
    if share.get(UNSPLIT, 0.0) >= ALL_UNSPLIT:
        return out
    out["status"] = "mapped"
    out["markets"] = {m: {"share": share[m], "dollars": v * usd if usd else None}
                      for m, v in amounts.items()}
    return out


def reported_quarters(filers: dict[date, int], keep: int = QUARTERS) -> set[date]:
    """The 13F quarters a symbol has: among its latest `keep`, those with at
    least half its most filers. A quarter still being filed (45 days after it
    ends) has a few hundred and would make any two symbols look unrelated."""
    recent = sorted(filers.items(), reverse=True)[:keep]
    if not recent:
        return set()
    most = max(n for _, n in recent)
    return {q for q, n in recent if n >= most / 2}


def common_quarter(a: set[date], b: set[date]) -> date | None:
    """The latest quarter both have."""
    both = a & b
    return max(both) if both else None


def holders_entry(a: int, b: int, both: int, quarter: date) -> dict:
    return {"both": both, "a": a, "b": b, **holders_overlap(a, b, both),
            "quarter": _iso(quarter)}


def correlation(a: list[Bar], b: list[Bar], min_days: int = MIN_CORR_DAYS) -> dict | None:
    """Correlation of daily log returns on the dates both traded; `days` is
    the number of paired returns. None with fewer than `min_days`."""
    bd = dict(b)
    common = [(c, bd[d]) for d, c in a if d in bd]
    if len(common) - 1 < min_days:
        return None
    ra = _log_returns([x for x, _ in common])
    rb = _log_returns([y for _, y in common])
    value = _corr(ra, rb)
    return {"value": value, "days": len(ra)} if value is not None else None


def etf_overlap(held_a: dict[str, tuple[str, float]], held_b: dict[str, tuple[str, float]],
                limit: int = ETF_LIMIT) -> list[dict]:
    """Funds holding both, heaviest combined weight first. `held_*` map a fund
    series to (fund name, percent of its net assets in the stock)."""
    both = [(fund, held_a[fund][0], held_a[fund][1], held_b[fund][1])
            for fund in held_a.keys() & held_b.keys()]
    both.sort(key=lambda f: (-(f[2] + f[3]), f[1]))
    return [{"fund": name, "weight_a": wa, "weight_b": wb} for _, name, wa, wb in both[:limit]]


def issuer_descriptions(rows: list[tuple[int, str, date]]) -> dict[int, str]:
    """Each issuer's newest usable description, as `business_peers.build`
    picks it (a stale contents page under the same CIK does not describe it)."""
    best: dict[int, tuple[str, str]] = {}
    for cik, desc, filed in rows:
        if desc and business_peers.usable(desc) and (cik not in best or str(filed) > best[cik][0]):
            best[cik] = (str(filed), desc)
    return {cik: desc for cik, (_, desc) in best.items()}


def description_terms(docs: dict[int, str]) -> set[str]:
    """The terms whose document frequencies a pair score needs."""
    return {t for d in docs.values() for t in business_peers.terms(business_peers.clean(d))}


def _named(ka: int | None, kb: int | None, named: dict[tuple[int, int], int],
           built: set[int]) -> dict | None:
    """Mentions each way. One way is null when that company has no rows in the
    latest `named_competitors` build (not read, or it names no one we
    resolved): unknown, not 0. Null altogether when neither way is known."""
    def one(x: int | None, y: int | None) -> int | None:
        return named.get((x, y), 0) if x and y and x in built else None

    out = {"a_names_b": one(ka, kb), "b_names_a": one(kb, ka)}
    return None if out["a_names_b"] is None and out["b_names_a"] is None else out


def build_pairs(companies: list[dict], *, holders: dict[tuple[str, str], dict | None],
                closes: dict[str, list[Bar]], named: dict[tuple[int, int], int],
                named_built: set[int], etfs: dict[str, dict[str, tuple[str, float]]],
                docs: dict[int, str], df: dict[str, int], n_docs: int) -> list[dict]:
    """Every pair of `companies` (in their order), with its overlap figures.

    Two share classes of one issuer (GOOG, GOOGL) are the same business: no
    market, region or description overlap is given for them, which would read
    as 100%.

    `named_built` holds the issuers with rows in the latest `named_competitors`
    build (see `_named`)."""
    out = []
    for ca, cb in combinations(companies, 2):
        a, b, ka, kb = ca["symbol"], cb["symbol"], ca["cik"], cb["cik"]
        same = same_company(ka, kb)
        sim = None
        if not same and ka in docs and kb in docs and df and n_docs:
            sim = business_peers.pair_similarity(docs[ka], docs[kb], df, n_docs)
        out.append({
            "a": a, "b": b, "same_company": same,
            "markets": None if same else mix_overlap(
                {m: v["share"] for m, v in ca["markets"].items()},
                {m: v["share"] for m, v in cb["markets"].items()}),
            "regions": None if same else mix_overlap(
                ca["regions"], cb["regions"], REGION_SPANS),
            "holders": holders.get((a, b)),
            "correlation": correlation(closes.get(a, []), closes.get(b, [])),
            "named": None if same else _named(ka, kb, named, named_built),
            "etfs": etf_overlap(etfs.get(a, {}), etfs.get(b, {})),
            "similarity": sim,
        })
    return out
