"""13F-HR (institutional holdings) scraper + pure information-table parser.

The 13F information table XML lists one <infoTable> per holding (issuer, CUSIP,
value, shares). `parse_13f_infotable` is pure and namespace-tolerant; holder_cik
and period_end come from the filing metadata (passed by the scraper). CUSIP->
symbol resolution is a separate lookup (13F reports CUSIP, not ticker).

CLI:  python -m src.ingest.thirteenf 0001067983   # Berkshire Hathaway
"""
from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from src.ingest import sec
from src.ingest.form4 import _f, _strip_ns


def parse_13f_infotable(xml: str) -> list[dict]:
    """Share positions from a 13F information table.

    Two kinds of row are dropped, matching `thirteenf_bulk.holdings_frame`,
    because neither is a share count and summing them into one misstates the
    holding:

    - **`putCall` marks an option.** A manager reporting a put on 1,000,000
      shares holds a bearish position, not a million shares; kept as a holding
      it would appear in the issuer's holder list as a shareholder and inflate
      institutional ownership. A real filing sampled here carried puts on 1m
      NVIDIA and 5m Palantir shares among eight rows.
    - **`sshPrnamtType` of `PRN` is a principal amount**, the face value of a
      convertible or other debt instrument. It is denominated in dollars, so
      reading it as a share count adds an arbitrary number to the register.

    The bulk quarterly loader has always applied both filters. This parser
    serves the daily-index path and backfill, writing to the same table, so
    without them one table is filled by two parsers that disagree about what a
    row means.
    """
    root = _strip_ns(ET.fromstring(xml))
    rows: list[dict] = []
    for it in root.findall("./infoTable"):
        cusip = (it.findtext("cusip") or "").strip()
        shares = _f(it.findtext("./shrsOrPrnAmt/sshPrnamt"))
        if not cusip or shares is None:
            continue
        if (it.findtext("putCall") or "").strip():
            continue
        # Absent means shares: the element is optional and older filings omit
        # it, so requiring "SH" outright would drop ordinary share positions.
        amt_type = (it.findtext("./shrsOrPrnAmt/sshPrnamtType") or "SH").strip().upper()
        if amt_type and amt_type != "SH":
            continue
        rows.append({
            "issuer": (it.findtext("nameOfIssuer") or "").strip(),
            "cusip": cusip,
            "title_of_class": (it.findtext("titleOfClass") or "").strip(),
            "value": _f(it.findtext("value")),
            "shares": shares,
        })
    return rows


def _find_infotable_doc(cik: str, accession: str) -> str | None:
    """Pick the information-table XML from the filing's index JSON."""
    import json

    acc = accession.replace("-", "")
    idx = json.loads(
        sec._get(f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc}/index.json")
    )
    for item in idx.get("directory", {}).get("item", []):
        name = item.get("name", "")
        if name.endswith(".xml") and "infotable" in name.lower():
            return name
    # fallback: any xml that isn't the primary_doc header
    for item in idx.get("directory", {}).get("item", []):
        if item.get("name", "").endswith(".xml") and "primary_doc" not in item["name"]:
            return item["name"]
    return None


def consolidate_positions(entries: list[dict]) -> list[dict]:
    """Sum an info table's repeated lines into one position per security.

    A 13F info table is not one line per holding. A manager splits a single
    position across lines by investment discretion (SOLE / DEFINED / OTHER) and
    by which other manager shares it — Texas Instruments arrives as 24 separate
    entries from one filer. The position is their sum; any single line
    understates it, usually severely.

    This matters beyond arithmetic: the serving table is a ReplacingMergeTree
    keyed on `(symbol, period_end, holder_cik)`, so unsummed lines do not merely
    sit there being individually small — all but one are silently discarded on
    merge. Consolidating here is what makes the stored row mean "this filer's
    position in this security".

    Order is preserved (first appearance wins) so the output stays diffable
    against the filing.
    """
    totals: dict[str, dict] = {}
    for e in entries:
        cur = totals.get(e["cusip"])
        if cur is None:
            totals[e["cusip"]] = {**e}
            continue
        cur["shares"] = (cur["shares"] or 0.0) + (e["shares"] or 0.0)
        # `value` is optional in a way `shares` is not: keep None + None as None
        # rather than turning an absent value into a reported zero.
        if e["value"] is not None:
            cur["value"] = (cur["value"] or 0.0) + e["value"]
    return list(totals.values())


def holdings_rows(xml: str, *, holder_cik: str, holder_name: str, period_end: str,
                  filed: str, cusip_map: dict[str, str]) -> list[dict]:
    """Info-table XML + filing metadata -> institutional_holdings rows. Pure.
    CUSIP is resolved to a ticker via cusip_map (blank when unmapped).
    Repeated lines for one security are summed — see `consolidate_positions`."""
    out: list[dict] = []
    for r in consolidate_positions(parse_13f_infotable(xml)):
        out.append({
            "holder_cik": int(holder_cik),
            "holder_name": holder_name,
            "symbol": cusip_map.get(r["cusip"], ""),
            "cusip": r["cusip"],
            "issuer": r["issuer"],
            "period_end": period_end,
            "shares": r["shares"],
            "value": r["value"],
            "filed": filed,
        })
    return out


#: How far an information table may outrun its own cover page before it is
#: taken for someone else's. On 14 August 2026 Sixth Street Partners' 13F-HR
#: declared 9 positions worth $579M and carried a 3,438-row, $751bn table:
#: Charles Schwab Investment Management's, attached by their shared filing
#: agent, and restated the same day. Both counts must be exceeded: covers are
#: often sloppy the other way (an entry total of 945,089 for 372 rows is a
#: dollar figure typed in the wrong box), and one alone is too weak a signal.
COVER_OVERRUN = 3.0


def table_matches_cover(entries: int, value: float, cover: dict) -> bool:
    """False when the attached table is several times what the filing's own
    cover page declares, in both entries and value. Pure."""
    ce, cv = cover.get("entries"), cover.get("value")
    if not ce or not cv:
        return True
    return not (entries > COVER_OVERRUN * ce and value > COVER_OVERRUN * cv)


def resolve_amendments(filings: list[dict]) -> tuple[list[dict], list[tuple[int, str]]]:
    """Which of a manager's filings for a quarter stand. Pure.

    `filings` carry cik, period_end, filed, accession and amendment ("" for an
    original, "RESTATEMENT", "NEW HOLDINGS"). A restatement replaces every
    earlier report for the quarter — the positions it leaves out are gone, not
    kept — and an original filed later replaces too; a NEW HOLDINGS amendment
    adds to whatever stands. So per manager and quarter, the latest original
    or restatement stands with the NEW HOLDINGS amendments filed after it.

    Returns the filings kept and the (cik, period_end) pairs whose standing
    report is a restatement: rows already loaded for those from an earlier
    report must be removed (`drop_superseded`).
    """
    groups: dict[tuple[int, str], list[dict]] = {}
    for f in filings:
        groups.setdefault((int(f["cik"]), f["period_end"]), []).append(f)
    kept: list[dict] = []
    restated: list[tuple[int, str]] = []
    for key, fs in groups.items():
        fs = sorted(fs, key=lambda f: (f["filed"], f["accession"]))
        bases = [i for i, f in enumerate(fs) if f.get("amendment") != "NEW HOLDINGS"]
        start = bases[-1] if bases else 0
        kept += fs[start:]
        if bases and fs[start].get("amendment") == "RESTATEMENT":
            restated.append(key)
    return kept, restated


def drop_superseded(ch, restated: list[tuple[int, str]], since: str) -> int:
    """After a restatement's rows are loaded, delete what it replaced: the
    manager's rows for that quarter ingested before `since` (a ClickHouse
    `now()` read before the load). Returns the pairs touched."""
    if not restated:
        return 0
    keys = ", ".join(f"({int(c)}, '{p}')" for c, p in sorted(set(restated)))
    ch.command("ALTER TABLE institutional_holdings DELETE "
               f"WHERE (holder_cik, period_end) IN ({keys}) "
               f"AND ingested_at < toDateTime('{since}') SETTINGS mutations_sync = 1")
    return len(set(restated))


_SCHEMA = {"holder_cik": "Int64", "holder_name": "Utf8", "symbol": "Utf8",
           "cusip": "Utf8", "issuer": "Utf8", "period_end": "Utf8",
           "shares": "Float64", "value": "Float64", "filed": "Utf8"}


def _write_silver(rows: list[dict], root: Path, as_of: str) -> int:
    # A part file per call, as for Form 4: the real-time poller, the daily
    # crawl and a backfill all write today's partition, and one fixed
    # `data.parquet` let whichever ran last erase the others' rows from silver.
    import time

    import polars as pl
    out = root / "silver" / "institutional_holdings" / f"dt={as_of}" / f"part-{time.time_ns()}.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(rows, schema={k: getattr(pl, v) for k, v in _SCHEMA.items()}).write_parquet(out)
    return len(rows)


def _bronze_dir(root: Path, as_of: str) -> Path:
    bdir = root / "bronze" / "edgar" / "institutional_holdings" / f"dt={as_of}"
    bdir.mkdir(parents=True, exist_ok=True)
    return bdir


def ingest_institutional(ciks: list[str], cusip_map: dict[str, str] | None = None,
                         as_of: str | None = None, data_dir=None, limit: int = 1) -> int:
    """Per-CIK path (fixed watchlist / seed fallback): fetch each manager's latest
    13F-HR. Prefer `ingest_institutional_filings` for market-wide runs."""
    import os

    cusip_map = cusip_map or {}
    root = Path(data_dir or os.environ.get("DATA_DIR", "./data"))
    as_of = as_of or ""
    bronze = _bronze_dir(root, as_of)

    rows: list[dict] = []
    for cik in ciks:
        cik = str(cik).zfill(10)
        name = sec.submissions(cik).get("name", "")
        for f in sec.recent_filings(cik, "13F-HR", limit=limit):
            doc = _find_infotable_doc(cik, f["accession"])
            if not doc:
                continue
            xml = sec.get_text(sec.doc_url(cik, f["accession"], doc))
            (bronze / f"{cik}__{f['accession']}.xml").write_text(xml)
            rows += holdings_rows(xml, holder_cik=cik, holder_name=name,
                                  period_end=f["report_date"], filed=f["filing_date"],
                                  cusip_map=cusip_map)
    return _write_silver(rows, root, as_of)


def ingest_institutional_filings(filings: list[dict], cusip_map: dict[str, str] | None = None,
                                 as_of: str | None = None, data_dir=None,
                                 done: list[dict] | None = None,
                                 restated: list[tuple[int, str]] | None = None) -> int:
    """Accession-driven: fetch exactly the 13F-HR filings from the daily index — one
    full-submission request each (carries the info table, the cover page and the
    report period, so no submissions.json/index.json lookup). `filings` = [{cik,
    company, accession, filed}]. Returns holding-row count.

    A table several times its own cover page is skipped (`table_matches_cover`);
    originals and amendments are resolved per manager and quarter
    (`resolve_amendments`), and the quarters a restatement now stands for are
    appended to `restated` for the caller to `drop_superseded` after loading."""
    import os

    from src.ingest import thirteenf_standing
    from src.ingest.submission import cover_summary, infotable_xml, period_of_report

    cusip_map = cusip_map or {}
    root = Path(data_dir or os.environ.get("DATA_DIR", "./data"))
    as_of = as_of or ""
    bronze = _bronze_dir(root, as_of)

    candidates: list[dict] = []
    foreign: list[dict] = []
    for f in filings:
        cik, acc = str(f["cik"]).zfill(10), f["accession"]
        try:
            sub = sec.full_submission(cik, acc)
        except OSError:
            continue  # not in `done`: retried by the next poll or daily window
        xml = infotable_xml(sub)
        if done is not None:
            # Read, whatever it held. Only these may be marked seen: marking a
            # failed fetch seen lost BlackRock's, Vanguard's and FMR's June 2026
            # 13Fs for good — no later run would try them again.
            done.append(f)
        if not xml:
            continue
        (bronze / f"{cik}__{acc}.xml").write_text(xml)
        cover = cover_summary(sub)
        entries = parse_13f_infotable(xml)
        if not table_matches_cover(len(entries), sum(e["value"] or 0 for e in entries), cover):
            print(f"[13f] {f.get('company', cik)} {acc}: a {len(entries)}-row table under "
                  f"a cover declaring {cover['entries']:.0f}; skipped as another filer's",
                  flush=True)
            foreign.append({"cik": int(cik), "period_end": period_of_report(sub) or "",
                            "filed": f.get("filed", ""), "accession": acc})
            continue
        period = period_of_report(sub) or ""
        candidates.append({"cik": int(cik), "period_end": period, "filed": f.get("filed", ""),
                           "accession": acc, "amendment": cover["amendment"],
                           "rows": holdings_rows(xml, holder_cik=cik,
                                                 holder_name=f.get("company", ""),
                                                 period_end=period, filed=f.get("filed", ""),
                                                 cusip_map=cusip_map)})
    kept, newly_restated = resolve_amendments(candidates)
    thirteenf_standing.record(root, candidates)
    thirteenf_standing.record_same_day(root, candidates + foreign)
    if restated is not None:
        restated += newly_restated
    return _write_silver([r for c in kept for r in c["rows"]], root, as_of)


if __name__ == "__main__":
    cik = (sys.argv[1] if len(sys.argv) > 1 else "0001067983").zfill(10)
    filings = sec.recent_filings(cik, "13F-HR", limit=1)
    if not filings:
        print("no 13F-HR filings found")
        raise SystemExit
    f = filings[0]
    doc = _find_infotable_doc(cik, f["accession"])
    rows = parse_13f_infotable(sec.get_text(sec.doc_url(cik, f["accession"], doc)))
    tot = sum(r["value"] or 0 for r in rows)
    print(f"{len(rows)} holdings, report {f['report_date']}, total value {tot:,.0f}")
    for r in sorted(rows, key=lambda x: -(x["value"] or 0))[:8]:
        print(f"  {r['issuer'][:28]:28} {r['cusip']}  {r['shares']:>14,.0f}  {r['value']:>14,.0f}")
