"""Laws, rules and presidential actions, from the official record.

Two sources, both free and keyless: govinfo's bulk data for bills that have
passed a chamber, and the Federal Register for rules and presidential
documents. This module only collects: what each document is, where it stands
and since when are read off the record by code, never by a model. What it
means is `src/transform/policy_read.py`, and what it means for one company is
`src/transform/policy_impact.py`.
"""

from __future__ import annotations

import html
import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta

log = logging.getLogger(__name__)

GOVINFO = "https://www.govinfo.gov/bulkdata"
FEDREG = "https://www.federalregister.gov/api/v1/documents.json"
_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; policy-reader)"}

#: Text versions printed once a chamber has passed the bill.
PASSED = ("eh", "es", "eah", "eas", "enr")
#: Resolutions of approval and disapproval are law too.
BILL_TYPES = ("hr", "s", "hjres", "sjres")
#: Agencies whose every rule is read; elsewhere only rules the government
#: itself calls significant (Executive Order 12866).
AGENCIES = (
    "industry-and-security-bureau",
    "foreign-assets-control-office",
    "centers-for-medicare-medicaid-services",
    "federal-reserve-system",
    "comptroller-of-the-currency",
    "u-s-customs-and-border-protection",
)
#: Section 301 tariffs are published as notices, not rules.
NOTICE_AGENCIES = ("trade-representative-office-of-united-states",)

#: A bill still unsigned this long after reaching the President has no entry
#: in the record we can rely on: the Constitution gives ten days, Sundays
#: excepted, and the record follows within about two weeks.
PRESENTED_DAYS = 30

#: Stages worth reading. Most bills one chamber passes never become law
#: (800 of the 1,176 in the year to December 2026 were still there).
OPEN_STAGES = ("passed_both", "presented", "enacted", "proposed_rule", "final_rule")


@dataclass(frozen=True)
class Doc:
    id: str
    source: str
    title: str
    url: str
    published: date
    stage: str
    stage_date: date
    effective: date | None
    #: Changes when the text does, so an amended bill is read again.
    text_key: str
    text_url: str
    abstract: str = ""


def fetch(url: str, accept: str = "*/*", tries: int = 4) -> bytes:  # pragma: no cover - network
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={**_HEADERS, "Accept": accept})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or i == tries - 1:
                raise
        except (urllib.error.URLError, TimeoutError):
            if i == tries - 1:
                raise
        time.sleep(2**i)
    raise RuntimeError("unreachable")


# ── bills ────────────────────────────────────────────────────────────────────


def congress_of(day: date) -> int:
    """The Congress sitting on `day`; a new one starts on 3 January of odd years."""
    year = day.year if (day.month, day.day) >= (1, 3) else day.year - 1
    return (year - 1789) // 2 + 1


def congress_end(congress: int) -> date:
    return date(1789 + 2 * congress, 1, 3)


_NAME = re.compile(r"BILLS-(\d+)([a-z]+?)(\d+)([a-z]+\d*)\.xml")


def passed_bills(listings: Iterable[dict], since: date) -> set[tuple[int, str, int]]:
    """(congress, type, number) of the bills with a passed text dated since."""
    out = set()
    for listing in listings:
        for f in listing.get("files", []):
            m = _NAME.fullmatch(f.get("justFileName") or f.get("name") or "")
            if not m or m[4] not in PASSED:
                continue
            stamp = datetime.strptime(f["formattedLastModifiedTime"], "%d-%b-%Y %H:%M").date()
            if stamp >= since:
                out.add((int(m[1]), m[2], int(m[3])))
    return out


_AMENDED = re.compile(r"with (an )?amendments?\b|as amended|, amended")
#: One chamber taking the other's amendment, or both a conference report.
_SETTLED = re.compile(
    r"(agreed|agree) to (the )?(house|senate) amendments?|conference report agreed to|"
    r"agreed to (the )?conference report"
)


def bill_stage(
    actions: list[tuple[date, str]], congress: int, today: date, enrolled: bool = False
) -> tuple[str, date] | None:
    """Where the bill stands and since when; None before a chamber has passed it."""
    found: dict[str, date] = {}
    chambers: dict[str, date] = {}
    amended: set[str] = set()
    settled = enrolled
    for day, text in sorted(actions):
        t = text.lower()
        if "became public law" in t:
            found["enacted"] = day
        elif "vetoed" in t and "veto message" not in t:
            found["vetoed"] = day
        elif t.startswith("presented to president"):
            found["presented"] = day
        for name in ("house", "senate"):
            if re.search(rf"passed/agreed to in {name}|passed {name}\b", t):
                chambers.setdefault(name, day)
                if _AMENDED.search(t):
                    amended.add(name)
        if _SETTLED.search(t):
            settled = True
    if "enacted" in found:
        return "enacted", found["enacted"]
    if "vetoed" in found:
        return "vetoed", found["vetoed"]
    if "presented" in found:
        day = found["presented"]
        return ("lapsed", today) if (today - day).days > PRESENTED_DAYS else ("presented", day)
    if not chambers:
        return None
    if today >= congress_end(congress):
        return "lapsed", congress_end(congress)
    # The second chamber's changes have to go back to the first.
    second = max(chambers, key=lambda c: chambers[c])
    if len(chambers) == 2 and (settled or second not in amended):
        return "passed_both", max(chambers.values())
    return "passed_one", min(chambers.values())


#: Best text first.
_VERSIONS = (
    "Public Law",
    "Enrolled Bill",
    "Engrossed Amendment House",
    "Engrossed Amendment Senate",
    "Engrossed in House",
    "Engrossed in Senate",
)
_KIND = {
    "hr": "house-bill",
    "s": "senate-bill",
    "hjres": "house-joint-resolution",
    "sjres": "senate-joint-resolution",
}


def parse_bill(xml: bytes, today: date) -> Doc | None:
    root = ET.fromstring(xml)
    b = root.find("bill")
    if b is None:
        return None
    kind, number = (b.findtext("type") or "").lower(), int(b.findtext("number") or 0)
    congress = int(b.findtext("congress") or 0)
    actions = [
        (date.fromisoformat(i.findtext("actionDate")), i.findtext("text") or "")
        for i in b.findall("actions/item")
        if i.findtext("actionDate")
    ]
    texts = {}
    for i in b.findall("textVersions/item"):
        for u in i.findall("formats/item/url"):
            # The plain bill XML; the USLM copy repeats it in another schema.
            if u.text and u.text.endswith(".xml") and "/uslm/" not in u.text:
                texts.setdefault(i.findtext("type") or "", u.text)
    # Only a text both chambers agreed on is enrolled.
    stage = bill_stage(actions, congress, today, "Enrolled Bill" in texts)
    if stage is None or kind not in _KIND:
        return None
    text_url = next((texts[v] for v in _VERSIONS if v in texts), "")
    if not text_url:
        return None
    ident = f"bill-{congress}-{kind}-{number}"
    suffix = (
        "th" if 10 <= congress % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(congress % 10, "th")
    )
    return Doc(
        ident,
        "congress",
        (b.findtext("title") or ident).strip(),
        f"https://www.congress.gov/bill/{congress}{suffix}-congress/{_KIND[kind]}/{number}",
        date.fromisoformat(b.findtext("introducedDate") or min(d for d, _ in actions).isoformat()),
        stage[0],
        stage[1],
        None,
        text_url.rsplit("/", 1)[-1],
        text_url,
    )


def bills(
    today: date, since: date, get: Callable[[str, str], bytes] = fetch, also: Iterable[str] = ()
) -> list[Doc]:
    """Bills passed by a chamber since, and those in `also` (stored ids still
    open), each with its stage today."""
    now = congress_of(today)
    urls = [
        f"{GOVINFO}/json/BILLS/{c}/{s}/{t}"
        for c in range(congress_of(since), now + 1)
        for s in (1, 2)
        for t in BILL_TYPES
    ]

    def listing(u: str) -> dict:
        try:
            return json.loads(get(u, "application/json"))
        except urllib.error.HTTPError as e:
            if e.code == 404:  # a session that has not started
                return {}
            raise

    with ThreadPoolExecutor(6) as pool:
        keys = passed_bills(pool.map(listing, urls), since)
        for i in also:
            _, c, t, n = i.split("-")
            keys.add((int(c), t, int(n)))
        status = [
            f"{GOVINFO}/BILLSTATUS/{c}/{t}/BILLSTATUS-{c}{t}{n}.xml" for c, t, n in sorted(keys)
        ]

        def one(u: str) -> Doc | None | Exception:
            try:
                return parse_bill(get(u, "application/xml"), today)
            except Exception as e:  # noqa: BLE001 - one bad record must not hold up the rest
                log.warning("policy: %s: %s: %s", u, type(e).__name__, e)
                return e

        docs = list(pool.map(one, status))
    failed = [d for d in docs if isinstance(d, Exception)]
    if len(failed) > max(3, len(docs) // 5):  # the source is down, not a record
        raise RuntimeError(f"policy: {len(failed)} of {len(docs)} bill records failed")
    return [d for d in docs if isinstance(d, Doc)]


# ── Federal Register ─────────────────────────────────────────────────────────

_FIELDS = (
    "title",
    "document_number",
    "publication_date",
    "type",
    "subtype",
    "abstract",
    "effective_on",
    "raw_text_url",
    "html_url",
)


_ASKS = re.compile(r"request for (public )?comment|proposed|public hearing|initiation of", re.I)


def parse_rule(r: dict) -> Doc | None:
    if not r.get("raw_text_url"):
        return None
    published = date.fromisoformat(r["publication_date"])
    effective = date.fromisoformat(r["effective_on"]) if r.get("effective_on") else None
    # An order or a tariff notice acts from publication unless it names a day;
    # a notice that asks for comments has decided nothing yet.
    asks = r["type"] == "Notice" and _ASKS.search(r["title"])
    stage = "proposed_rule" if r["type"] == "Proposed Rule" or asks else "final_rule"
    ident = f"fr-{r['document_number']}"
    return Doc(
        ident,
        "federal_register",
        r["title"].strip(),
        r["html_url"],
        published,
        stage,
        published,
        effective,
        r["document_number"],
        r["raw_text_url"],
        r.get("abstract") or "",
    )


def rules(since: date, get: Callable[[str, str], bytes] = fetch) -> list[Doc]:
    both = ("RULE", "PRORULE")
    wanted = [(None, ("PRESDOCU",), False), (None, both, True)]
    wanted += [(a, both, False) for a in AGENCIES] + [
        (a, ("NOTICE",), False) for a in NOTICE_AGENCIES
    ]
    out: dict[str, Doc] = {}
    for agency, types, significant in wanted:
        q = [("per_page", "1000"), ("conditions[publication_date][gte]", since.isoformat())]
        q += [("conditions[type][]", t) for t in types] + [("fields[]", f) for f in _FIELDS]
        q += [("conditions[agencies][]", agency)] if agency else []
        q += [("conditions[significant]", "1")] if significant else []
        page = json.loads(get(f"{FEDREG}?{urllib.parse.urlencode(q)}", "application/json"))
        for r in page.get("results", []):
            if d := parse_rule(r):
                out[d.id] = d
    return list(out.values())


# ── text ─────────────────────────────────────────────────────────────────────

MAX_TEXT = 120_000
_KEY = re.compile(
    r"tariff|duty|duties|export|import|licen[sc]e|sanction|prohibit|price|payment rate|"
    r"reimburse|tax|credit|capital requirement|subsid|entity list|embargo",
    re.I,
)


def plain(raw: str) -> str:
    raw = re.sub(r"<(script|style)\b.*?</\1>", " ", raw, flags=re.S | re.I)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", raw))).strip()


def fit(text: str, limit: int = MAX_TEXT) -> str:
    """The text, or for one too long its opening and the passages on money,
    trade and prices, in order."""
    if len(text) <= limit:
        return text
    size, head = 2000, limit // 5
    blocks = [text[i : i + size] for i in range(head, len(text), size)]
    ranked = sorted(range(len(blocks)), key=lambda i: -len(_KEY.findall(blocks[i])))
    keep = sorted(ranked[: (limit - head) // size])
    return text[:head] + "".join(f" [...] {blocks[i]}" for i in keep)


def text_of(doc: Doc, get: Callable[[str, str], bytes] = fetch) -> str:
    return plain(get(doc.text_url, "*/*").decode("utf-8", "replace"))


# ── country risk ─────────────────────────────────────────────────────────────

GPR = "https://www.matteoiacoviello.com/gpr_files/data_gpr_export.dta"
GPR_YEARS = 20


def country_risk(frame, names: dict[str, str]) -> list[tuple[str, date, float, float]]:
    """(country, month, index, percentile of its last twenty years) for the
    latest month of each country's series. `frame` is the published table,
    `names` maps its three-letter codes to our country names."""
    out = []
    frame = frame.sort_values("month")
    for col in frame.columns:
        if not col.upper().startswith("GPRC_"):
            continue
        name = names.get(col[5:].upper())
        series = frame[["month", col]].dropna().tail(GPR_YEARS * 12)
        if name is None or series.empty:
            continue
        last = float(series[col].iloc[-1])
        month = series["month"].iloc[-1]
        out.append(
            (name, date(month.year, month.month, 1), last, float((series[col] <= last).mean()))
        )
    return out


def window(today: date, last: date | None) -> date:
    """How far back a run looks: a year on the first, else three weeks before
    the last, since the record is filled in late."""
    return today - timedelta(days=365) if last is None else last - timedelta(days=21)
