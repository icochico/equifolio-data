"""House members' disclosures, from the Clerk of the House: trades (periodic
transaction reports) and holdings (annual reports, Schedule A).

Reports typed into the Clerk's system are PDFs with real text. Some members
still file on paper; those are pictures, and are listed as not readable.
"""
from __future__ import annotations

import io
import re
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, datetime

from src.investors.oge import RANGES

INDEX = "https://disclosures-clerk.house.gov/public_disc/financial-pdfs/{year}FD.zip"
#: Holdings may be larger than a trade's last range.
_VALUES = {**RANGES, 1: 1000, 1000: 15000}
_DATE = r"\d{1,2}/\d{1,2}/\d{4}"
_TRADE = re.compile(rf"^(?:(?P<owner>SP|JT|DC)\s+)?(?P<asset>.*?)\s*\b(?P<side>P|S \(partial\)|S|E)\s+(?P<date>{_DATE})\s+"
                    rf"(?P<told>{_DATE})\s+(?P<amount>\$[\d,]+(?:\.\d\d)?(?:\s*-\s*(?:\$[\d,]+)?)?|(?:Spouse/DC )?Over \$[\d,]+)(?P<rest>.*)$")
_VALUE = r"\$[\d,]+ -(?: \$[\d,]+)?|Over \$[\d,]+|None\b|Undetermined"
_HOLDING = re.compile(rf"^(?P<asset>.*?)(?:^|\s)(?:(?P<owner>SP|JT|DC)\s+)?(?P<value>{_VALUE})(?P<rest>.*)$")
_TICKER = re.compile(r"\(([A-Z]{1,5}(?:[.\-/][A-Z]{1,2})?)\)")
_TYPE = re.compile(r"\[([A-Z0-9]{2})\]")
#: Lines that end an asset: filing status, location, description, a new page's
#: heading. The form's small capitals lose their letters: "F S: New".
_END = re.compile(r"^(F\w* S\w*:|S\w* O\w*:|D\w*:|L\w*:|C\w*:|\* For|Filing ID|I [CV] D|C S)")
#: A new page repeats the table's heading, in the middle of an asset as often as not.
_HEADING = re.compile(r"^(ID Owner|Asset Owner|Type Date|Type$|Date$|Gains >|\$200\?|\$1,000\?)")
_KIND = {"ST": "stock", "OP": "option", "EF": "fund", "MF": "fund", "GS": "bond", "CS": "bond", "AB": "stock", "OL": "other"}


def index(raw: bytes) -> list[dict]:
    """A year's list of filings. Pure."""
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        root = ET.fromstring(z.read(next(n for n in z.namelist() if n.endswith(".xml"))))
    out = []
    for m in root:
        r = {c.tag: (c.text or "").strip() for c in m}
        try:
            filed = datetime.strptime(r["FilingDate"], "%m/%d/%Y").date()
        except (KeyError, ValueError):
            continue
        out.append({"last": r["Last"], "seat": r["StateDst"], "type": r["FilingType"], "filed": filed,
                    "year": int(r["Year"]), "doc_id": r["DocID"]})
    return out


def url(doc: dict) -> str:
    folder = "ptr-pdfs" if doc["type"] == "P" else "financial-pdfs"
    return f"https://disclosures-clerk.house.gov/public_disc/{folder}/{doc['year']}/{doc['doc_id']}.pdf"


def text_of(pdf: bytes) -> str:
    import pdfplumber

    with pdfplumber.open(io.BytesIO(pdf)) as d:
        return "\n".join((p.extract_text() or "") for p in d.pages).replace("\x00", "")


def _day(s: str) -> date | None:
    try:
        return datetime.strptime(s, "%m/%d/%Y").date()
    except ValueError:
        return None


def _span(text: str) -> tuple[int, int | None] | None:
    m = re.search(r"\$([\d,]+)(\.\d\d)?", text)
    if not m:
        return None
    if m[2]:
        exact = int(m[1].replace(",", ""))
        return (exact, exact) if exact else None
    low = int(m[1].replace(",", ""))
    if "Over" in text:
        return low + (low % 10 == 0), None
    return (low, _VALUES[low]) if low in _VALUES else None


def _asset(parts: list[str]) -> tuple[str, str, str]:
    """(name, ticker, kind) from the lines an asset was wrapped over."""
    text = " ".join(parts)
    text = re.sub(r"(?:Over )?\$[\d,]+(?: -)?|gfedcb?|\bnmlkji?\b", " ", text)
    t, k = _TICKER.findall(text), _TYPE.search(text)
    kind = _KIND.get(k[1], "other") if k else "other"
    name = re.sub(r"\s+", " ", _TYPE.sub(" ", _TICKER.sub(" ", text)))
    name = re.split(r"\s(?:Dividends|Capital Gains|Interest|Partnership|Tax-Deferred)\b", name)[0]
    # An account's name comes first: "Schwab IRA ⇒ Apple Inc."
    name = re.split(r"\s*(?:⇒|=>)\s*", name)[-1]
    name = re.sub(r"\s+Income(,.*)?$", "", name)
    return name.strip(" -,"), (t[-1].replace(".", "-").replace("/", "-") if t else ""), kind


def _blocks(text: str, start: re.Pattern):
    """Each match of `start` with the lines that follow until the asset ends."""
    m, more = None, []
    # The heading runs on from the last line of the page before.
    text = re.sub(r"(ID Owner Asset|Asset Owner Value)", r"\n\1", text)
    for line in (raw.strip() for raw in text.splitlines()):
        if _HEADING.match(line):
            continue
        hit = start.match(line)
        if hit or _END.match(line):
            if m:
                told = re.match(r"F\w* S\w*:\s*(\w+)", line)
                yield m, more, told[1] if told else ""
            m, more = hit, []
        elif m and len(more) < 4:
            more.append(line)
    if m:
        yield m, more, ""


def trades(text: str, filed: date) -> tuple[list[dict], int]:
    """(trades, rows that could not be read) of a periodic report. Pure."""
    rows, bad = [], 0
    for n, (m, more, status) in enumerate(_blocks(text, _TRADE), 1):
        traded, span = _day(m["date"]), _span(m["amount"])
        if not traded or not span or not date(2012, 1, 1) <= traded <= filed:
            bad += 1
            continue
        name, ticker, kind = _asset([m["asset"], m["rest"], *more])
        rows.append({"line": n, "asset": name, "symbol": ticker, "kind": kind, "owner": m["owner"] or "",
                     "side": {"P": "buy", "S": "sell", "E": "exchange"}.get(m["side"], "sell_partial"),
                     "traded": traded, "low": span[0], "high": span[1], "status": status.lower()})
    return rows, bad


def holdings(text: str) -> list[dict]:
    """What an annual report's Schedule A lists, with a value range each. Pure."""
    body = re.split(r"\n\s*S\w* B\w*: ", text)[0]
    rows = []
    for n, (m, more, _) in enumerate(_blocks(body, _HOLDING), 1):
        span = _span(m["value"])
        name, ticker, kind = _asset([m["asset"], *(re.sub(r"\s(?:Dividends|None|Capital).*", "", x) for x in more)])
        if span and (ticker or kind in ("stock", "fund")):
            rows.append({"line": n, "asset": name, "symbol": ticker, "kind": kind, "owner": m["owner"] or "",
                         "low": span[0], "high": span[1]})
    return rows
