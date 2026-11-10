"""Financial facts read straight from a filing's XBRL instance.

SEC's companyfacts API is what the fundamentals ingest reads, and it lags or
omits filings in ways the filings themselves do not:

* a 20-F on a newer IFRS taxonomy is left out entirely. TSMC's FY2025 20-F
  (filed 2026-04-16, `ifrs-full` 2025-03-27) and Bitdeer's were absent months
  later, so both companies stopped at FY2024 while their filings sat on EDGAR.

Every filing folder carries its instance (for inline XBRL, the extracted
`*_htm.xml`). `parse_instance` turns one into the same shape companyfacts
returns, so the normal pipeline (tag map, currency translation, period
classification) applies unchanged; `merge_into` adds it to a company's
companyfacts document when that document does not already hold the accession.

Scope matches companyfacts: the standard taxonomies (us-gaap, ifrs-full, dei,
srt) and dimensionless contexts only. Company extension elements are not read,
here or there.
"""
from __future__ import annotations

import json
import os
import xml.etree.ElementTree as ET
from typing import NamedTuple

from src.ingest import sec

#: Namespace prefix -> companyfacts taxonomy key, by URI fragment.
_TAXONOMIES = (
    ("fasb.org/us-gaap", "us-gaap"),
    ("xbrl.ifrs.org", "ifrs-full"),
    ("xbrl.sec.gov/dei", "dei"),
    ("fasb.org/srt", "srt"),
)
_XBRLI = "http://www.xbrl.org/2003/instance"
_XSI_NIL = "{http://www.w3.org/2001/XMLSchema-instance}nil"


def _taxonomy(ns: str) -> str | None:
    for fragment, key in _TAXONOMIES:
        if fragment in ns:
            # ifrs-full only, not the ifrs "full" siblings (ifrs-smes etc.)
            if key == "ifrs-full" and "ifrs-full" not in ns:
                return None
            return key
    return None


def _split(tag: str) -> tuple[str, str]:
    """'{ns}Local' -> (ns, Local)."""
    if tag.startswith("{"):
        ns, local = tag[1:].split("}", 1)
        return ns, local
    return "", tag


def _measure(text: str) -> str:
    """'iso4217:USD' -> 'USD'; 'xbrli:shares' -> 'shares'."""
    t = (text or "").strip()
    return t.split(":", 1)[1] if ":" in t else t


def parse_instance(xml: bytes | str, *, accession: str, filed: str) -> dict:
    """An XBRL instance -> a companyfacts-shaped document.

    `{"facts": {taxonomy: {concept: {"units": {unit: [point, ...]}}}}}` where a
    point is `{start?, end, val, accn, fy, fp, form, filed}` — the fields the
    standardizer reads.
    """
    root = ET.fromstring(xml if isinstance(xml, bytes) else xml.encode())

    contexts: dict[str, dict] = {}
    #: Dimensional instants, kept for one purpose: a multi-class filer's cover
    #: states shares outstanding per class and never as a total.
    class_instants: dict[str, str] = {}
    for ctx in root.iter(f"{{{_XBRLI}}}context"):
        if ctx.find(f".//{{{_XBRLI}}}segment") is not None or ctx.find(f".//{{{_XBRLI}}}scenario") is not None:
            inst = ctx.findtext(f"{{{_XBRLI}}}period/{{{_XBRLI}}}instant")
            if inst:
                class_instants[ctx.get("id")] = inst.strip()
            continue  # dimensional: a breakdown, not the reported total
        period = ctx.find(f"{{{_XBRLI}}}period")
        if period is None:
            continue
        inst = period.findtext(f"{{{_XBRLI}}}instant")
        start = period.findtext(f"{{{_XBRLI}}}startDate")
        end = period.findtext(f"{{{_XBRLI}}}endDate")
        if inst:
            contexts[ctx.get("id")] = {"end": inst.strip()}
        elif start and end:
            contexts[ctx.get("id")] = {"start": start.strip(), "end": end.strip()}

    units: dict[str, str] = {}
    for u in root.iter(f"{{{_XBRLI}}}unit"):
        divide = u.find(f"{{{_XBRLI}}}divide")
        if divide is not None:
            num = divide.findtext(f"{{{_XBRLI}}}unitNumerator/{{{_XBRLI}}}measure")
            den = divide.findtext(f"{{{_XBRLI}}}unitDenominator/{{{_XBRLI}}}measure")
            units[u.get("id")] = f"{_measure(num)}/{_measure(den)}"
        else:
            units[u.get("id")] = _measure(u.findtext(f"{{{_XBRLI}}}measure"))

    # Cover-page facts describe the whole filing.
    dei: dict[str, str] = {}
    for el in root:
        ns, local = _split(el.tag)
        if _taxonomy(ns) == "dei" and el.text:
            dei.setdefault(local, el.text.strip())
    fy = dei.get("DocumentFiscalYearFocus")
    meta = {"accn": accession, "filed": filed,
            "fy": int(fy) if fy and fy.isdigit() else None,
            "fp": dei.get("DocumentFiscalPeriodFocus"),
            "form": dei.get("DocumentType")}

    facts: dict[str, dict] = {}
    seen: set[tuple] = set()
    for el in root:
        ns, local = _split(el.tag)
        tax = _taxonomy(ns)
        ref, unit_ref = el.get("contextRef"), el.get("unitRef")
        if tax is None or ref not in contexts or unit_ref is None or el.get(_XSI_NIL) == "true":
            continue
        try:
            val = float((el.text or "").strip())
        except ValueError:
            continue
        unit = units.get(unit_ref)
        if not unit:
            continue
        key = (tax, local, ref, unit)
        if key in seen:
            continue
        seen.add(key)
        val = int(val) if val.is_integer() else val
        point = {**contexts[ref], "val": val, **meta}
        (facts.setdefault(tax, {}).setdefault(local, {"units": {}})["units"]
         .setdefault(unit, []).append(point))
    # The cover share count of a multi-class filer, summed across its classes.
    # SpaceX states 7,696,293,669 Class A and 5,485,486,276 Class B shares and
    # no total; companyfacts drops dimensional facts, so findata had no share
    # count at all and valued SpaceX on a weighted average from a quarter it
    # spent mostly private — 5.9 billion shares against 13.2 billion in issue.
    #
    # One total per cover, not per date: each class may be counted on its own
    # day. IREN's FY2026 10-K counts 394,058,648 Class A shares on 14 August
    # and its 2 Class B shares on 31 July; summed per date that was two
    # "totals", and the 2 became IREN's share count (institutional ownership
    # 11.8 billion percent). The total is dated at the latest class date.
    if "EntityCommonStockSharesOutstanding" not in facts.get("dei", {}):
        total, latest_end = 0.0, None
        for el in root:
            ns, local = _split(el.tag)
            if (_taxonomy(ns) != "dei" or local != "EntityCommonStockSharesOutstanding"
                    or el.get("contextRef") not in class_instants):
                continue
            try:
                v = float((el.text or "").strip())
            except ValueError:
                continue
            total += v
            end = class_instants[el.get("contextRef")]
            latest_end = end if latest_end is None or end > latest_end else latest_end
        if latest_end is not None:
            val = int(total) if float(total).is_integer() else total
            (facts.setdefault("dei", {}).setdefault("EntityCommonStockSharesOutstanding", {"units": {}})
             ["units"].setdefault("shares", []).append({"end": latest_end, "val": val, **meta}))
    return {"facts": facts, "dei": dei}


#: Balance-sheet debt lines a filer may state only per kind of debt.
_BY_TYPE_TAGS = ("LongTermDebtCurrent", "LongTermDebtNoncurrent")
#: The axes that split debt by kind (senior notes, convertibles, term loans).
_DEBT_TYPE_AXES = ("LongtermDebtTypeAxis", "ShortTermDebtTypeAxis")


def debt_by_type(xml: bytes | str, *, accession: str, filed: str) -> dict:
    """Balance-sheet debt a filing states only per kind of debt, summed.

    From June 2026 TeraWulf's balance sheet tags each debt line with the kind
    of debt (`LongtermDebtTypeAxis`: senior notes, convertibles) and states no
    undimensioned figure. companyfacts drops dimensional facts, so its $3.2B
    of senior notes vanished and total debt read $1.6B against $5.2B filed.

    Returns a companyfacts-shaped document holding `LongTermDebtCurrent` and
    `LongTermDebtNoncurrent`, each the sum of its per-type members, only:
    - at a date the filing has a balance sheet for (total assets), so a
      footnote's dated breakdown never stands in for a line;
    - where the filing states no undimensioned figure for that line and date;
    - over two or more kinds, each context carrying the type axis alone.
    Points carry `by_type: True` (see normalize._instruments_beside_long_term_debt).
    """
    root = ET.fromstring(xml if isinstance(xml, bytes) else xml.encode())
    plain: dict[str, str] = {}
    typed: dict[str, tuple[str, str]] = {}          # context -> (instant, member)
    for ctx in root.iter(f"{{{_XBRLI}}}context"):
        inst = ctx.findtext(f"{{{_XBRLI}}}period/{{{_XBRLI}}}instant")
        if not inst:
            continue
        seg = ctx.find(f".//{{{_XBRLI}}}segment")
        if seg is None and ctx.find(f".//{{{_XBRLI}}}scenario") is None:
            plain[ctx.get("id")] = inst.strip()
            continue
        members = list(seg) if seg is not None else []
        if (ctx.find(f".//{{{_XBRLI}}}scenario") is None and len(members) == 1
                and _split(members[0].tag)[1] == "explicitMember"
                and (members[0].get("dimension") or "").split(":")[-1] in _DEBT_TYPE_AXES):
            typed[ctx.get("id")] = (inst.strip(), (members[0].text or "").strip())
    units = {u.get("id"): _measure(u.findtext(f"{{{_XBRLI}}}measure"))
             for u in root.iter(f"{{{_XBRLI}}}unit") if u.find(f"{{{_XBRLI}}}divide") is None}
    dei = {}
    for el in root:
        ns, local = _split(el.tag)
        if _taxonomy(ns) == "dei" and el.text:
            dei.setdefault(local, el.text.strip())
    fy = dei.get("DocumentFiscalYearFocus")
    meta = {"accn": accession, "filed": filed, "fy": int(fy) if fy and fy.isdigit() else None,
            "fp": dei.get("DocumentFiscalPeriodFocus"), "form": dei.get("DocumentType")}

    sheets: dict[str, float] = {}                   # balance-sheet date -> assets
    owed: dict[str, float] = {}                     # balance-sheet date -> liabilities
    stated: set[tuple[str, str]] = set()
    parts: dict[tuple[str, str, str], dict[str, float]] = {}   # (tag, end, unit) -> member -> val
    for el in root:
        ns, local = _split(el.tag)
        if _taxonomy(ns) != "us-gaap" or el.get(_XSI_NIL) == "true":
            continue
        ref = el.get("contextRef")
        if local in ("Assets", "Liabilities") and ref in plain:
            try:
                (sheets if local == "Assets" else owed)[plain[ref]] = float((el.text or "").strip())
            except ValueError:
                pass
        if local not in _BY_TYPE_TAGS:
            continue
        if ref in plain:
            stated.add((local, plain[ref]))
            continue
        if ref not in typed or units.get(el.get("unitRef")) is None:
            continue
        try:
            val = float((el.text or "").strip())
        except ValueError:
            continue
        end, member = typed[ref]
        parts.setdefault((local, end, units[el.get("unitRef")]), {})[member] = val

    sums: dict[tuple[str, str, str], float] = {}
    for (tag, end, unit), by_member in parts.items():
        if end in sheets and (tag, end) not in stated and len(by_member) >= 2:
            sums[(tag, end, unit)] = sum(by_member.values())
    # A subtotal member beside its parts (all notes, and each note) counts the
    # debt twice, and nothing else reconciles the sum: at a date where the
    # kinds sum to more than the company owes in all (its liabilities, else
    # its assets), none of them is taken.
    debt_at: dict[str, float] = {}
    for (_, end, _), total in sums.items():
        debt_at[end] = debt_at.get(end, 0.0) + total
    facts: dict[str, dict] = {}
    for (tag, end, unit), total in sorted(sums.items()):
        if debt_at[end] > owed.get(end, sheets[end]):
            continue
        total = int(total) if float(total).is_integer() else total
        (facts.setdefault("us-gaap", {}).setdefault(tag, {"units": {}})["units"]
         .setdefault(unit, []).append({"end": end, "val": total, **meta, "by_type": True}))
    return {"facts": facts}


#: Undimensioned lines that state the balance sheet's debt as a whole.
_DEBT_LINES = frozenset({"LongTermDebtCurrent", "LongTermDebtNoncurrent", "LongTermDebt",
                         "DebtCurrent",
                         "LongTermDebtAndCapitalLeaseObligations",
                         "DebtLongtermAndShorttermCombinedAmount"})
#: One instrument's figure: on its own it is a part of the debt, not all of it.
_INSTRUMENT_LINES = frozenset({
    "ConvertibleDebt", "ConvertibleDebtCurrent", "ConvertibleDebtNoncurrent",
    "ConvertibleNotesPayable",
    "ConvertibleNotesPayableCurrent", "ConvertibleLongTermNotesPayable", "SeniorNotes",
    "SeniorNotesCurrent", "SeniorLongTermNotes", "SecuredDebt", "SecuredDebtCurrent",
    "SecuredLongTermDebt", "UnsecuredLongTermDebt", "UnsecuredDebtCurrent"})
_PERIODIC = ("10-Q", "10-K", "10-Q/A", "10-K/A")
#: How far back filings are read for per-kind debt (each one once: the result is kept).
DEBT_BY_TYPE_SINCE = "2024-01-01"


def filings_stating_debt_by_type(cf: dict,
                                 since: str = DEBT_BY_TYPE_SINCE) -> list[tuple[str, str]]:
    """Periodic filings whose balance sheet may state its debt only per kind.

    The shape TeraWulf's June and September 2026 10-Qs leave in companyfacts:
    at the balance-sheet date an instrument's figure (its convertibles) and
    none of the lines that state debt as a whole. Only these are read from the
    instance (`add_debt_by_type`). Returns [(accession, filed)].
    """
    g = (cf.get("facts") or {}).get("us-gaap") or {}
    sheet: dict[str, tuple[str, str]] = {}
    for pts in ((g.get("Assets") or {}).get("units") or {}).values():
        for p in pts:
            if p.get("form") in _PERIODIC and p.get("accn") and (p.get("filed") or "") >= since:
                if p["accn"] not in sheet or p["end"] > sheet[p["accn"]][0]:
                    sheet[p["accn"]] = (p["end"], p["filed"])
    tags: dict[str, set[str]] = {}
    for tag in _DEBT_LINES | _INSTRUMENT_LINES:
        for pts in ((g.get(tag) or {}).get("units") or {}).values():
            for p in pts:
                if "start" not in p and sheet.get(p.get("accn"), ("",))[0] == p.get("end"):
                    tags.setdefault(p["accn"], set()).add(tag)
    return sorted(((a, sheet[a][1]) for a, ts in tags.items()
                   if ts & _INSTRUMENT_LINES and not ts & _DEBT_LINES), key=lambda x: x[1])


#: The version of what `debt_by_type` derives from a filing, kept in each
#: cache file. A cache file of another version is read again, and a filing
#: read afresh is a change to its filer (edgar.ingest_fundamentals): bump it
#: when the extraction changes, and the next ingest re-reads and reloads
#: every filer it touches, without a forced ingest.
DEBT_BY_TYPE_VERSION = 1


class DebtByType(NamedTuple):
    #: Points merged into companyfacts.
    points: int
    #: Of those, points from filings read afresh (not from the cache): new to
    #: the filer's normalized rows even when nothing new was filed.
    fresh: int


def add_debt_by_type(cf: dict, cik: int | str, cache_dir, fetch=None,
                     since: str = DEBT_BY_TYPE_SINCE) -> DebtByType:
    """Merge into `cf` the per-kind debt (`debt_by_type`) of the filings that
    may state it (`filings_stating_debt_by_type`). Each filing's instance is
    read once: the result, empty or not, is kept under `cache_dir` by
    accession, so a later ingest (companyfacts is fetched afresh every time)
    merges it again without a request. A cache file is written whole or not
    at all, and one that does not read (truncated, or of another
    DEBT_BY_TYPE_VERSION) is read from the filing again."""
    from pathlib import Path

    cache = Path(cache_dir)
    points = fresh = 0
    for accn, filed in filings_stating_debt_by_type(cf, since):
        path = cache / f"{accn}.json"
        doc = _cached(path)
        new = doc is None
        if new:
            doc = (fetch or _fetch_debt_by_type)(cik, accn, filed)
            if doc is None:
                continue                  # unreadable now: tried again next run
            doc = {**doc, "v": DEBT_BY_TYPE_VERSION}
            cache.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f".{path.name}.tmp")
            try:
                tmp.write_text(json.dumps(doc))
                os.replace(tmp, path)
            finally:
                tmp.unlink(missing_ok=True)
        if doc.get("facts"):
            merge_into(cf, doc)
            n = sum(len(pts) for body in doc["facts"].get("us-gaap", {}).values()
                    for pts in body["units"].values())
            points += n
            fresh += n if new else 0
    return DebtByType(points, fresh)


def _cached(path) -> dict | None:
    """A cache file's document, or None where there is none to trust."""
    try:
        doc = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        print(f"[filing_xbrl] unreadable cache {path.name} ({e}): reading the filing again",
              flush=True)
        return None
    if not isinstance(doc, dict) or doc.get("v") != DEBT_BY_TYPE_VERSION:
        return None
    return doc


def _fetch_debt_by_type(cik: int | str, accession: str,
                        filed: str) -> dict | None:  # pragma: no cover - network
    """The filing's per-kind debt; empty where the filing has no single
    instance to read (kept, so it is not asked again); None where it could
    not be read now (tried again next run)."""
    try:
        url = _find_instance(cik, accession)
    except Exception:  # noqa: BLE001 - SEC unreachable: try again next run
        return None
    if not url:
        return {"facts": {}, "no_instance": True}
    try:
        return debt_by_type(sec._get(url), accession=accession, filed=filed)
    except Exception:  # noqa: BLE001 - an unreadable instance is a skipped filing
        return None


def add_cover_shares(cf: dict, cik: int | str) -> bool:  # pragma: no cover - network
    """Read the cover share count from the latest periodic filing's instance
    when companyfacts does not carry it (multi-class filers). Adds only that
    fact. True when one was added."""
    periodic = ("10-Q", "10-K", "10-Q/A", "10-K/A", "20-F", "40-F")
    latest: tuple[str, str] | None = None
    for key in _FINANCIAL:
        for concept in ((cf.get("facts") or {}).get(key) or {}).values():
            for pts in (concept.get("units") or {}).values():
                for p in pts:
                    if p.get("form") in periodic and p.get("accn") and p.get("filed"):
                        if latest is None or p["filed"] > latest[1]:
                            latest = (p["accn"], p["filed"])
    if latest is None:
        return False
    have = (((cf.get("facts") or {}).get("dei") or {}).get("EntityCommonStockSharesOutstanding") or {})
    if any(p.get("accn") == latest[0] for pts in (have.get("units") or {}).values() for p in pts):
        return False
    extra = fetch_instance(cik, latest[0], latest[1])
    shares = ((extra or {}).get("facts", {}).get("dei") or {}).get("EntityCommonStockSharesOutstanding")
    if not shares:
        return False
    # Filed under the report's period end, not the cover date. A cover count
    # dated on its own (28 July for a June quarter) makes a period holding
    # nothing else, which the standardizer rightly drops as a cover-page
    # artefact — and a multi-class filer has no balance-sheet total to fall
    # back on. The count is as of the cover date, days after the period end:
    # nearer the truth than anything else on file for a company that just
    # listed.
    ends = [p["end"] for key in _FINANCIAL
            for concept in ((cf.get("facts") or {}).get(key) or {}).values()
            for pts in (concept.get("units") or {}).values()
            for p in pts if p.get("accn") == latest[0] and p.get("end")]
    period_end = max(ends) if ends else None
    moved = {"units": {}}
    for unit, pts in (shares.get("units") or {}).items():
        for p in pts:
            q = dict(p)
            if period_end and 0 <= (_days(q["end"]) - _days(period_end)) <= 120:
                q["end"] = period_end
            moved["units"].setdefault(unit, []).append(q)
    merge_into(cf, {"facts": {"dei": {"EntityCommonStockSharesOutstanding": moved}}})
    return True


def _days(iso: str) -> int:
    from datetime import date

    return date.fromisoformat(iso[:10]).toordinal()


#: Taxonomies that carry financial statements. A filing present only through
#: its cover page is not present: companyfacts held TSMC's FY2025 20-F as one
#: dei fact (shares outstanding) and none of its statements.
_FINANCIAL = ("us-gaap", "ifrs-full")


def accessions_in(cf: dict) -> set[str]:
    """Accessions whose financial statements a companyfacts document carries."""
    out: set[str] = set()
    for key, tax in (cf.get("facts") or {}).items():
        if key not in _FINANCIAL:
            continue
        for concept in tax.values():
            for pts in (concept.get("units") or {}).values():
                out.update(p.get("accn") for p in pts if p.get("accn"))
    return out


def merge_into(cf: dict, extra: dict) -> dict:
    """Add an instance's facts to a companyfacts document, in place."""
    facts = cf.setdefault("facts", {})
    for tax, concepts in extra.get("facts", {}).items():
        dst = facts.setdefault(tax, {})
        for concept, body in concepts.items():
            units = dst.setdefault(concept, {"units": {}}).setdefault("units", {})
            for unit, pts in body["units"].items():
                units.setdefault(unit, []).extend(pts)
    return cf


def instance_url(cik: int | str, accession: str) -> str | None:
    """The filing's XBRL instance: the extracted inline instance (`*_htm.xml`),
    else the one .xml that is not a linkbase or the filing summary."""
    try:
        return _find_instance(cik, accession)
    except Exception:  # noqa: BLE001 - no folder, no instance
        return None


def _find_instance(cik: int | str, accession: str) -> str | None:
    """`instance_url`, raising where the filing's index could not be read."""
    folder = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}"
    items = json.loads(sec.get_text(f"{folder}/index.json"))["directory"]["item"]
    names = [i["name"] for i in items]
    for n in names:
        if n.endswith("_htm.xml"):
            return f"{folder}/{n}"
    skip = ("_cal.xml", "_def.xml", "_lab.xml", "_pre.xml", "FilingSummary.xml")
    xml = [n for n in names if n.endswith(".xml") and not n.endswith(skip)]
    return f"{folder}/{xml[0]}" if len(xml) == 1 else None


def fetch_instance(cik: int | str, accession: str, filed: str) -> dict | None:
    url = instance_url(cik, accession)
    if not url:
        return None
    try:
        return parse_instance(sec._get(url), accession=accession, filed=filed)
    except Exception:  # noqa: BLE001 - an unreadable instance is a skipped filing
        return None


def supplement(cf: dict, cik: int | str, filings: list[dict]) -> list[str]:
    """Merge into `cf` every filing in `filings` it does not already hold.
    `filings` = [{accession, filed}]. Returns the accessions added."""
    have = accessions_in(cf)
    added = []
    for f in filings:
        if f["accession"] in have:
            continue
        extra = fetch_instance(cik, f["accession"], f["filed"])
        if extra and extra["facts"]:
            merge_into(cf, extra)
            added.append(f["accession"])
    return added
