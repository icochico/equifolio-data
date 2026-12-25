"""Who runs a company and how they have done, from its own filings.

Officers are read from Section 16 filings (Form 4): every officer files one when
shares vest or are sold, so the past year's filers are the current team, each with
the title the company gave them. Nothing says when someone leaves, but a successor
filing under the same office does.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, timedelta

from src.transform.person_name import forward_name


@dataclass(frozen=True)
class Filer:
    """One insider's filings under one title."""
    name: str
    title: str
    first: date
    last: date
    sold: float = 0.0
    bought: float = 0.0


@dataclass(frozen=True)
class Photo:
    person: str
    url: str
    page: str
    credit: str
    license: str


_NOT_OFFICER = re.compile(r"^\s*(?:|director|.*10\s*%.*|other|member.*|former.*|.*\b(?:emeritus|former|retired)\b.*)\s*$", re.I)
_CEO = re.compile(r"chief executive|\bceo\b", re.I)
#: What may stand beside "CEO" for the whole company's; more names a division.
_RANK = re.compile(r"^(?:chairman|chair|president|founder|co|director|interim|acting|executive|officer|"
                   r"principal|vice|board|and|the|of|\s)*$")
#: An office one person holds, and the order the page lists them in.
_OFFICES = [
    ("chair", re.compile(r"chair(?:man|woman|person)?\b", re.I)),
    ("cfo", re.compile(r"chief financial|\bcfo\b", re.I)),
    ("coo", re.compile(r"chief operating|\bcoo\b", re.I)),
    ("legal", re.compile(r"general counsel|chief legal|\bgc\b|\bclo\b", re.I)),
    ("accounting", re.compile(r"accounting officer|\bcao\b|\bpao\b|controller", re.I)),
]
_RANKS = {"ceo": 0, "chair": 1, "cfo": 2, "coo": 3, "": 4, "legal": 5, "accounting": 6}
#: Titles several people share at once.
_SHARED = re.compile(r"^(?:(?:group|executive|senior|vice|exec|sr|evp|svp|vp|president|officer|see|remarks)[\s.,]*)+$", re.I)
_WORDS = {"evp": "Executive Vice President", "svp": "Senior Vice President", "vp": "Vice President",
          "gc": "General Counsel", "sec": "Secretary", "ops": "Operations", "exec": "Executive", "sr": "Senior",
          "pres": "President", "cao": "Chief Accounting Officer", "pao": "Principal Accounting Officer",
          "chf": "Chief", "off": "Officer", "ofcr": "Officer", "dir": "Director", "ceo": "CEO", "cfo": "CFO", "coo": "COO"}
MAX_OFFICERS = 9


def office(title: str) -> str:
    if _CEO.search(title):
        rest = re.sub(r"[^a-z]+", " ", re.sub(r"chief executive(?: officer)?|\bceo\b", " ", title.lower()))
        if _RANK.match(rest):
            return "ceo"
        return ""
    return next((k for k, p in _OFFICES if p.search(title)), "")


def plain_title(title: str) -> str:
    """"EVP, General Counsel and Sec" -> "Executive Vice President, General Counsel and Secretary"."""
    t = " ".join(title.split())
    if re.fullmatch(r"see remarks?\.?|officer", t, re.I):
        return "Officer"
    t = re.sub(r"\b[A-Za-z]+\b\.?", lambda m: _WORDS.get(m.group(0).rstrip(".").lower(), m.group(0)), t)
    if t.isupper() and re.search(r"[A-Z]{5}", t):
        t = re.sub(r"[A-Za-z]+", lambda m: m.group(0).upper() if m.group(0) in ("CEO", "CFO", "COO")
                   else m.group(0).capitalize(), t)
    return t


def team(filers: list[Filer], today: date) -> list[Filer]:
    """The current officers, the chief executive first."""
    latest: dict[str, Filer] = {}
    sold: dict[str, float] = {}
    bought: dict[str, float] = {}
    for f in filers:
        sold[f.name] = sold.get(f.name, 0) + f.sold
        bought[f.name] = bought.get(f.name, 0) + f.bought
        if f.name not in latest or (f.last, f.first) > (latest[f.name].last, latest[f.name].first):
            latest[f.name] = f
    held = [f for f in latest.values() if not _NOT_OFFICER.match(f.title) and f.last >= today - timedelta(days=400)]
    # One office, one holder: whoever took the title last.
    out: dict[str, Filer] = {}
    for f in sorted(held, key=lambda f: (f.first, f.last)):
        o = office(f.title)
        one = o and not re.search(r"\bco-", f.title, re.I) and not (o == "chair" and re.search(r"vice", f.title, re.I))
        key = o if one else (f.name if _SHARED.match(f.title) or o else f.title.lower())
        out[key] = f
    ranked = sorted(out.values(), key=lambda f: (_RANKS[office(f.title)], -f.last.toordinal()))[:MAX_OFFICERS]
    return [Filer(f.name, f.title, f.first, f.last, sold[f.name], bought[f.name]) for f in ranked]


_NICK = {"bob": "rob", "bill": "wil", "jim": "jam", "tony": "ant", "mike": "mic", "dick": "ric", "jeff": "jef",
         "ted": "edw", "liz": "eli", "kate": "kat", "andy": "and", "ed": "edw", "al": "alb", "jack": "joh"}


def _tokens(name: str) -> list[str]:
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return [t for t in re.findall(r"[a-z]+", s.replace("'", "")) if t not in ("jr", "sr", "ii", "iii", "iv", "md", "phd")]


def photo_of(filed_name: str, photos: list[Photo]) -> Photo | None:
    """The company's photographed person this filer is: the same surname, and a
    first name that starts alike ("Huang Jen Hsun" is Jensen Huang). None when two fit."""
    words = _tokens(filed_name)
    if len(words) < 2:
        return None
    fits = {}
    for p in photos:
        t = _tokens(p.person)
        if len(t) < 2 or t[-1] != words[0]:
            continue
        first = _NICK.get(t[0], t[0][:3])
        if any(w[:3] == first for w in words[1:] if len(w) >= 2):
            fits.setdefault(p.person, p)
    return next(iter(fits.values())) if len(fits) == 1 else None


def officers(filers: list[Filer], photos: list[Photo], today: date) -> list[dict]:
    out = []
    for f in team(filers, today):
        p = photo_of(f.name, photos)
        out.append({
            "name": p.person if p else forward_name(f.name), "title": plain_title(f.title),
            "office": office(f.title) or None, "sold": f.sold, "bought": f.bought, "last_filed": f.last,
            "photo": {"url": p.url, "page": p.page, "credit": p.credit, "license": p.license} if p else None})
    return out


def forecasts(guided: list[tuple], actuals: list[tuple[str, date, float]], today: date, limit: int = 8) -> dict | None:
    """Revenue against the company's own forecast: quarters, or years for one
    that guides by the year only. Rows of `guided` are (scope, fiscal_year,
    fiscal_quarter, period_end, low, high, filed).

    A quarter is held against the last forecast before it was reported, a year
    against the first one given for it. A company that stopped guiding has no record."""
    by_scope: dict[str, list[dict]] = {}
    for scope, ptype in (("quarter", "quarterly"), ("year", "annual")):
        real = [(e, v) for t, e, v in actuals if t == ptype]
        seen: dict[tuple, tuple] = {}
        for g in guided:
            if g[0] != scope:
                continue
            key, filed = (g[1], g[2]), g[6]
            old = seen.get(key)
            if old is None or (filed > old[6] if scope == "quarter" else filed < old[6]):
                seen[key] = g
        rows = []
        for _, fy, fq, end, low, high, filed in seen.values():
            near = [(abs((e - end).days), e, v) for e, v in real if abs((e - end).days) <= 10]
            if not near:
                continue
            _, e, v = min(near)
            mid = (low + high) / 2
            # A forecast of half or twice the result is of something else: a segment, another currency.
            if filed > e + timedelta(days=60) or not mid or not 0.5 < v / mid < 2:
                continue
            rows.append({"period_end": e, "fiscal_year": fy, "fiscal_quarter": fq or None,
                         "low": low, "high": high, "actual": v})
        by_scope[scope] = sorted(rows, key=lambda r: r["period_end"])[-limit:]
    for scope in ("quarter", "year"):
        rows = by_scope[scope]
        if len(rows) >= 3 and rows[-1]["period_end"] >= today - timedelta(days=200 if scope == "quarter" else 480):
            return {"scope": scope, "rows": rows}
    return None


def cash(rows: list[tuple[str, date, str, float]]) -> dict | None:
    """The last twelve months' free cash flow, buybacks and dividends. Rows are
    (period_type, period_end, field, value)."""
    q: dict[date, dict[str, float]] = {}
    y: dict[date, dict[str, float]] = {}
    for ptype, end, field, value in rows:
        (q if ptype == "quarterly" else y).setdefault(end, {})[field] = value
    ends = sorted((e for e, v in q.items() if "operating_cash_flow" in v), reverse=True)[:4]
    year = max((e for e, v in y.items() if "operating_cash_flow" in v), default=None)
    # Every quarter has its capex, or none ever does: a quarter filed without
    # it counted as zero spent, and Valero's free cash flow was its whole
    # operating cash flow.
    spends = any("capex" in v for v in (*q.values(), *y.values()))
    whole = not spends or all("capex" in q[e] for e in ends)
    if (len(ends) == 4 and whole and (ends[0] - ends[3]).days < 290
            and (year is None or ends[0] >= year)):
        parts, end = [q[e] for e in ends], ends[0]
    elif year and (not spends or "capex" in y[year]):
        parts, end = [y[year]], year
    else:
        return None
    total = lambda f: sum(abs(p.get(f, 0.0)) for p in parts)  # noqa: E731
    return {"period_end": end, "free_cash_flow": sum(p["operating_cash_flow"] for p in parts) - total("capex"),
            "buybacks": total("buybacks"), "dividends": total("dividends_paid")}
