"""A new listing's reportable segments: their figures, and who each competes with.

One peer group cannot value a company that is three businesses. SpaceX
reports Space (rockets, $1.0bn a quarter at a loss), Connectivity (Starlink,
$4.3bn at a 39% operating margin) and AI (xAI and X, $2.6bn, growing 248%):
the median of Meta, Lockheed and Rocket Lab describes none of them. Since ASU
2023-07 every filer tags each segment's revenue and expenses in its 10-Q and
10-K XBRL, on `StatementBusinessSegmentsAxis`, so each segment can be valued
against companies in its own business and the parts summed.

Figures: the facts in each post-IPO 10-Q/10-K instance whose context names a
business segment and nothing else (or only the consolidation axis at
"operating segments"), by period.

Peers: every candidate — the company's own peers (named competitors and
business-description peers) and the closest descriptions to each segment's
own — is given to the segment its description most resembles. A segment's
description is what the prospectus says of it alone: the sentences that name
"<Segment> segment" and no other segment.

Pure: `segment_facts` takes an instance document, `assign` takes vectors;
`build` reads EDGAR and the lake.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import date, timedelta

SEGMENT_AXIS = "us-gaap:StatementBusinessSegmentsAxis"
CONSOLIDATION_AXIS = "srt:ConsolidationItemsAxis"
OPERATING_SEGMENTS = ("us-gaap:OperatingSegmentsMember", "srt:OperatingSegmentsMember")

#: Segment figure → the tags that carry it, first present wins per segment.
TAGS: dict[str, tuple[str, ...]] = {
    "revenue": ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues",
                "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet"),
    "operating_income": ("OperatingIncomeLoss", "SegmentReportingInformationOperatingIncomeLoss",
                         "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"),
    "cost_of_revenue": ("CostOfRevenue", "CostOfGoodsAndServicesSold"),
    "depreciation_amortization": ("DepreciationDepletionAndAmortization", "DepreciationAndAmortization",
                                  "DepreciationAmortizationAndAccretionNet"),
    "capex": ("SegmentExpenditureAdditionToLongLivedAssets", "PaymentsToAcquirePropertyPlantAndEquipment"),
}


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def label(member: str) -> str:
    """'spcx:ConnectivityMember' → 'Connectivity'; 'x:AISolutionsMember' → 'AI Solutions'."""
    name = member.split(":", 1)[-1]
    name = re.sub(r"(?:Segment)?Member$", "", name)
    name = re.sub(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", name)
    return re.sub(r"\s+", " ", name).strip()


def _months(start: date, end: date) -> int | None:
    days = (end - start).days
    for m, (lo, hi) in {3: (80, 100), 6: (170, 190), 9: (260, 285), 12: (350, 380)}.items():
        if lo <= days <= hi:
            return m
    return None


def segment_facts(xml: bytes | str) -> list[dict]:
    """{segment, member, start, end, months, field, value} for each business
    segment's figures in an XBRL instance."""
    root = ET.fromstring(xml)
    contexts: dict[str, tuple[date, date, str]] = {}
    for c in root:
        if _local(c.tag) != "context":
            continue
        dims = {m.get("dimension"): (m.text or "").strip()
                for m in c.iter() if _local(m.tag) == "explicitMember"}
        if SEGMENT_AXIS not in dims or any(d not in (SEGMENT_AXIS, CONSOLIDATION_AXIS) for d in dims):
            continue
        if CONSOLIDATION_AXIS in dims and dims[CONSOLIDATION_AXIS] not in OPERATING_SEGMENTS:
            continue
        period = c.find("{*}period")
        s, e = period.find("{*}startDate"), period.find("{*}endDate")
        if s is None or e is None:
            continue
        contexts[c.get("id")] = (date.fromisoformat(s.text.strip()), date.fromisoformat(e.text.strip()),
                                 dims[SEGMENT_AXIS])
    by_tag: dict[tuple[str, str], dict[tuple[date, date], float]] = defaultdict(dict)
    wanted = {t for tags in TAGS.values() for t in tags}
    for el in root:
        name = _local(el.tag)
        if name not in wanted or not (el.text or "").strip():
            continue
        ctx = contexts.get(el.get("contextRef"))
        if ctx is None:
            continue
        try:
            v = float(el.text.strip())
        except ValueError:
            continue
        s, e, member = ctx
        by_tag[(member, name)][(s, e)] = v
    out = []
    members = {m for m, _ in by_tag}
    for member in sorted(members):
        for f, tags in TAGS.items():
            tag = next((t for t in tags if (member, t) in by_tag), None)
            if tag is None:
                continue
            for (s, e), v in sorted(by_tag[(member, tag)].items()):
                months = _months(s, e)
                if months is None:
                    continue
                out.append({"segment": label(member), "member": member, "start": s, "end": e,
                            "months": months, "field": f,
                            "value": abs(v) if f in ("capex", "depreciation_amortization") else v})
    return out


#: Sentences about results or risk, not the business: a prospectus says
#: "our AI segment generated revenue of $818 million" and "could adversely
#: affect" of every segment, and matched AIG and Antero Resources on them.
_NOT_DESCRIPTIVE = re.compile(
    r"\$\s?\d|\d+(?:\.\d+)?\s?%|\b(?:19|20)\d\d\b|\bmonths ended\b|\bebitda\b|\bcompared\b|"
    r"\b(?:increase|decrease)[sd]?\b|\badvers|\b(?:could|may|might)\b|\brisks?\b|"
    r"\bloss(?:es)? from operations\b|\brefers? to\b", re.I)


def segment_text(text: str, segments: list[str], limit: int = 80) -> dict[str, str]:
    """What a filing says of each segment alone: descriptive sentences naming
    "<Segment> segment" and no other segment."""
    sents = re.split(r"(?<=[.!?])\s+|\s[•●]\s", re.sub(r"\s+", " ", text))
    out = {}
    for seg in segments:
        others = [o for o in segments if o != seg]
        mine = re.compile(rf"\b{re.escape(seg)}\s+(?:segment|business)\b", re.I)
        theirs = [re.compile(rf"\b{re.escape(o)}\b", re.I) for o in others]
        hits = [s for s in sents if mine.search(s) and len(s) < 800
                and not any(p.search(s) for p in theirs) and not _NOT_DESCRIPTIVE.search(s)]
        out[seg] = " ".join(hits[:limit])
    return out


def _cos(a: dict[str, float], b: dict[str, float]) -> float:
    if len(a) > len(b):
        a, b = b, a
    return sum(x * b.get(t, 0.0) for t, x in a.items())


#: A candidate joins a segment only if its description is at least this much
#: more like that segment's than like the next one's.
MARGIN = 1.25
#: ...and at least this like it at all. A named competitor clears a low bar:
#: a giant's business description is short and general (Meta's opening reads
#: 0.011 against SpaceX's AI segment), and being named says it competes. Any
#: other candidate must actually read like the segment: at SpaceX's 0.008,
#: CrowdStrike joined Space and Pool Corporation joined AI.
MIN_SIMILARITY = 0.008
MIN_SIMILARITY_UNNAMED = 0.04


def assign(segment_vecs: dict[str, dict[str, float]], candidates: dict[str, dict[str, float]],
           named: set[str] = frozenset()) -> dict[str, list[tuple[str, float]]]:
    """{segment: [(peer, similarity)]}, each candidate in at most one segment,
    the one its description most resembles. A competitor the company names
    needs no margin: it was named, so it competes with something here."""
    out: dict[str, list[tuple[str, float]]] = {s: [] for s in segment_vecs}
    if len(segment_vecs) < 2:
        return out
    for peer, v in candidates.items():
        if not v:
            continue
        scores = sorted(((_cos(v, sv), s) for s, sv in segment_vecs.items()), reverse=True)
        (best, seg), (second, _) = scores[0], scores[1]
        if best < (MIN_SIMILARITY if peer in named else MIN_SIMILARITY_UNNAMED):
            continue
        if peer in named or best >= MARGIN * second:
            out[seg].append((peer, round(best, 4)))
    for s in out:
        out[s].sort(key=lambda p: -p[1])
    return out


# ── what fair value reads ────────────────────────────────────────────────────

def summary(rows: list[tuple], as_of: date | None = None) -> list[dict]:
    """Each segment's share of revenue, growth and margins, from the latest
    filed period in which every segment reports revenue.

    `rows` are (segment, field, period_end, months, value, filed). The share
    is over the longest period of the latest filing — six months reads a
    business better than its latest quarter — and is a share of the segments'
    total, which may exceed consolidated revenue by intersegment sales.
    Growth compares the same months a year earlier."""
    rows = [r for r in rows if as_of is None or r[5] <= as_of]
    rev: dict[tuple[date, int], dict[str, float]] = defaultdict(dict)
    other: dict[tuple[str, date, int], dict[str, float]] = defaultdict(dict)
    for seg, f, end, months, v, _ in rows:
        if f == "revenue":
            rev[(end, months)][seg] = v
        else:
            other[(seg, end, months)][f] = v
    segments = {s for v in rev.values() for s in v}
    if len(segments) < 2:
        return []
    complete = [(end, m) for (end, m), v in rev.items() if set(v) == segments and sum(v.values()) > 0]
    if not complete:
        return []
    end, months = max(complete, key=lambda k: (k[0], k[1]))
    cur = rev[(end, months)]
    total = sum(x for x in cur.values() if x > 0)
    prior = next((v for (e, m), v in rev.items() if m == months and abs((end - e).days - 365) <= 20), {})
    out = []
    for seg in sorted(segments):
        r = cur.get(seg, 0.0)
        o = other.get((seg, end, months), {})
        p = prior.get(seg)
        out.append({
            "segment": seg, "period_end": end, "months": months, "revenue": r,
            "revenue_share": max(r, 0.0) / total if total else None,
            "revenue_growth": (r / p - 1) if p and p > 0 and r >= 0 else None,
            "operating_margin": o["operating_income"] / r if r > 0 and "operating_income" in o else None,
            "gross_margin": 1 - o["cost_of_revenue"] / r if r > 0 and "cost_of_revenue" in o else None,
        })
    return out


# ── build ────────────────────────────────────────────────────────────────────

#: A candidate peer must be worth this much: a $50M microcap describing itself
#: in the same words prices nothing a segment of a listed company can be sold at.
MIN_PEER_MCAP = 500e6
#: Closest descriptions to each segment's, taken as candidates.
SEGMENT_TOP_K = 15


def _instance(root: str, cik: int, accession: str) -> bytes:  # pragma: no cover - network
    """The filing's XBRL instance, from the bronze cache or EDGAR."""
    import gzip
    import json
    from pathlib import Path

    from src.ingest import sec

    path = Path(root) / "bronze" / "sec" / "segment_xbrl" / f"{cik}_{accession}.xml.gz"
    if path.exists():
        return gzip.decompress(path.read_bytes())
    acc = accession.replace("-", "")
    idx = json.loads(sec._get(f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/index.json"))
    names = [i["name"] for i in idx["directory"]["item"]]
    inst = next((n for n in names if n.endswith("_htm.xml")), None) or next(
        (n for n in names if n.endswith(".xml") and not re.search(r"_(?:cal|def|lab|pre)\.xml$|FilingSummary", n)), None)
    if inst is None:
        raise FileNotFoundError(f"no XBRL instance in {accession}")
    body = sec._get(f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/{inst}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(body))
    return body


#: Reports read after an IPO: its first year's, and a little more, so a 10-K
#: just after the window still describes the segments the window valued.
REPORT_WINDOW_DAYS = 400


def reports_in_window(sub: dict, older: list[dict], ipo: date) -> list[dict]:
    """The 10-Qs and 10-Ks filed in the year after `ipo`, from a registrant's
    submissions JSON and its overflow pages: a busy filer's first post-IPO
    reports fall off the latest 1,000 filings within a few years."""
    from src.transform.listings import _filings

    out = []
    for form, filed, accession, _ in _filings(sub.get("filings", {}).get("recent", {}), *older):
        d = date.fromisoformat(filed)
        if form in ("10-Q", "10-K") and ipo <= d < ipo + timedelta(days=REPORT_WINDOW_DAYS):
            out.append({"form": form, "filing_date": filed, "accession": accession})
    return out


def _submissions(root: str):  # pragma: no cover - lake
    """cik -> (submissions JSON, overflow pages), read lazily from the newest
    bulk archive."""
    import glob
    import json
    import os
    import zipfile

    archives = sorted(glob.glob(os.path.join(root, "bronze", "sec", "submissions", "dt=*", "submissions.zip")))
    z = zipfile.ZipFile(archives[-1])
    names = set(z.namelist())

    def get(cik: int):
        name = f"CIK{int(cik):010d}.json"
        if name not in names:
            return None
        sub = json.loads(z.read(name))
        older = [json.loads(z.read(f["name"])) for f in sub.get("filings", {}).get("files") or []
                 if f.get("name") in names]
        return sub, older
    return get


def _plain(html: str) -> str:
    import html as h

    return re.sub(r"\s+", " ", h.unescape(re.sub(r"<[^>]+>", " ", html)))


def build(ch, as_of: str, data_dir: str | None = None, since: str | None = None) -> int:  # pragma: no cover
    """Segments and segment peers for every listing since `since` (default:
    the prospectus window), loaded into `segment_financials` and `segment_peers`."""
    import logging
    import os
    from pathlib import Path

    import polars as pl

    from src.load import clickhouse
    from src.transform import business_peers as bp
    from src.transform.prospectus_financials import FETCH_WINDOW_DAYS, _prospectus

    log = logging.getLogger(__name__)
    started = ch.query("SELECT now()").result_rows[0][0]
    root = data_dir or os.environ.get("DATA_DIR", "./data")
    start = date.fromisoformat(since) if since else date.fromisoformat(as_of) - timedelta(days=FETCH_WINDOW_DAYS)
    listings = ch.query("SELECT symbol, cik, argMax(ipo_date, as_of), argMax(accession, as_of), "
                        "argMax(primary_doc, as_of) FROM listings GROUP BY symbol, cik "
                        "HAVING argMax(ipo_date, as_of) >= %(d)s", parameters={"d": start}).result_rows
    fin_rows: list[dict] = []
    segmented: dict[str, tuple[int, str, str, list[str]]] = {}
    submissions = _submissions(root)
    for symbol, cik, ipo_date, accession, doc in listings:
        sub = submissions(int(cik))
        if sub is None:
            continue
        reports = reports_in_window(sub[0], sub[1], ipo_date)
        names: set[str] = set()
        for r in reports:
            try:
                facts = segment_facts(_instance(root, int(cik), r["accession"]))
            except Exception:  # noqa: BLE001
                log.warning("segments: %s %s not read", symbol, r["accession"], exc_info=True)
                continue
            for x in facts:
                fin_rows.append({"symbol": symbol, "cik": int(cik), "accession": r["accession"],
                                 "form": r["form"], "filed": date.fromisoformat(r["filing_date"]),
                                 "segment": x["segment"], "member": x["member"],
                                 "period_start": x["start"], "period_end": x["end"],
                                 "months": x["months"], "field": x["field"], "value": x["value"]})
                if x["field"] == "revenue":
                    names.add(x["segment"])
        if len(names) >= 2:
            segmented[symbol] = (int(cik), accession, doc, sorted(names))

    peer_rows: list[dict] = []
    if segmented:
        docs = {s: (bt or d) for s, d, bt in ch.query(
            "SELECT symbol, argMax(description, filed), argMax(business_text, filed) "
            "FROM company_narrative FINAL GROUP BY symbol").result_rows}
        mcap = dict(ch.query("SELECT symbol, argMax(value, dt) FROM metric_values "
                             "WHERE metric = 'market_cap' AND dt >= today() - 120 GROUP BY symbol").result_rows)
        sym_of = dict(ch.query("SELECT cik, argMax(symbol, ingested_at) FROM company_profiles FINAL "
                               "GROUP BY cik").result_rows)
        for symbol, (cik, accession, doc, names) in segmented.items():
            try:
                text = _plain(_prospectus(root, cik, accession, doc))
            except Exception:  # noqa: BLE001
                log.warning("segments: %s prospectus not read", symbol, exc_info=True)
                continue
            for seg, t in segment_text(text, names).items():
                docs[f"{symbol}::{seg}"] = t
        vecs = bp.vectors(docs)
        near = bp.similar({k: v for k, v in vecs.items()}, k=60)
        for symbol, (cik, _, _, names) in segmented.items():
            seg_vecs = {s: vecs[f"{symbol}::{s}"] for s in names if f"{symbol}::{s}" in vecs}
            if len(seg_vecs) < 2:
                continue
            named = {sym_of.get(c) for (c,) in ch.query(
                "SELECT competitor_cik FROM named_competitors FINAL WHERE cik = %(c)s",
                parameters={"c": cik}).result_rows} - {None}
            business = {p for (p,) in ch.query(
                "SELECT peer FROM business_peers FINAL WHERE symbol = %(s)s", parameters={"s": symbol}).result_rows}
            pool = set(named) | business
            for s in seg_vecs:
                pool |= {o for o, _ in near.get(f"{symbol}::{s}", []) if "::" not in o}
            pool = {p for p in pool if p != symbol and (mcap.get(p) or 0) >= MIN_PEER_MCAP and p in vecs}
            for seg, peers in assign(seg_vecs, {p: vecs[p] for p in pool}, named).items():
                for p, sim in peers:
                    peer_rows.append({"symbol": symbol, "segment": seg, "peer": p, "similarity": sim,
                                      "basis": "named" if p in named else "business"})
    log.info("segments: %d listings, %d with segments, %d figures, %d peer rows",
             len(listings), len(segmented), len(fin_rows), len(peer_rows))
    a = date.fromisoformat(as_of)
    for r in fin_rows + peer_rows:
        r["as_of"] = a
    base = Path(root) / "silver"
    (base / "segment_financials" / f"dt={as_of}").mkdir(parents=True, exist_ok=True)
    (base / "segment_peers" / f"dt={as_of}").mkdir(parents=True, exist_ok=True)
    pl.DataFrame(fin_rows, schema={
        "symbol": pl.Utf8, "cik": pl.Int64, "accession": pl.Utf8, "form": pl.Utf8, "filed": pl.Date,
        "segment": pl.Utf8, "member": pl.Utf8, "period_start": pl.Date, "period_end": pl.Date,
        "months": pl.Int64, "field": pl.Utf8, "value": pl.Float64, "as_of": pl.Date,
    }).write_parquet(base / "segment_financials" / f"dt={as_of}" / "data.parquet")
    pl.DataFrame(peer_rows, schema={
        "symbol": pl.Utf8, "segment": pl.Utf8, "peer": pl.Utf8, "similarity": pl.Float64,
        "basis": pl.Utf8, "as_of": pl.Date,
    }).write_parquet(base / "segment_peers" / f"dt={as_of}" / "data.parquet")
    n = clickhouse.load(ch, "segment_financials", as_of) if fin_rows else 0
    clickhouse.replace_older(ch, "segment_financials", started, n, sorted({r["symbol"] for r in fin_rows}))
    m = clickhouse.load(ch, "segment_peers", as_of) if peer_rows else 0
    clickhouse.replace_older(ch, "segment_peers", started, m, sorted({r["symbol"] for r in peer_rows}))
    return n + m
