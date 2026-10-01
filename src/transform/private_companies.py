"""The company behind a fund's private position.

A listed venture fund (Robinhood Ventures Fund I, Fundrise Innovation Fund,
Destiny Tech100) files each security it holds on Form N-PORT, and a company is
often several of them: Databricks Series K and Series L preferred, Ramp common
and Ramp Series E-3. Many are not even the company's own securities but a
vehicle that holds them — "Quiet OA Access LP", "DXYZ SpaceX I LLC". Grouping
by company is what makes the fund readable, so each position is given:

* ``company`` — a display name, the security's class wording removed;
* ``company_key`` — the same name normalised, for grouping.

The name comes from the filing where the filer says it ("DXYZ SpaceX I LLC
(economic exposure to Space Exploration Technologies Corp., …)"), from the
fund's own shareholder report where it does not (see ``fund_vehicles``), and
from the issuer name otherwise.
"""
from __future__ import annotations

import re

#: "(invested in X …)" / "(economic exposure to X …)" in a vehicle's title.
_VIA = re.compile(r"\((?:economic exposure to|invested in|exposure to)\s+(.+)\)\s*$", re.I)

#: Where the security's description begins inside a company name.
_CLASS = re.compile(
    r"(?:[,.]?\s+|\s+-\s+|,\s*)(?:"
    r"(?:Series|Class)\s+[\w-]+.*"
    r"|(?:[A-Z0-9-]{1,4}\s+)?(?:Ordinary|Preferred|Common|Profit Participation)\b.*"
    r"|\d[\d.]*%.*"
    r"|SAFE\b.*"
    r"|(?:senior\s+|subordinated\s+)*(?:convertible|promissory)\b.*"
    r")$",
    re.I,
)

#: A trailing parenthetical that describes the security or a jurisdiction:
#: "(Series L Preferred Stock)", "(United Kingdom) (Ordinary Shares)".
_PAREN = re.compile(r"\s*\((?:[^()]*\b(?:Stock|Shares|Series|Class|Units|Kingdom|States)\b[^()]*)\)\s*$", re.I)

#: Words that end a company name without telling one company from another.
_SUFFIXES = {
    "inc", "incorporated", "corp", "corporation", "co", "company", "pbc", "ltd",
    "limited", "llc", "lp", "plc", "sa", "ag", "nv", "bv", "gmbh", "group",
    "holdings", "holding", "global",
}

#: Names a reader knows a company by, where the legal name is not it.
_KNOWN_AS = {
    "space exploration technologies": "SpaceX",
    "eleven labs": "ElevenLabs",
    "mercorio": "Mercor",
    "stryder": "Handshake",
}


def _clean(name: str) -> str:
    name = name.strip()
    while True:
        stripped = _PAREN.sub("", name)
        if stripped == name:
            break
        name = stripped
    name = _CLASS.sub("", name)
    # "Stryder Corp. dba Handshake" is Handshake.
    if m := re.search(r"\bdba\s+(.+)$", name, re.I):
        name = m.group(1)
    return name.strip(" ,.-")


#: A holding vehicle's own name: a partnership, an LLC or a fund. Used only for
#: positions no source has resolved to a company.
_VEHICLE_NAME = re.compile(r"(?:\b(?:LP|L\.P\.|LLC|L\.L\.C\.|SPV)|\bFund\b.*)\s*$", re.I)


def is_vehicle_name(name: str) -> bool:
    """Whether `name` reads as a holding vehicle rather than an operating company."""
    return bool(_VEHICLE_NAME.search(name.strip(" ,.")))


def company_key(name: str) -> str:
    """Normalised for grouping: "OpenAI Group PBC" and "OpenAI Global LLC" agree."""
    words = re.sub(r"[^a-z0-9 ]+", " ", name.lower().replace(".io", "io")).split()
    while len(words) > 1 and words[-1] in _SUFFIXES:
        words.pop()
    return " ".join(words)


def company_of(issuer: str, title: str = "") -> str:
    """The display name of the company a position is in."""
    for text in (title, issuer):
        if text and (m := _VIA.search(text)):
            name = _clean(m.group(1))
            break
    else:
        name = _clean(issuer or title)
    return _KNOWN_AS.get(company_key(name), name)
