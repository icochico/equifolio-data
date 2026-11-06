"""Schedule 13D/13G (activist / >5% beneficial ownership) ingest.

Since 18 December 2024 the SEC takes these as structured XML under new form
types — `SCHEDULE 13D`, `SCHEDULE 13G` and their `/A` amendments — replacing
`SC 13D`/`SC 13G`. `parse_schedule13_xml` reads that format and is the path for
everything filed since. The HTML parser below it remains for older filings.

Pre-2025 filings (`SC 13D`/`SC 13G`) are HTML, not structured XML. But the cover
page uses SEC-mandated boilerplate rows that parse reliably:
    (11) AGGREGATE AMOUNT BENEFICIALLY OWNED ...  <shares>
    (13) PERCENT OF CLASS REPRESENTED BY ROW (11)  <pct>%
    CUSIP No. <cusip>
The CUSIP resolves the subject symbol (via cusip_map); the filer name comes from
the filer's submissions metadata (reliable), not the prose. A filing may list
several reporting persons — we take the largest stake.

`parse_13dg` is pure and fixture-tested; the orchestrator hits the network.
"""
from __future__ import annotations

import re
from pathlib import Path

from src.ingest import sec

_TAG = re.compile(r"<[^>]+>")
_PCT = re.compile(r"PERCENT OF CLASS[^%]{0,160}?([0-9]+(?:\.[0-9]+)?)\s*%", re.I)
_SHARES = re.compile(r"AGGREGATE AMOUNT BENEFICIALLY OWNED[^0-9]{0,80}?([0-9][0-9,]{2,})", re.I)
_CUSIP = re.compile(r"CUSIP\s*(?:No\.?|Number)?\s*[:#]?\s*([0-9A-Za-z]{6,9})", re.I)


def _text(html: str) -> str:
    t = _TAG.sub(" ", html)
    t = t.replace("&#160;", " ").replace("&nbsp;", " ").replace("&#9744;", " ")
    return re.sub(r"\s+", " ", t)


def filing_type(form: str) -> str:
    return "13D" if "13D" in form.upper() else "13G"


def parse_13dg(html: str, *, filer_name: str, form: str,
               cusip_map: dict[str, str]) -> list[dict]:
    """Cover-page HTML -> at most one activist_positions row (largest stake)."""
    plain = _text(html)
    pcts = [float(p) for p in _PCT.findall(plain)]
    if not pcts:
        return []
    cusip_m = _CUSIP.search(plain)
    cusip = (cusip_m.group(1) if cusip_m else "")[:9]
    shares = [int(s.replace(",", "")) for s in _SHARES.findall(plain)]
    return [{
        "symbol": cusip_map.get(cusip, ""),
        "filer_name": filer_name,
        "filing_type": filing_type(form),
        "pct_of_class": max(pcts),
        "shares": float(max(shares)) if shares else None,
    }]


# ---------------------------------------------------------------- XML (2025-)

#: Form types that carry a beneficial-ownership report, old and new.
SCHEDULE_FORMS = frozenset({
    "SCHEDULE 13D", "SCHEDULE 13D/A", "SCHEDULE 13G", "SCHEDULE 13G/A",
    "SC 13D", "SC 13D/A", "SC 13G", "SC 13G/A",
})

_COMMON = re.compile(r"\b(common|ordinary)\b", re.I)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _num(text: str | None) -> float | None:
    if text is None:
        return None
    t = text.strip().replace(",", "").rstrip("%").strip()
    try:
        return float(t)
    except ValueError:
        return None


def _mdy(text: str | None) -> str | None:
    """The schedules write dates MM/DD/YYYY; returns ISO, or None if unparseable."""
    m = re.fullmatch(r"\s*(\d{2})/(\d{2})/(\d{4})\s*", text or "")
    return f"{m.group(3)}-{m.group(1)}-{m.group(2)}" if m else None


def parse_schedule13_xml(xml: str, *, cusip_map: dict[str, str],
                         cik_tickers: dict[str, list[str]] | None = None) -> list[dict]:
    """A SCHEDULE 13D/13G primary document -> at most one activist_positions row.

    One row per filing, for the reporting person with the largest stake (the
    first-listed on a tie): group members usually report the same aggregate,
    and the table keys on
    (symbol, filed, filer). Percent and shares come from the structured cover
    page, never from Item 4, whose 13G `classPercent` is free text ("20%").

    The subject is resolved by CUSIP, which names the exact security. The
    issuer's CIK is a fallback only for a class of common or ordinary shares
    whose CIK maps to a single ticker: a stake in a fund's preferred series
    must not be recorded against its common stock, and a CIK with two listed
    classes cannot say which one."""
    import xml.etree.ElementTree as ET

    try:
        root = ET.fromstring(xml.strip())
    except ET.ParseError:
        return []
    nodes = list(root.iter())
    text = {}
    for n in nodes:                       # first occurrence of each tag wins
        text.setdefault(_local(n.tag), (n.text or "").strip())

    form = text.get("submissionType", "")
    issuer_cik = (text.get("issuerCIK") or text.get("issuerCik") or "").lstrip("0")
    cusips = [(n.text or "").strip().upper() for n in nodes if _local(n.tag) == "issuerCusipNumber"]
    class_title = text.get("securitiesClassTitle", "")
    event = _mdy(text.get("dateOfEvent") or text.get("eventDateRequiresFilingThisStatement"))

    # 13D: reportingPersons/reportingPersonInfo. 13G: coverPageHeaderReportingPersonDetails.
    people = []
    for n in nodes:
        if _local(n.tag) not in ("reportingPersonInfo", "coverPageHeaderReportingPersonDetails"):
            continue
        f = {_local(c.tag): (c.text or "").strip() for c in n.iter()}
        pct = _num(f.get("percentOfClass") or f.get("classPercent"))
        if pct is None:
            continue
        people.append({
            "name": f.get("reportingPersonName", ""),
            "pct": pct,
            "shares": _num(f.get("aggregateAmountOwned")
                           or f.get("reportingPersonBeneficiallyOwnedAggregateNumberOfShares")),
        })
    if not people:
        return []
    # Largest percent; on a tie the first-listed person, who is the filing's
    # lead (group members report the same aggregate a few shares apart).
    top = max(people, key=lambda p: p["pct"])

    from src.transform.cusip import is_valid_cusip

    symbol = next((cusip_map[c] for c in cusips if is_valid_cusip(c) and c in cusip_map), "")
    if not symbol and cik_tickers and _COMMON.search(class_title):
        symbol = common_ticker(cik_tickers.get(issuer_cik, []))
    return [{
        "symbol": symbol,
        "filer_name": top["name"],
        "filing_type": filing_type(form),
        "pct_of_class": top["pct"],
        "shares": top["shares"],
        "event_date": event,
    }]


#: One-letter suffixes that mark a derivative line of a listed base ticker:
#: warrants, units, rights, and the OTC "F" line of a foreign issuer.
_DERIVATIVE_SUFFIX = ("W", "U", "R", "F", "WS")


def common_ticker(tickers: list[str]) -> str:
    """The issuer's single common-stock ticker, or '' when it cannot be told.

    Drops preferred series (`JPM-PC`) and a base ticker's warrants, units,
    rights and OTC lines (`ABCDW`, `ASMLF`). Distinct share classes (`GOOG` /
    `GOOGL`, `BRK-A` / `BRK-B`) stay, and leave the answer ambiguous: a filing
    against the issuer does not say which class."""
    plain = [t for t in tickers if "-P" not in t]
    kept = [t for t in plain
            if not any(t != b and t.startswith(b) and t[len(b):] in _DERIVATIVE_SUFFIX
                       for b in plain)]
    return kept[0] if len(kept) == 1 else ""


def schedule13_xml(submission: str) -> str | None:
    """The SCHEDULE 13D/G primary XML inside a full SGML submission, if any."""
    for m in re.finditer(r"<XML>\s*(.*?)</XML>", submission, re.S):
        body = m.group(1)
        if "edgar/schedule13" in body[:600].lower():
            return body
    return None


def _recent_13dg(cik: str, limit: int) -> list[dict]:
    r = sec.submissions(cik).get("filings", {}).get("recent", {})
    forms = r.get("form", [])
    out: list[dict] = []
    for i, f in enumerate(forms):
        if f in SCHEDULE_FORMS:
            out.append({"form": f, "accession": r["accessionNumber"][i],
                        "primary_doc": r["primaryDocument"][i],
                        "filing_date": r["filingDate"][i]})
            if len(out) >= limit:
                break
    return out


_SCHEMA = {"symbol": "Utf8", "filer_name": "Utf8", "filing_type": "Utf8",
           "pct_of_class": "Float64", "shares": "Float64", "event_date": "Utf8",
           "filed": "Utf8"}


def _write_silver(rows: list[dict], root: Path, as_of: str, part: str | None = None) -> int:
    """A part per call, as for Form 4 and 13F: the real-time poller and the
    daily window both write the day's partition, and a fixed part-data let
    each poll erase the one before from silver. Nothing read, nothing written:
    an empty frame over a part is a loss, not a no-op."""
    import time

    import polars as pl

    if not rows:
        return 0
    part = part or str(time.time_ns())
    out = root / "silver" / "activist_positions" / f"dt={as_of}" / f"part-{part}.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(rows, schema={k: getattr(pl, v) for k, v in _SCHEMA.items()}).write_parquet(out)
    return len(rows)


def _bronze_dir(root: Path, as_of: str) -> Path:
    bdir = root / "bronze" / "edgar" / "activist_positions" / f"dt={as_of}"
    bdir.mkdir(parents=True, exist_ok=True)
    return bdir


def ingest_activist(filer_ciks: list[str], cusip_map: dict[str, str] | None = None,
                    as_of: str | None = None, data_dir=None, limit: int = 8,
                    cik_tickers: dict[str, list[str]] | None = None) -> int:
    """Per-CIK path (a fixed watchlist): each filer's recent 13D/G filings, read
    through the same full-submission path as the market-wide run. Prefer
    `ingest_activist_filings` for that. A filer the SEC no longer serves is
    skipped, not fatal."""
    filings: list[dict] = []
    for cik in filer_ciks:
        cik = str(cik).zfill(10)
        try:
            recent = _recent_13dg(cik, limit)
        except Exception:  # noqa: BLE001
            continue
        filings += [{"cik": cik, "accession": f["accession"], "form": f["form"],
                     "filed": f["filing_date"]} for f in recent]
    return ingest_activist_filings(filings, cusip_map=cusip_map, as_of=as_of,
                                   data_dir=data_dir, cik_tickers=cik_tickers)


def ingest_activist_filings(filings: list[dict], cusip_map: dict[str, str] | None = None,
                            as_of: str | None = None, data_dir=None,
                            cik_tickers: dict[str, list[str]] | None = None,
                            part: str | None = None, workers: int | None = None) -> int:
    """Accession-driven: fetch exactly the 13D/G filings from the daily index — one
    full-submission request each. The structured XML (2025-) is read when present,
    the cover-page HTML otherwise. `filings` = [{cik, company, form, accession,
    filed}]; the daily index lists a filing under both the subject and the filer,
    so accessions are de-duplicated here. Returns position-row count.

    Downloads run on `workers` threads (ACTIVIST_WORKERS, default 6). One at a
    time, a run is bound by network latency at ~2 requests/second; the threads
    fill the host's SEC budget instead, and the shared throttle in `sec._get`
    still caps them all together."""
    import os
    from concurrent.futures import ThreadPoolExecutor

    from src.ingest.submission import primary_html

    cusip_map = cusip_map or {}
    root = Path(data_dir or os.environ.get("DATA_DIR", "./data"))
    as_of = as_of or ""
    bronze = _bronze_dir(root, as_of)
    workers = workers or int(os.environ.get("ACTIVIST_WORKERS", "6"))

    unique: dict[str, dict] = {}
    for f in filings:
        unique.setdefault(f["accession"], f)

    def one(f: dict) -> list[dict]:
        cik, acc = str(f["cik"]).zfill(10), f["accession"]
        cached = bronze / f"{acc}.xml"
        if cached.exists():
            # A filing never changes once accepted: an interrupted run resumes
            # from what it already downloaded instead of fetching it again.
            xml = cached.read_text()
            return [{"event_date": None, **row, "filed": f.get("filed", "")}
                    for row in parse_schedule13_xml(xml, cusip_map=cusip_map, cik_tickers=cik_tickers)]
        try:
            submission = sec.full_submission(cik, acc)
        except Exception:  # noqa: BLE001 - one missing filing must not sink the run
            return []
        xml = schedule13_xml(submission)
        if xml:
            cached.write_text(xml)
            parsed = parse_schedule13_xml(xml, cusip_map=cusip_map, cik_tickers=cik_tickers)
        else:
            html = primary_html(submission, "SC 13")
            if not html:
                return []
            (bronze / f"{cik}__{acc}.htm").write_text(html)
            parsed = parse_13dg(html, filer_name=f.get("company", ""),
                                form=f.get("form", ""), cusip_map=cusip_map)
        return [{"event_date": None, **row, "filed": f.get("filed", "")} for row in parsed]

    rows: list[dict] = []
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for got in pool.map(one, unique.values()):
            rows += got
    return _write_silver(rows, root, as_of, part)
