"""The newest N-PORT of the funds that hold private companies, from EDGAR.

The SEC's quarterly N-PORT data set (`nport.py`) is published a quarter in
arrears: on 1 October the newest one covers filings made April–June, so a
fund's June portfolio, filed in August, is not in it. For an index ETF that lag
hardly matters. For a listed venture fund it is most of the story — Robinhood
Ventures Fund I went from 53% cash to 32% between March and June and bought
OpenAI and SpaceX in between.

So for the funds whose portfolios are mostly private, this reads each NPORT-P
filed since their newest period on file straight from EDGAR, and writes rows in
the same shape as the bulk ingest. Which funds is decided by the data: any fund
with at least a quarter of its assets in restricted or level-3 positions.
"""
from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from pathlib import Path

from src.ingest.nport import CASH_CAT, COLUMNS, FILING_COLUMNS, KEPT_CATS, PRIVATE_OTHER, private_id

#: The share of a fund in restricted or level-3 positions that marks it as a
#: private-markets fund.
PRIVATE_SHARE = 25.0
DATASET = "fund_holdings_edgar"
FILINGS_DATASET = "fund_filings_edgar"


def _text(node, tag: str) -> str:
    el = node.find(tag)
    return (el.text or "").strip() if el is not None and el.text else ""


def _strip_ns(root) -> None:
    for el in root.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]


def parse_filing(xml: bytes | str, cusip_map: dict[str, str] | None = None) -> list[dict]:
    """One NPORT-P `primary_doc.xml` → `etf_holdings` rows. Pure.

    Applies the bulk ingest's rules: equity, preferred, cash vehicles and
    private portfolio companies; a positive balance; a synthetic key for a
    position with no CUSIP; one row per security.
    """
    import re

    root = ET.fromstring(xml)
    _strip_ns(root)
    gen = root.find(".//genInfo")
    if gen is None:
        return []
    period = _text(gen, "repPdDate")
    series = _text(gen, "seriesId")
    cik = _text(gen, "regCik").lstrip("0")
    fund_series_id = series or (f"CIK{cik.zfill(10)}" if cik else "")
    name = _text(gen, "seriesName")
    fund_name = name if name and name != "N/A" else _text(gen, "regName")
    if not period or not fund_series_id:
        return []

    cusip_map = cusip_map or {}
    private_other = re.compile(PRIVATE_OTHER)
    rows: dict[str, dict] = {}
    for sec in root.iter("invstOrSec"):
        cond = sec.find("assetConditional")
        cat = _text(sec, "assetCat") or (cond.get("assetCat", "") if cond is not None else "")
        desc = cond.get("desc", "") if cond is not None else ""
        if not (cat in KEPT_CATS or (cat == "OTHER" and private_other.search(desc))):
            continue
        try:
            shares = float(_text(sec, "balance") or 0)
            value = float(_text(sec, "valUSD") or 0)
            pct = float(_text(sec, "pctVal") or 0)
        except ValueError:
            continue
        if shares <= 0:
            continue
        issuer = _text(sec, "name")
        title = _text(sec, "title")
        cusip = _text(sec, "cusip")
        real = bool(re.fullmatch(r"[A-Za-z0-9]{9}", cusip)) and cusip != "000000000"
        key = cusip if real else private_id(title or issuer)
        ticker_el = sec.find("identifiers/ticker")
        ticker = (ticker_el.get("value", "") if ticker_el is not None else "").strip().upper()
        ticker = cusip_map.get(cusip, "") if real and cusip in cusip_map else ticker
        level = _text(sec, "fairValLevel")
        row = rows.get(key)
        if row is None:
            rows[key] = {
                "fund_series_id": fund_series_id, "fund_name": fund_name, "period_end": period,
                "holding_ticker": ticker, "holding_cusip": key, "issuer": issuer,
                "shares": shares, "value": value, "pct": pct, "asset_cat": cat, "title": title,
                "fair_value_level": "" if level == "N/A" else level,
                "restricted": 1 if _text(sec, "isRestrictedSec") == "Y" else 0,
                "country": _text(sec, "invCountry"),
            }
        else:
            row["shares"] += shares
            row["value"] += value
            row["pct"] += pct
    return [{c: r[c] for c in COLUMNS} for r in rows.values()]


def parse_filing_totals(xml: bytes | str) -> dict | None:
    """One NPORT-P `primary_doc.xml` → its `fund_filings` row: net and total
    assets at the period it reports. Pure."""
    root = ET.fromstring(xml)
    _strip_ns(root)
    gen, info = root.find(".//genInfo"), root.find(".//fundInfo")
    if gen is None or info is None:
        return None
    rows = parse_filing(xml) or [{}]
    series, period = rows[0].get("fund_series_id"), _text(gen, "repPdDate")
    if not series:
        cik = _text(gen, "regCik").lstrip("0")
        series = f"CIK{cik.zfill(10)}" if cik else ""
    if not series or not period:
        return None

    def money(tag: str) -> float | None:
        try:
            return float(_text(info, tag))
        except ValueError:
            return None

    name = _text(gen, "seriesName")
    return {"fund_series_id": series, "fund_name": name if name and name != "N/A" else _text(gen, "regName"),
            "period_end": period, "net_assets": money("netAssets"), "total_assets": money("totAssets")}


def private_funds(ch) -> list[tuple[str, str, str]]:
    """(series id, CIK, newest period on file) of each private-markets fund.

    Restricted or level-3 positions at the fund's newest period, measured
    against its own net assets. Cash vehicles are never either.
    """
    rows = ch.query(
        "WITH latest AS (SELECT fund_series_id, max(period_end) AS pe FROM etf_holdings GROUP BY fund_series_id) "
        "SELECT h.fund_series_id, any(t.cik), any(l.pe) "
        "FROM etf_holdings AS h FINAL "
        "INNER JOIN latest AS l ON l.fund_series_id = h.fund_series_id AND l.pe = h.period_end "
        "INNER JOIN (SELECT series_id, any(cik) AS cik FROM fund_tickers GROUP BY series_id) AS t "
        "  ON t.series_id = h.fund_series_id "
        f"WHERE h.asset_cat != '{CASH_CAT}' "
        "GROUP BY h.fund_series_id "
        "HAVING sumIf(h.pct, h.restricted = 1 OR h.fair_value_level = '3') >= {share:Float64}",
        parameters={"share": PRIVATE_SHARE},
    ).result_rows
    return [(str(s), str(c), str(pe)) for s, c, pe in rows if c]


def newer_filings(cik: str, after: str, fetch=None) -> list[dict]:
    """NPORT-P filings of `cik` valued after `after`, oldest first."""
    from src.ingest import sec

    subs = (fetch or sec.submissions)(cik)
    r = subs.get("filings", {}).get("recent", {})
    out = []
    for i, form in enumerate(r.get("form", [])):
        if form not in ("NPORT-P", "NPORT-P/A"):
            continue
        report = r["reportDate"][i]
        if report and report > after:
            doc = r["primaryDocument"][i].rsplit("/", 1)[-1]  # the raw XML, not its XSL rendering
            out.append({"accession": r["accessionNumber"][i], "report_date": report,
                        "doc": doc, "amendment": form.endswith("/A")})
    # An amendment replaces its original for the same period: read it last.
    return sorted(out, key=lambda f: (f["report_date"], f["amendment"]))


def ingest(ch, as_of: str, cusip_map=None, data_dir: str | None = None) -> int:  # pragma: no cover - network
    """Write every newer filing of every private-markets fund to silver."""
    import polars as pl

    from src.ingest import sec

    data_dir = data_dir or os.environ.get("DATA_DIR", "./data")
    funds = private_funds(ch)
    wanted = {series for series, _, _ in funds}
    # A trust files one N-PORT per series under one CIK, so a CIK's filings are
    # read once however many of its series qualify; each filing's rows say
    # which series they are.
    by_cik: dict[str, str] = {}
    for _series, cik, latest in funds:
        by_cik[cik] = min(latest, by_cik.get(cik, latest))
    rows: list[dict] = []
    totals: dict[tuple, dict] = {}
    for cik, latest in by_cik.items():
        try:
            for f in newer_filings(cik, latest):
                xml = sec._get(sec.doc_url(cik, f["accession"], f["doc"]))
                total = parse_filing_totals(xml)
                if total and total["fund_series_id"] in wanted:
                    totals[(total["fund_series_id"], total["period_end"])] = total
                got = [r for r in parse_filing(xml, cusip_map) if r["fund_series_id"] in wanted]
                if not got:
                    continue
                # Rows from a later read of the same period (an amendment) win.
                key = (got[0]["fund_series_id"], got[0]["period_end"])
                rows = [r for r in rows if (r["fund_series_id"], r["period_end"]) != key] + got
                print(f"[nport-edgar] {key[0]} {key[1]} {f['accession']}: {len(got)} positions", flush=True)
        except Exception as exc:  # noqa: BLE001 - one fund is not the run
            print(f"[nport-edgar] CIK {cik}: {str(exc)[:120]}", flush=True)
    out = Path(data_dir) / "silver" / DATASET / f"dt={as_of}" / "data.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".parquet.tmp")
    pl.DataFrame(rows, schema={c: (pl.Float64 if c in ("shares", "value", "pct") else
                                   pl.UInt8 if c == "restricted" else pl.Utf8) for c in COLUMNS}).write_parquet(tmp)
    os.replace(tmp, out)
    if totals:
        from src.ingest.nport import write_filings

        write_filings([pl.DataFrame(list(totals.values()), schema={
            c: (pl.Float64 if c in ("net_assets", "total_assets") else pl.Utf8) for c in FILING_COLUMNS})],
            data_dir, as_of, dataset=FILINGS_DATASET)
    return len(rows)
