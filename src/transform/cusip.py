"""CUSIP -> ticker bootstrap by issuer-name matching.

13F holdings carry CUSIP + issuer name; the symbol master has ticker/CIK/name.
There is no free CUSIP<->ticker feed, so we bootstrap by normalized-name match —
which resolves the clean majority; the abbreviated tail ("BANK AMERICA",
"OCCIDENTAL PETE") needs manual review or a licensed feed. Names that map to two
tickers (dual-class) are treated as ambiguous and skipped. Pure + fixture-tested;
a live demo matches Berkshire's 13F against the SEC symbol master.

CLI:  python -m src.transform.cusip            # live Berkshire match report
"""
from __future__ import annotations

import re
import sys

# Corporate designators / joiners dropped before comparing (position-independent).
_SUFFIX = {"INC", "CORP", "CORPORATION", "CO", "COMPANY", "LTD", "LLC", "PLC",
           "LP", "HOLDINGS", "HLDGS", "GROUP", "TRUST", "THE", "SA", "NV", "AG",
           "OF", "AND"}
# 13F issuer names use terse abbreviations; expand to the symbol-master spelling.
_ABBREV = {"FINL": "FINANCIAL", "PETE": "PETROLEUM", "INTL": "INTERNATIONAL",
           "HLDG": "HOLDINGS", "COMMUN": "COMMUNICATIONS", "SVCS": "SERVICES"}
_CLASS = re.compile(r"\b(CL|CLASS)\s+[A-C]\b|\bCOM\b|\bNEW\b")


def normalize_name(name: str) -> str:
    s = re.sub(r"[^A-Z0-9 ]", " ", (name or "").upper())
    s = _CLASS.sub(" ", s)
    toks = [_ABBREV.get(t, t) for t in s.split() if t and t not in _SUFFIX]
    return "".join(toks)


_COMMON = re.compile(r"^[A-Z]+$")  # plain common-stock ticker (no -PI/-B/.WS suffix)


def _index_symbols(symbols: list[dict]) -> dict[str, dict]:
    """Normalized name -> the one symbol to map it to.

    Preferred/class tickers (COF-PI, LEN-B) share an issuer's name; prefer the
    plain common-stock ticker. Only two *plain* tickers colliding (GOOGL/GOOG)
    is genuinely ambiguous and dropped.
    """
    groups: dict[str, list[dict]] = {}
    for s in symbols:
        n = normalize_name(s["name"])
        if n:
            groups.setdefault(n, []).append(s)

    by_name: dict[str, dict] = {}
    for n, group in groups.items():
        common = [s for s in group if _COMMON.match(s["ticker"])]
        if len(common) == 1:
            by_name[n] = common[0]
        elif not common and len({s["ticker"] for s in group}) == 1:
            by_name[n] = group[0]
        # else: multiple plain tickers -> genuinely ambiguous, skip
    return by_name


def bootstrap(holdings: list[dict], symbols: list[dict]) -> tuple[list[dict], list[dict]]:
    """Return (mapping rows [cusip,ticker,issuer], unmatched rows [cusip,issuer])."""
    by_name = _index_symbols(symbols)

    mapping: dict[str, dict] = {}
    unmatched: dict[str, dict] = {}
    for h in holdings:
        cusip = h["cusip"]
        if cusip in mapping:
            continue
        m = by_name.get(normalize_name(h["issuer"]))
        if m:
            mapping[cusip] = {"cusip": cusip, "ticker": m["ticker"], "issuer": h["issuer"]}
        else:
            unmatched[cusip] = {"cusip": cusip, "issuer": h["issuer"]}
    unmatched = {c: v for c, v in unmatched.items() if c not in mapping}
    return list(mapping.values()), list(unmatched.values())


if __name__ == "__main__":
    from src.ingest import sec
    from src.ingest.symbols import fetch_symbols
    from src.ingest.thirteenf import _find_infotable_doc, parse_13f_infotable

    cik = (sys.argv[1] if len(sys.argv) > 1 else "0001067983").zfill(10)  # Berkshire
    f = sec.recent_filings(cik, "13F-HR", limit=1)[0]
    doc = _find_infotable_doc(cik, f["accession"])
    holdings = parse_13f_infotable(sec.get_text(sec.doc_url(cik, f["accession"], doc)))
    mapped, unmatched = bootstrap(holdings, fetch_symbols())
    total = len(mapped) + len(unmatched)
    print(f"matched {len(mapped)}/{total} distinct CUSIPs ({100*len(mapped)//max(total,1)}%)")
    print("samples:", [(m["ticker"], m["issuer"]) for m in mapped[:6]])
    print("unmatched:", [u["issuer"] for u in unmatched[:6]])
