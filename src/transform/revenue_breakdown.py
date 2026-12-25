"""What a company's revenue is made of: by segment, product, region and customer.

Every 10-K, 10-Q and 20-F tags these splits in its XBRL on standard axes, and
the company-facts API drops them all (it keeps dimensionless facts only), so
they are read from each filing's own instance.

The tags say what each figure is, not how the figures fit together. Amazon
tags "Product" and "Service" beside its seven business lines, NVIDIA "Data
Center" beside the Compute and Networking inside it, Apple "Product" beside
iPhone, Mac and iPad. A split is therefore served only when its parts add up to
the revenue the company reports (`parts`); a set that does not is left out.

Pure: `facts` takes an instance document, `view` and `customers` take its rows.
The fetch and the load are in `src/ingest/revenue_breakdown.py`.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import date
from itertools import combinations
from typing import NamedTuple

#: Revenue tags, the one that names all of it first.
REVENUE_TAGS = (
    "Revenues", "RevenuesNetOfInterestExpense", "Revenue",
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "RevenueFromContractWithCustomerIncludingAssessedTax",
    "RevenueFromContractsWithCustomers", "SalesRevenueNet", "SalesRevenueGoodsNet",
)
CUSTOMER_TAGS = ("ConcentrationRiskPercentage", "ConcentrationRiskPercentage1")

#: Axis -> what it splits revenue by (US GAAP, then IFRS names).
_AXES = {
    "StatementBusinessSegmentsAxis": "segment", "SegmentsAxis": "segment",
    "ProductOrServiceAxis": "product", "ProductsAndServicesAxis": "product",
    "StatementGeographicalAxis": "geography", "GeographicalAreasAxis": "geography",
}
_CONSOLIDATION = "ConsolidationItemsAxis"
#: A segment's figure counts with any of these; not its eliminations.
_OPERATING = re.compile(r"^(?:OperatingSegments|.*ExcludingIntersegment)", re.I)
_CUSTOMER_AXES = {"MajorCustomersAxis", "ConcentrationRiskByBenchmarkAxis",
                  "ConcentrationRiskByTypeAxis", "StatementBusinessSegmentsAxis", _CONSOLIDATION}
#: Several customers under one percentage, or a channel, not one buyer.
_GROUP = re.compile(r"customers|top|largest|other|aggregate|combined|group(?:of|ed)|distributors|"
                    r"nonus|resellers|wholesalers$|channel", re.I)


class Row(NamedTuple):
    #: total, segment, product, geography or customer.
    kind: str
    member: str
    #: The segment a product (or a customer's share) sits in, "" for the whole company.
    parent: str
    #: The consolidation item the figure was tagged with, "" for none.
    scope: str
    #: Money, or for a customer a fraction of revenue.
    value: float
    tag: str
    start: date
    end: date
    months: int
    currency: str
    #: The rounding unit the figure was reported in (1e6 for $ millions).
    step: float


class Item(NamedTuple):
    member: str
    value: float
    share: float


class View(NamedTuple):
    total: float
    items: list[Item]
    #: Revenue the items leave out: eliminations, hedges, undisclosed countries.
    remainder: float


def _local(name: str) -> str:
    return name.rsplit("}", 1)[-1].split(":")[-1]


def _months(start: date, end: date) -> int | None:
    days = (end - start).days
    for m, (lo, hi) in {3: (76, 104), 6: (160, 200), 9: (250, 290), 12: (340, 385)}.items():
        if lo <= days <= hi:
            return m
    return None


def facts(xml: bytes | str) -> list[Row]:
    """Every revenue split (and the total) in an XBRL instance, in document order."""
    root = ET.fromstring(xml)
    ctx: dict[str, tuple[dict[str, str], date, date, int]] = {}
    units: dict[str, str] = {}
    for c in root:
        name = _local(c.tag)
        if name == "unit":
            m = c.find("{*}measure")
            units[c.get("id")] = _local(m.text.strip()) if m is not None and m.text else ""
        if name != "context":
            continue
        s, e = c.find(".//{*}startDate"), c.find(".//{*}endDate")
        if s is None or e is None or c.find(".//{*}typedMember") is not None:
            continue
        start, end = date.fromisoformat(s.text.strip()[:10]), date.fromisoformat(e.text.strip()[:10])
        months = _months(start, end)
        if months is None:
            continue
        dims = {_local(m.get("dimension", "")): (m.text or "").strip()
                for m in c.iter() if _local(m.tag) == "explicitMember"}
        ctx[c.get("id")] = (dims, start, end, months)
    out: list[Row] = []
    seen = set()
    for el in root:
        tag = _local(el.tag)
        if tag not in REVENUE_TAGS and tag not in CUSTOMER_TAGS:
            continue
        found = ctx.get(el.get("contextRef"))
        if found is None or not (el.text or "").strip():
            continue
        dims, start, end, months = found
        try:
            value = float(el.text.strip())
        except ValueError:
            continue
        if tag in CUSTOMER_TAGS:
            row = _customer(dims, value, tag, start, end, months)
        else:
            row = _split(dims, value, tag, start, end, months, units.get(el.get("unitRef"), ""),
                         el.get("decimals"))
        if row is not None and (key := row[:4] + row[5:9]) not in seen:
            seen.add(key)
            out.append(row)
    return out


def _split(dims, value, tag, start, end, months, currency, decimals) -> Row | None:
    by = {_AXES[a]: m for a, m in dims.items() if a in _AXES}
    if len(currency) != 3 or any(a not in _AXES and a != _CONSOLIDATION for a in dims):
        return None
    scope = _local(dims.get(_CONSOLIDATION, ""))
    if scope and not (by and _OPERATING.match(scope)):
        return None
    if set(by) == {"product", "segment"}:
        kind, member, parent = "product", by["product"], by["segment"]
    elif len(by) == 1:
        (kind, member), parent = next(iter(by.items())), ""
    elif not by:
        kind, member, parent = "total", "", ""
    else:
        return None
    try:
        step = 10.0 ** -int(decimals)
    except (TypeError, ValueError):
        step = 1.0
    return Row(kind, member, parent, scope, value, tag, start, end, months, currency, step)


def _customer(dims, value, tag, start, end, months) -> Row | None:
    who = dims.get("MajorCustomersAxis")
    benchmark = _local(dims.get("ConcentrationRiskByBenchmarkAxis", ""))
    if who is None or set(dims) - _CUSTOMER_AXES or not re.search("revenue|sales", benchmark, re.I):
        return None
    if "product" in benchmark.lower() or not 0 < value <= 1:
        return None
    name = re.sub(r"Member$", "", _local(who))
    if _GROUP.search(name):
        return None
    return Row("customer", who, dims.get("StatementBusinessSegmentsAxis", ""), "", value, tag,
               start, end, months, "", 0.0)


# ── which parts make the whole ───────────────────────────────────────────────

#: Figures a split may hold before a second full split inside it is not looked for.
_MAX_FOR_PAIRS = 60


def parts(values: dict[str, float], total: float, tol: float) -> list[str] | None:
    """The members of `values` that together make `total`, the finest such set,
    or None. `values` is in document order, where a subtotal sits beside its parts."""
    left = {m: v for m, v in values.items() if v}
    while len(left) >= 2:
        excess = sum(left.values()) - total
        if abs(excess) <= tol:
            return list(left)
        if excess < 0:
            return None
        # One subtotal beside its parts.
        one = [m for m, v in left.items() if abs(v - excess) <= tol]
        if one and len(left) > 2:
            return [m for m in left if m != one[0]]
        # A second, coarser split of the whole: "Product" and "Service" beside the lines.
        if abs(excess - total) <= tol and len(left) <= _MAX_FOR_PAIRS:
            for k in (2, 3, 4):
                if len(left) - k < k or (k == 4 and len(left) > 25):
                    break
                for combo in combinations(left, k):
                    if abs(sum(left[m] for m in combo) - total) <= tol:
                        return [m for m in left if m not in combo]
        # Several subtotals: drop each that equals the run of figures next to it.
        sub = _subtotal(list(left.items()), tol)
        if sub is None:
            return None
        del left[sub]
    return None


def _subtotal(items: list[tuple[str, float]], tol: float) -> str | None:
    """A member equal to the sum of two or more figures right after or before it."""
    for i, (m, v) in enumerate(items):
        for run in (items[i + 1:], items[:i][::-1]):
            s = 0.0
            for n, (_, x) in enumerate(run, 1):
                s += x
                if n >= 2 and abs(s - v) <= tol:
                    return m
                if s > v + tol:
                    break
    return None


#: Share of revenue a split may leave unnamed ("other" revenue, lease income).
_UNNAMED = 0.10
#: ...and may overshoot by: hedges for any split; segments also sell to each other.
_OVER = {"segment": 0.10, "product": 0.01, "geography": 0.01}
#: A split with one part this large says nothing.
_LONE = 0.95
#: Not a business: what reconciles the segments to the total.
_RECONCILING = re.compile(r"eliminat|reconcil|intersegment|unallocated", re.I)
#: Splits by kind of sale, not by business.
_GENERIC = {"ProductMember", "ServiceMember", "ProductsMember", "ServicesMember", "ServiceOtherMember"}
#: Segments that are places: Costco reports the United States, Canada and Other International.
_PLACE = re.compile(
    r"^(?:(?:north|south|latin|central|greater|western|eastern|rest|of|other|the|and|asia|asian|pacific|"
    r"europe|european|emea|apac|apj|apmea|middle|east|africa|americas?|united|states|kingdom|canada|"
    r"mexico|brazil|china|japan|india|korea|australia|international|domestic|world|us|uk|"
    r"countries|region|segment|member)+)$", re.I)
_COUNTRY = re.compile(r"^country:[A-Z]{2}$")


def _total(rows: list[Row]) -> Row | None:
    totals = [r for r in rows if r.kind == "total" and r.value > 0]
    return min(totals, key=lambda r: REVENUE_TAGS.index(r.tag), default=None)


def view(rows: list[Row], kind: str) -> View | None:
    """One period's revenue split by `kind`, largest part first, or None when
    the filing's figures do not make a whole. `rows` are one period's."""
    whole = _total(rows)
    if whole is None:
        return None
    total, tol = whole.value, 2 * whole.step
    groups: dict[tuple[str, str], dict[str, float]] = {}
    for r in rows:
        if r.kind == kind and not r.parent and r.currency == whole.currency:
            groups.setdefault((r.scope, r.tag), {})[r.member] = r.value
    best: dict[str, float] | None = None
    for vals in groups.values():
        keep = parts(vals, total, tol)
        if keep is None:
            keep = _nearly(vals, total, tol, kind)
            if keep is None:
                continue
        got = {m: vals[m] for m in keep if vals[m] > 0 and not _RECONCILING.search(m)}
        if best is None or _rank(got, total) > _rank(best, total):
            best = got
    if kind == "product" and best is None:
        best = _within_segments(rows, tol)
    if kind == "geography" and best is None:
        segments = view(rows, "segment")
        if segments and all(_PLACE.match(_local(i.member)) for i in segments.items):
            return segments
    if best is None or len(best) < 2 or max(best.values()) > _LONE * total:
        return None
    items = [Item(m, v, v / total) for m, v in sorted(best.items(), key=lambda x: -x[1])]
    gap = total - sum(best.values())
    return View(total, items, 0.0 if abs(gap) <= tol else gap)


def _nearly(vals: dict[str, float], total: float, tol: float, kind: str) -> list[str] | None:
    """The members that make nearly all of `total`, once subtotals are out:
    revenue no part names, hedges, and sales between segments."""
    live = {m: v for m, v in vals.items() if v > 0 and not _RECONCILING.search(m)}
    while len(live) > 2 and (sub := _subtotal(list(live.items()), tol)):
        del live[sub]
    gap = total - sum(live.values())
    if len(live) < 2:
        return None
    if gap < 0:
        return list(live) if -gap <= _OVER[kind] * total else None
    listed = kind == "geography" and all(_COUNTRY.match(m) for m in live)
    return list(live) if gap <= _UNNAMED * total or listed else None


def _rank(vals: dict[str, float], total: float) -> tuple[float, int]:
    """Nearest the total first, then the finest."""
    return -round(abs(sum(vals.values()) / total - 1), 3), len(vals)


def _within_segments(rows: list[Row], tol: float) -> dict[str, float] | None:
    """Each segment replaced by the products it is split into, where those add
    up to it; a segment reported whole stays. Alphabet's Google Services is
    Search, YouTube, Network and Subscriptions; Cloud is Cloud."""
    segments = view(rows, "segment")
    if segments is None:
        return None
    out: dict[str, float] = {}
    for s in segments.items:
        tags: dict[tuple[str, str], dict[str, float]] = {}
        for r in rows:
            if r.kind == "product" and r.parent == s.member:
                tags.setdefault((r.scope, r.tag), {})[r.member] = r.value
        split = next((k for v in tags.values() if (k := parts(v, s.value, tol))
                      and not any(m in out or _local(m) in _GENERIC for m in k)), None)
        if split is None:
            out[s.member] = s.value
            continue
        vals = next(v for v in tags.values() if set(split) <= set(v))
        out |= {m: vals[m] for m in split}
    return out if len(out) > len(segments.items) else None


#: A customer's share of one segment is close to its share of the company only
#: when that segment is nearly all of it. NVIDIA states shares of total revenue
#: and tags them with the segment they mostly fall in.
_WHOLE_ENOUGH = 0.85


def _bare(member: str) -> str:
    """One filing calls NVIDIA's segment ComputeAndNetworkingSegmentMember in its
    segment note and ComputeAndNetworkingMember beside its customers."""
    return re.sub(r"(?:Segment)?Member$", "", _local(member)).lower()


def customers(rows: list[Row]) -> list[tuple[str, float]]:
    """(member, share of revenue) of each single customer one period's filing
    names, largest first."""
    whole = _total(rows)
    size = {_bare(r.member): r.value / whole.value for r in rows if r.kind == "segment"} if whole else {}
    out: dict[str, float] = {}
    for r in rows:
        if r.kind == "customer" and (not r.parent or size.get(_bare(r.parent), 0) >= _WHOLE_ENOUGH):
            out[r.member] = max(out.get(r.member, 0.0), r.value)
    if sum(out.values()) > 1:
        return []
    return sorted(out.items(), key=lambda x: -x[1])


# ── what the API serves ──────────────────────────────────────────────────────

class Filing(NamedTuple):
    accession: str
    form: str
    filed: date
    rows: list[Row]


def _period(rows: list[Row], end: date, months: int) -> list[Row]:
    return [r for r in rows if r.end == end and r.months == months]


def _year_before(rows: list[Row], end: date, months: int) -> list[Row]:
    ends = {r.end for r in rows if r.months == months and r.kind == "total"
            and 350 <= (end - r.end).days <= 380}
    return _period(rows, min(ends, key=lambda e: abs((end - e).days - 365)), months) if ends else []


def _growth(now: float, before: float | None) -> float | None:
    return now / before - 1 if before and before > 0 else None


def _spread(v: View | None) -> float:
    """How many equal parts the split is worth: 1 when one part is everything."""
    return 1 / sum(i.share ** 2 for i in v.items) if v else 0.0


def _beside(v: View | None) -> bool:
    """A split that says where or how, not what: regions, or products and services."""
    return v is not None and (all(_local(i.member) in _GENERIC for i in v.items)
                              or all(_PLACE.match(_local(i.member)) for i in v.items))


def _fourth(year: Filing, nine: Filing, end: date, third: date) -> Filing:
    """The fiscal fourth quarter, which no one files: the year less its first
    nine months, with the year before beside it. A figure either report lacks
    is left out, and a split redrawn between them then adds up to nothing."""
    rows: list[Row] = []
    for shift in (0, 1):
        ys = _year_before(year.rows, end, 12) if shift else _period(year.rows, end, 12)
        ns = _year_before(nine.rows, third, 9) if shift else _period(nine.rows, third, 9)
        if not ys or not ns:
            continue
        before = {(n.kind, n.member, n.parent, n.scope, n.tag): n for n in ns if n.kind != "customer"}
        for y in ys:
            n = before.get((y.kind, y.member, y.parent, y.scope, y.tag))
            if n is not None and n.currency == y.currency:
                # Two roundings meet in a difference.
                rows.append(y._replace(value=y.value - n.value, start=n.end, months=3,
                                       step=2 * max(y.step, n.step)))
    return Filing(year.accession, year.form, year.filed, rows)


def _same_line(item: Item, now: list[Row], then: list[Row]) -> float | None:
    """The item's figure a year ago, from the line it was read from. Its member
    alone also names other lines (RTX's "Products" within each segment), and the
    last of them won: Products read +42,118% against +7.6%. None when the lines
    it could be read from disagree."""
    def line(r: Row) -> tuple:
        return r.kind, r.member, r.parent, r.scope, r.tag, r.currency

    before = {line(r): r.value for r in then}
    found = [(bool(r.parent), before[line(r)]) for r in now
             if r.kind != "customer" and r.member == item.member and r.value == item.value
             and line(r) in before]
    top = {v for nested, v in found if not nested} or {v for _, v in found}
    return top.pop() if len(top) == 1 else None


def _measured(f: Filing, end: date, months: int, labels: dict[str, str]) -> dict | None:
    """One filing's period: its total, its splits and its large customers, each
    with growth on the same filing's year-earlier figures, so a company that
    redrew its segments is compared on the new lines."""
    now = _period(f.rows, end, months)
    whole = _total(now)
    if whole is None:
        return None
    then = _year_before(f.rows, end, months)
    was = _total(then)
    out = {"period_end": end, "months": months, "revenue": whole.value, "currency": whole.currency,
           "growth": _growth(whole.value, was.value if was else None),
           "accession": f.accession, "form": f.form, "filed": f.filed, "splits": {}}
    views = {k: view(now, k) for k in ("segment", "product", "geography")}
    for kind, v in views.items():
        if v is None:
            continue
        out["splits"][kind] = {
            "items": [{"name": pick_label(i.member, labels), "member": i.member, "revenue": i.value,
                       "share": i.share, "growth": _growth(i.value, _same_line(i, now, then))} for i in v.items],
            "other": v.remainder}
    business = max(("segment", "product"), key=lambda k: _spread(views[k]) / (4 if _beside(views[k]) else 1))
    out["business"] = business if views[business] else None
    out["customers"] = [{"name": pick_label(m, labels), "share": s} for m, s in customers(now)]
    return out


#: Quarters of history served.
QUARTERS = 8


def summary(filings: list[Filing], labels: dict[str, str]) -> dict:
    """What a company's revenue is made of, from its periodic reports:
    `quarter` (the latest), `year_to_date`, `year`,
    the fiscal `years` a 10-K compares, and `quarters`, each from the newest
    filing that reports it."""
    filings = sorted(filings, key=lambda f: f.filed, reverse=True)
    newest: dict[tuple[date, int], Filing] = {}
    for f in filings:
        for r in f.rows:
            if r.kind == "total":
                newest.setdefault((r.end, r.months), f)
    ends = {m: sorted((e for e, n in newest if n == m), reverse=True) for m in (3, 6, 9, 12)}

    def read(end: date, months: int) -> dict | None:
        return _measured(newest[(end, months)], end, months, labels)

    for e in ends[12]:
        third = next((t for t in ends[9] if 80 <= (e - t).days <= 105), None)
        if third and (e, 3) not in newest:
            newest[(e, 3)] = _fourth(newest[(e, 12)], newest[(third, 9)], e, third)
            ends[3] = sorted([*ends[3], e], reverse=True)
    year = ends[12][0] if ends[12] else None
    partial = max(((e, m) for m in (6, 9) for e in ends[m][:1]), default=None)
    quarters = [q for e in ends[3][:QUARTERS] if (q := read(e, 3))]
    return {
        "quarter": quarters[0] if quarters else None,
        "year_to_date": read(*partial) if partial and (year is None or partial[0] > year) else None,
        "year": read(year, 12) if year else None,
        "years": [y for e in ends[12][:4] if (y := read(e, 12))],
        "quarters": quarters[::-1],
    }


# ── names ────────────────────────────────────────────────────────────────────

#: The countries filers tag most; the filing's own labels name the rest.
COUNTRIES = {
    "US": "United States", "CN": "China", "TW": "Taiwan", "JP": "Japan", "KR": "South Korea",
    "DE": "Germany", "GB": "United Kingdom", "FR": "France", "IT": "Italy", "ES": "Spain",
    "NL": "Netherlands", "CH": "Switzerland", "IE": "Ireland", "SE": "Sweden", "BE": "Belgium",
    "CA": "Canada", "MX": "Mexico", "BR": "Brazil", "AR": "Argentina", "CL": "Chile",
    "IN": "India", "SG": "Singapore", "HK": "Hong Kong", "MY": "Malaysia", "TH": "Thailand",
    "VN": "Vietnam", "ID": "Indonesia", "PH": "Philippines", "AU": "Australia", "NZ": "New Zealand",
    "IL": "Israel", "AE": "United Arab Emirates", "SA": "Saudi Arabia", "TR": "Turkey",
    "ZA": "South Africa", "RU": "Russia", "PL": "Poland", "AT": "Austria", "DK": "Denmark",
    "NO": "Norway", "FI": "Finland", "PT": "Portugal", "PR": "Puerto Rico", "BM": "Bermuda",
}
#: Standard members whose own labels read badly.
_STANDARD = {
    "us-gaap:NonUsMember": "Outside the United States", "srt:ProductMember": "Products",
    "us-gaap:ProductMember": "Products", "us-gaap:ServiceMember": "Services",
    "srt:EuropeMember": "Europe", "srt:AsiaPacificMember": "Asia Pacific",
    "us-gaap:EMEAMember": "Europe, Middle East and Africa",
    "us-gaap:AllOtherSegmentsMember": "All other",
}


def pick_label(member: str, labels: dict[str, str]) -> str:
    """A member's name for a reader: the filing's own label, tidied."""
    prefix, _, name = member.partition(":")
    if prefix == "country" and name in COUNTRIES:
        return COUNTRIES[name]
    if member in _STANDARD:
        return _STANDARD[member]
    text = re.sub(r"\s*\[(?:Member|Domain)\]\s*$", "", labels.get(member, ""), flags=re.I).strip()
    text = text.replace("Three Six Five", "365")  # as Microsoft's own labels spell it
    text = re.sub(r",?\s+(?:Reportable\s+|Operating\s+)?Segments?$", "", text, flags=re.I) or text
    if text:
        return text.title() if prefix == "country" else text
    name = re.sub(r"(?:Segment)?Member$", "", name or prefix)
    name = re.sub(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", name)
    return re.sub(r"\s+", " ", name).strip()
