"""Extract individual documents from an EDGAR full-submission `.txt` (SGML).

A filing's `.txt` wraps the SEC header plus every document. Accession-driven
ingest fetches this one file and pulls out the piece each parser needs, so no
per-CIK submissions.json or per-accession index.json request is required. Pure
(regex on the SGML) and fixture-tested.
"""
from __future__ import annotations

import re

_OWNERSHIP = re.compile(r"<ownershipDocument>.*?</ownershipDocument>", re.DOTALL)
_INFOTABLE = re.compile(r"<((?:\w+:)?informationTable)[\s>].*</\1>", re.DOTALL)
_PERIOD = re.compile(r"CONFORMED PERIOD OF REPORT:\s*(\d{8})")
_DOCUMENT = re.compile(r"<DOCUMENT>(.*?)</DOCUMENT>", re.DOTALL)
_TYPE = re.compile(r"<TYPE>([^\r\n<]+)")
_TEXT = re.compile(r"<TEXT>(.*?)</TEXT>", re.DOTALL)


def ownership_xml(txt: str) -> str | None:
    """The Form 3/4/5 ownershipDocument XML."""
    m = _OWNERSHIP.search(txt)
    return m.group(0) if m else None


def infotable_xml(txt: str) -> str | None:
    """The 13F information-table XML (namespace prefix preserved)."""
    m = _INFOTABLE.search(txt)
    return m.group(0) if m else None


def period_of_report(txt: str) -> str | None:
    """CONFORMED PERIOD OF REPORT from the SEC header, as ISO YYYY-MM-DD (13F
    report date; not present in the info table itself)."""
    m = _PERIOD.search(txt)
    if not m:
        return None
    d = m.group(1)
    return f"{d[:4]}-{d[4:6]}-{d[6:8]}"


def primary_html(txt: str, type_prefix: str = "SC 13") -> str | None:
    """Body of the first <DOCUMENT> whose <TYPE> starts with `type_prefix` (the
    13D/G cover page), excluding exhibits."""
    up = type_prefix.upper()
    for doc in _DOCUMENT.findall(txt):
        tm = _TYPE.search(doc)
        if tm and tm.group(1).strip().upper().startswith(up):
            xm = _TEXT.search(doc)
            if xm:
                return xm.group(1)
    return None
