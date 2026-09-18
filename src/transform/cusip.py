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


def _ambiguous_issuer_names(holdings: list[dict]) -> set[str]:
    """Normalised issuer names that cover more than one CUSIP.

    A fund family files every one of its products under one abbreviated issuer
    name: 339 distinct CUSIPs arrive as "ISHARES TR", 91 as "SPDR SERIES". Matching
    those on name alone hands every product the ticker of whichever company shares
    the name — 339 iShares ETFs became SU (Suncor), 91 SPDR funds became STT.

    The symbol side of the match was already guarded against this; the holdings
    side was not. One name over many securities cannot be resolved by name, so
    every CUSIP under it is dropped: a blank symbol is a gap, a wrong ticker is
    someone else's position.
    """
    by_name: dict[str, set[str]] = {}
    for h in holdings:
        by_name.setdefault(normalize_name(h["issuer"]), set()).add(h["cusip"])
    return {name for name, cusips in by_name.items() if len(cusips) > 1}


_CUSIP_CHARS = {**{str(d): d for d in range(10)},
                **{chr(ord("A") + i): 10 + i for i in range(26)},
                "*": 36, "@": 37, "#": 38}


def is_valid_cusip(cusip: str) -> bool:
    """A real CUSIP: nine characters whose last is the standard check digit, and
    not a placeholder.

    Filers write `000000000` when a security has no CUSIP (a private fund, an
    unlisted class). It passes the check-digit test (eight zeros check to 0),
    so it is rejected by name: it was mapped by issuer-name match to "N/A" ->
    Nano Labs (NA), and every holding reported under it became a Nano Labs
    position."""
    c = (cusip or "").strip().upper()
    if len(c) != 9 or c[:6] == "000000" or not all(ch in _CUSIP_CHARS for ch in c[:8]):
        return False
    total = 0
    for i, ch in enumerate(c[:8]):
        v = _CUSIP_CHARS[ch] * (2 if i % 2 else 1)
        total += v // 10 + v % 10
    return c[8] == str((10 - total % 10) % 10)


#: Issuer "names" that are the absence of one.
_PLACEHOLDER_NAMES = {"", "NA", "N A", "NONE", "UNKNOWN", "TBD"}


def bootstrap(holdings: list[dict], symbols: list[dict]) -> tuple[list[dict], list[dict]]:
    """Return (mapping rows [cusip,ticker,issuer], unmatched rows [cusip,issuer]).

    Only names that identify exactly one security on both sides are mapped. That
    is a deliberately small yield — the ETF families and the abbreviated tail
    ("BANK AMERICA", "OCCIDENTAL PETE") stay unmatched until a licensed CUSIP
    feed or a `titleOfClass`-aware match resolves them.
    """
    by_name = _index_symbols(symbols)
    ambiguous = _ambiguous_issuer_names(holdings)

    mapping: dict[str, dict] = {}
    unmatched: dict[str, dict] = {}
    for h in holdings:
        cusip = h["cusip"]
        if cusip in mapping:
            continue
        if not is_valid_cusip(cusip) or re.sub(r"[^A-Z ]", " ", (h["issuer"] or "").upper()).strip() in _PLACEHOLDER_NAMES:
            # A placeholder matches whatever company shares its "name": reported
            # as unmatched, never mapped.
            unmatched[cusip] = {"cusip": cusip, "issuer": h["issuer"]}
            continue
        name = normalize_name(h["issuer"])
        m = None if name in ambiguous else by_name.get(name)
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
