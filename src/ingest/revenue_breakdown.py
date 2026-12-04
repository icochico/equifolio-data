"""Fetch each periodic report's XBRL and keep its revenue splits.

Two files per filing: the instance (`<doc>_htm.xml`) and its label file
(`<doc>_lab.xml`), which names the company's own segments and products. Only
the revenue and concentration facts are kept in bronze, with the contexts,
units and labels they use: about 5 KB a filing against 160 KB compressed for
the whole instance, which the SEC never changes and can always serve again.

Daily (`ingest:revenue-breakdown`): the last four days' reports. Once for the
universe, or after a parser change that needs more than bronze holds:

    python -m src.ingest.revenue_breakdown backfill [reports per company]
"""
from __future__ import annotations

import gzip
import json
import os
import re
import time
import urllib.error
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

from src.transform.revenue_breakdown import CUSTOMER_TAGS, REVENUE_TAGS, facts

FORMS = ("10-K", "10-Q", "20-F", "40-F", "10-KT", "10-K/A", "10-Q/A", "20-F/A")
#: Forms whose figures are the company's own periodic report, newest per period wins.
REPORTS = ("10-K", "10-Q", "20-F", "40-F", "10-KT")
DATASET = "revenue_breakdown"
THREADS = 6
SCHEMA = {"cik": "Int64", "accession": "Utf8", "form": "Utf8", "filed": "Date", "kind": "Utf8",
          "member": "Utf8", "label": "Utf8", "parent": "Utf8", "scope": "Utf8", "value": "Float64",
          "tag": "Utf8", "period_start": "Date", "period_end": "Date", "months": "Int64",
          "currency": "Utf8", "step": "Float64", "seq": "Int64"}

_XLINK = "{http://www.w3.org/1999/xlink}"


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def trim(xml: bytes, labels: dict[str, str]) -> bytes:
    """The instance reduced to its revenue facts, in document order, with what
    they refer to and the labels of the members they name."""
    root = ET.fromstring(xml)
    wanted = [el for el in root if _local(el.tag) in REVENUE_TAGS + CUSTOMER_TAGS and el.text]
    refs = {el.get("contextRef") for el in wanted}
    units = {el.get("unitRef") for el in wanted}
    out = ['<xbrl xmlns="http://www.xbrl.org/2003/instance">']
    members: set[str] = set()
    for el in root:
        name, i = _local(el.tag), el.get("id")
        if name == "unit" and i in units:
            m = el.find("{*}measure")
            if m is not None and m.text:
                out.append(f"<unit id={quoteattr(i)}><measure>{escape(m.text.strip())}</measure></unit>")
        elif name == "context" and i in refs and el.find(".//{*}typedMember") is None:
            s, e = el.find(".//{*}startDate"), el.find(".//{*}endDate")
            if s is None or e is None:
                continue
            dims = []
            for m in el.iter():
                if _local(m.tag) == "explicitMember":
                    who = (m.text or "").strip()
                    members.add(who)
                    dims.append(f"<explicitMember dimension={quoteattr(m.get('dimension', ''))}>"
                                f"{escape(who)}</explicitMember>")
            out.append(f"<context id={quoteattr(i)}>{''.join(dims)}<period><startDate>{s.text.strip()}"
                       f"</startDate><endDate>{e.text.strip()}</endDate></period></context>")
    for el in wanted:
        a = "".join(f" {k}={quoteattr(el.get(k))}" for k in ("contextRef", "unitRef", "decimals") if el.get(k))
        out.append(f"<{_local(el.tag)}{a}>{escape(el.text.strip())}</{_local(el.tag)}>")
    out += [f"<label for={quoteattr(m)}>{escape(labels[m])}</label>" for m in sorted(members) if m in labels]
    return "".join([*out, "</xbrl>"]).encode()


def read_labels(xml: bytes) -> dict[str, str]:
    """{member: label} from a filing's label file: the plain label, else a terse one."""
    root = ET.fromstring(xml)
    locs: dict[str, str] = {}
    text: dict[str, tuple[int, str]] = {}
    arcs: list[tuple[str, str]] = []
    for el in root.iter():
        name = _local(el.tag)
        if name == "loc":
            frag = (el.get(_XLINK + "href") or "").split("#")[-1]
            locs[el.get(_XLINK + "label")] = frag.replace("_", ":", 1)
        elif name == "label" and el.text:
            role = (el.get(_XLINK + "role") or "").rsplit("/", 1)[-1]
            rank = {"label": 0, "terseLabel": 1, "verboseLabel": 2}.get(role)
            key = el.get(_XLINK + "label")
            if rank is not None and (key not in text or rank < text[key][0]):
                text[key] = (rank, re.sub(r"\s+", " ", el.text).strip())
        elif name == "labelArc":
            arcs.append((el.get(_XLINK + "from"), el.get(_XLINK + "to")))
    best: dict[str, tuple[int, str]] = {}
    for src, dst in arcs:
        if src in locs and dst in text and (locs[src] not in best or text[dst][0] < best[locs[src]][0]):
            best[locs[src]] = text[dst]
    return {m: t for m, (_, t) in best.items()}


def rows_of(trimmed: bytes, filing: dict) -> list[dict]:
    """One filing's silver rows, from its trimmed instance."""
    labels = {el.get("for"): el.text or "" for el in ET.fromstring(trimmed) if _local(el.tag) == "label"}
    filed = date.fromisoformat(str(filing["filed"])[:10])
    return [{"cik": int(filing["cik"]), "accession": filing["accession"], "form": filing["form"], "filed": filed,
             "kind": r.kind, "member": r.member, "label": labels.get(r.member, ""), "parent": r.parent,
             "scope": r.scope, "value": r.value, "tag": r.tag, "period_start": r.start, "period_end": r.end,
             "months": r.months, "currency": r.currency, "step": r.step, "seq": n}
            for n, r in enumerate(facts(trimmed))]


# ── fetch ────────────────────────────────────────────────────────────────────

def _fetch(filing: dict) -> bytes | None:  # pragma: no cover - network
    """A filing's trimmed instance, or None when it has no XBRL."""
    from src.ingest import sec

    base = f"https://www.sec.gov/Archives/edgar/data/{filing['cik']}/{filing['accession'].replace('-', '')}/"

    def get(name: str) -> bytes | None:
        try:
            return sec._get(base + name)
        except urllib.error.HTTPError as e:
            if e.code in (403, 404):
                return None
            raise

    doc = filing.get("doc") or ""
    stem = re.sub(r"\.html?$", "", doc) if doc else ""
    body = get(f"{stem}_htm.xml") if stem else None
    if body is None:
        idx = get("index.json")
        names = [i["name"] for i in json.loads(idx)["directory"]["item"]] if idx else []
        inst = next((n for n in names if n.endswith("_htm.xml")), None)
        if inst is None:
            return None
        stem, body = inst.removesuffix("_htm.xml"), get(inst)
    if not body:
        return None
    # Some filing agents write the labels into the schema itself.
    labels = get(f"{stem}_lab.xml") or get(f"{stem}.xsd")
    return trim(body, read_labels(labels) if labels else {})


def ingest(filings: Iterable[dict], as_of: str, data_dir=None, flush: int = 500) -> int:  # pragma: no cover
    """Read `filings` ({cik, accession, form, filed, doc?}) into silver, one
    part per `flush` of them. Filings already in bronze are not fetched again."""
    import polars as pl

    root = Path(data_dir or os.environ.get("DATA_DIR", "./data"))
    bronze = root / "bronze" / "sec" / "revenue_xbrl" / f"dt={as_of}"
    silver = root / "silver" / DATASET / f"dt={as_of}"
    bronze.mkdir(parents=True, exist_ok=True)
    silver.mkdir(parents=True, exist_ok=True)
    schema = {k: getattr(pl, v) for k, v in SCHEMA.items()}
    rows: list[dict] = []
    read = failed = total = 0

    def write() -> None:
        nonlocal rows, total
        if rows:
            tmp = silver / f".part-{time.time_ns()}.tmp"
            pl.DataFrame(rows, schema=schema).write_parquet(tmp)
            tmp.rename(tmp.with_name(tmp.name[1:].replace(".tmp", ".parquet")))
            total += len(rows)
            rows = []

    def one(f: dict) -> list[dict] | Exception | None:
        path = bronze / f"{int(f['cik'])}_{f['accession']}.xml.gz"
        try:
            if path.exists():
                body = gzip.decompress(path.read_bytes())
            else:
                body = _fetch(f)
                if body is None:
                    return None
                tmp = path.with_suffix(".tmp")
                tmp.write_bytes(gzip.compress(body))
                tmp.rename(path)
            return rows_of(body, f)
        except Exception as exc:  # noqa: BLE001 - one filing must not stop the run
            return exc

    todo = list(filings)
    # Threads wait on downloads; the SEC's request budget is kept host-wide in `sec`.
    with ThreadPoolExecutor(THREADS) as pool:
        for i in range(0, len(todo), flush):
            batch = todo[i:i + flush]
            for f, got in zip(batch, pool.map(one, batch), strict=True):
                if isinstance(got, Exception):
                    failed += 1
                    print(f"[revenue-breakdown] {f['cik']} {f['accession']}: "
                          f"{type(got).__name__} {str(got)[:80]}", flush=True)
                elif got is not None:
                    read += 1
                    rows += got
            write()
            print(f"[revenue-breakdown] {i + len(batch):,} of {len(todo):,} filings, {read:,} read, "
                  f"{failed} failed, {total:,} rows", flush=True)
    print(f"[revenue-breakdown] done: {read:,} read, {failed} failed, {total:,} rows", flush=True)
    return total


def recent(start: date, end: date) -> list[dict]:  # pragma: no cover - network
    """The periodic reports in EDGAR's daily indexes over [start, end]."""
    from datetime import timedelta

    from src.ingest import daily_index

    out, d = [], start
    while d <= end:
        if d.weekday() < 5:
            try:
                out += [{"cik": r["cik"], "accession": r["accession"], "form": r["form"].upper(),
                         "filed": str(r["date"])[:10]}
                        for r in daily_index.fetch_daily_index(d) if r["form"].upper() in FORMS]
            except Exception as exc:  # noqa: BLE001 - one day's index must not stop the run
                print(f"[revenue-breakdown] {d}: index unavailable ({str(exc)[:60]})", flush=True)
        d += timedelta(days=1)
    return out


def latest_reports(sub: dict, per_company: int) -> list[dict]:
    """A registrant's newest periodic reports, newest first."""
    r = sub.get("filings", {}).get("recent", {})
    out = []
    for form, filed, acc, doc in zip(r.get("form", []), r.get("filingDate", []), r.get("accessionNumber", []),
                                     r.get("primaryDocument", []), strict=False):
        if form in REPORTS:
            out.append({"cik": int(sub["cik"]), "accession": acc, "form": form, "filed": filed, "doc": doc})
        if len(out) == per_company:
            break
    return out


def backfill(as_of: str, per_company: int = 5, data_dir=None, ciks: set[int] | None = None) -> int:  # pragma: no cover
    """The newest reports of every company in the universe, from the bulk
    submissions archive, each company's latest report first."""
    import glob
    import zipfile

    from src.db import pg

    root = data_dir or os.environ.get("DATA_DIR", "./data")
    if ciks is None:
        with pg.connect() as conn:
            ciks = {int(s["cik"]) for s in pg.all_symbols(conn) if s.get("cik")}
    z = zipfile.ZipFile(sorted(glob.glob(os.path.join(root, "bronze", "sec", "submissions", "dt=*", "*.zip")))[-1])
    names = set(z.namelist())
    found: list[list[dict]] = []
    for cik in sorted(ciks):
        if (name := f"CIK{cik:010d}.json") in names:
            found.append(latest_reports(json.loads(z.read(name)), per_company))
    ordered = [r[i] for i in range(per_company) for r in found if len(r) > i]
    print(f"[revenue-breakdown] backfill: {len(found):,} companies, {len(ordered):,} reports", flush=True)
    return ingest(ordered, as_of, data_dir)


if __name__ == "__main__":  # pragma: no cover
    import sys

    backfill(date.today().isoformat(), int(sys.argv[2]) if len(sys.argv) > 2 else 5)
