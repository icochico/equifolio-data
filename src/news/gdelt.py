"""GDELT geopolitical events and company coverage for the news feed.

Every 15 minutes GDELT publishes an events export and a GKG (global knowledge graph)
file. We read the two for each new slot and keep only what we need:

* *geo*: clusters of root conflict events (CAMEO roots 16-20 or QuadClass 4) by
  (actor countries, root code, UTC day), plus GKG clusters by theme and day, each backed by
  at least three distinct publisher domains. The top three per day become items.
* *coverage*: a company named (exactly, by alias) in the GKG organizations of at least two
  domains on a UTC day becomes one item per (CIK, day).

An item's title is templated from our counts and GDELT codes only (`geo_title`, `coverage_title`);
no model is called and publisher titles (GKG `<PAGE_TITLE>`) are never read or stored. Links carry
a URL, its domain and the time GDELT saw it, and no title.

Clusters grow across runs. `run` keeps them in `state` (in memory) and seeds from the stored
item's meta when the process starts cold, so the same id is rewritten with bigger counts and a
title recomputed from them.

`fetch(url) -> bytes` is injectable and raises `NotFound` for a 404. The default is `httpx_get`.
"""
from __future__ import annotations

import io
import logging
import re
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlparse

from src.news import items as news_items
from src.news.items import Item, Link, item_id

_log = logging.getLogger(__name__)

LASTUPDATE = "http://data.gdeltproject.org/gdeltv2/lastupdate.txt"
BASE = "https://data.gdeltproject.org/gdeltv2/"

SLOT = timedelta(minutes=15)
MAX_BACK = timedelta(hours=8)
#: A file still missing after this long is not coming; a younger one may only be late.
FRESH = timedelta(hours=2)

CONFLICT_ROOTS = ("16", "17", "18", "19", "20")
#: CAMEO root codes (GDELT 2.0 event codebook) as plain words.
CAMEO_ROOTS = {
    "15": "exhibit military posture", "16": "reduce relations", "17": "coerce",
    "18": "assault", "19": "fight", "20": "use unconventional mass violence",
}

#: The same roots as nouns, for titles ("reporting on fighting"); CAMEO_ROOTS stays verb phrases.
CAMEO_NOUNS = {"16": "reduced relations", "17": "coercion", "18": "assaults", "19": "fighting",
               "20": "mass violence"}

#: GKG theme names, checked against GDELT's LOOKUP-GKGTHEMES.TXT (the armed conflict theme
#: is ARMEDCONFLICT, one word).
GEO_THEMES = ("SANCTIONS", "ECON_TRADE_DISPUTE", "BLOCKADE", "ARMEDCONFLICT")
THEME_WORDS = {"SANCTIONS": "sanctions", "ECON_TRADE_DISPUTE": "trade disputes",
               "BLOCKADE": "blockades", "ARMEDCONFLICT": "armed conflict"}

#: GDELT actor country codes (CAMEO, mostly ISO-3166 alpha-3) as English short names.
COUNTRY_NAMES = {
    "USA": "United States", "CHN": "China", "RUS": "Russia", "UKR": "Ukraine", "ISR": "Israel", "IRN": "Iran",
    "TWN": "Taiwan", "SAU": "Saudi Arabia", "GBR": "United Kingdom", "KOR": "South Korea",
    "PRK": "North Korea", "JPN": "Japan", "IND": "India", "PAK": "Pakistan", "DEU": "Germany",
    "FRA": "France", "ITA": "Italy", "CAN": "Canada", "AUS": "Australia", "BRA": "Brazil",
    "MEX": "Mexico", "ARG": "Argentina", "IDN": "Indonesia", "TUR": "Turkey", "ZAF": "South Africa",
    "EGY": "Egypt", "IRQ": "Iraq", "SYR": "Syria", "LBN": "Lebanon", "YEM": "Yemen", "JOR": "Jordan",
    "ARE": "United Arab Emirates", "QAT": "Qatar", "KWT": "Kuwait", "OMN": "Oman", "BHR": "Bahrain",
    "PSE": "Palestine", "AFG": "Afghanistan", "BLR": "Belarus", "POL": "Poland", "ESP": "Spain",
    "NLD": "Netherlands", "BEL": "Belgium", "SWE": "Sweden", "NOR": "Norway", "FIN": "Finland",
    "DNK": "Denmark", "CHE": "Switzerland", "AUT": "Austria", "GRC": "Greece", "ROU": "Romania",
    "HUN": "Hungary", "CZE": "Czechia", "SRB": "Serbia", "GEO": "Georgia", "ARM": "Armenia",
    "AZE": "Azerbaijan", "KAZ": "Kazakhstan", "UZB": "Uzbekistan", "VNM": "Vietnam", "THA": "Thailand",
    "PHL": "Philippines", "MYS": "Malaysia", "SGP": "Singapore", "MMR": "Myanmar", "BGD": "Bangladesh",
    "LKA": "Sri Lanka", "NPL": "Nepal", "NZL": "New Zealand", "VEN": "Venezuela", "COL": "Colombia",
    "CHL": "Chile", "PER": "Peru", "CUB": "Cuba", "NGA": "Nigeria", "ETH": "Ethiopia", "KEN": "Kenya",
    "SDN": "Sudan", "SSD": "South Sudan", "SOM": "Somalia", "LBY": "Libya", "DZA": "Algeria",
    "MAR": "Morocco", "TUN": "Tunisia", "COD": "Democratic Republic of the Congo", "AGO": "Angola",
    "MLI": "Mali", "NER": "Niger", "BFA": "Burkina Faso", "TCD": "Chad", "ERI": "Eritrea",
    "IRL": "Ireland", "PRT": "Portugal", "HKG": "Hong Kong", "MNG": "Mongolia",
}

MIN_GEO_DOMAINS = 3
MIN_COVERAGE_DOMAINS = 2
#: A one-word alias is likelier to be a common word, so it needs more independent domains.
MIN_SINGLE_TOKEN_DOMAINS = 3
TOP_GEO_PER_DAY = 3
MAX_LINKS = 3
MAX_CHARS = 140
META_URLS = 10
KEEP_DAYS = 3

SUFFIXES = {"inc", "corp", "corporation", "co", "ltd", "plc", "holdings", "group", "sa", "nv", "ag"}
#: Ordinary words and names that are also companies: an exact match proves nothing.
STOPLIST = {
    "target", "general", "american", "national", "capital", "financial", "international", "energy",
    "global", "united", "first", "western", "southern", "northern", "eastern", "pacific", "atlantic",
    "central", "universal", "republic", "enterprise", "interactive", "express", "entertainment",
    "industries", "partners", "insurance", "technologies", "systems", "resources", "services",
    "united states", "new york", "american national", "first national",
    # sources the feed's own articles cite: being named in a story says nothing about the company
    "nasdaq", "new york stock exchange", "nyse", "new york times", "thomson reuters", "reuters",
    "morningstar", "gartner", "s&p global", "moodys", "moody's", "factset", "msci", "bloomberg",
    "dow jones", "news corp",
}

_EVENT_COLS = {"SQLDATE": 1, "Actor1CountryCode": 7, "Actor2CountryCode": 17, "IsRootEvent": 25,
               "EventRootCode": 28, "QuadClass": 29, "NumArticles": 33, "DATEADDED": 59, "SOURCEURL": 60}
_GKG_COLS = {"DATE": 1, "SourceCommonName": 3, "DocumentIdentifier": 4, "Themes": 7,
             "V2Locations": 10, "V2Organizations": 14}


class NotFound(Exception):
    """The file is not on GDELT's server (HTTP 404)."""


# --- transport ----------------------------------------------------------------

def httpx_get(url: str) -> bytes:
    """Default `fetch`: GET following redirects (GDELT redirects http to https)."""
    import httpx

    from src.news import macro
    resp = httpx.get(url, headers={"User-Agent": macro._user_agent()}, timeout=120.0, follow_redirects=True)
    if resp.status_code == 404:
        raise NotFound(url)
    resp.raise_for_status()
    return resp.content


# --- slots -----------------------------------------------------------------------

def _naive(dt: datetime) -> datetime:
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt


def _floor(dt: datetime) -> datetime:
    return dt.replace(minute=dt.minute - dt.minute % 15, second=0, microsecond=0)


def _ceil(dt: datetime) -> datetime:
    f = _floor(dt)
    return f if f == dt else f + SLOT


def slots_due(last_done: datetime | None, now: datetime) -> list[datetime]:
    """The 15-minute slots after `last_done`, at most 8 hours back, none newer than now - 15 min."""
    now = _naive(now)
    newest, oldest = _floor(now - SLOT), _ceil(now - MAX_BACK)
    start = oldest if last_done is None else max(oldest, _naive(last_done) + SLOT)
    out, s = [], start
    while s <= newest:
        out.append(s)
        s += SLOT
    return out


def _file_url(slot: datetime, kind: str) -> str:
    return f"{BASE}{slot:%Y%m%d%H%M%S}." + ("export.CSV.zip" if kind == "export" else "gkg.csv.zip")


# --- parsing ---------------------------------------------------------------------

def _pick(cols: dict[str, int], parts: list[str]) -> dict[str, str]:
    return {name: parts[i] for name, i in cols.items()}


def parse_events(lines) -> list[dict]:
    """Root conflict events from export rows (tab separated, 61 columns, no header), only the
    columns we use."""
    out = []
    for line in lines:
        p = line.rstrip("\r\n").split("\t")
        if len(p) < 61 or p[25] != "1":
            continue
        if p[28] not in CONFLICT_ROOTS and p[29] != "4":
            continue
        out.append(_pick(_EVENT_COLS, p))
    return out


def parse_gkg(lines) -> list[dict]:
    """GKG rows (27 columns, no header) that name an organization or carry a geo theme."""
    out = []
    for line in lines:
        p = line.rstrip("\r\n").split("\t")
        if len(p) < 27:
            continue
        if not p[14] and not any(t in GEO_THEMES for t in p[7].split(";")):
            continue
        out.append(_pick(_GKG_COLS, p))
    return out


def _zip_lines(blob: bytes):
    z = zipfile.ZipFile(io.BytesIO(blob))
    with z.open(z.namelist()[0]) as f:
        yield from io.TextIOWrapper(f, encoding="utf-8", errors="replace", newline="\n")


def domain_of(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _stamp(s: str) -> datetime | None:
    try:
        return datetime.strptime(s[:14], "%Y%m%d%H%M%S")
    except ValueError:
        return None


def _url_ok(u: str) -> bool:
    return u.startswith(("http://", "https://")) and bool(domain_of(u))


# --- clusters --------------------------------------------------------------------

@dataclass
class GeoCluster:
    key: str
    day: date
    countries: tuple[str, str]
    root_code: str          # a CAMEO root code, or a GKG theme name
    articles: int
    urls: list[str]
    seen: dict[str, datetime] = field(default_factory=dict)   # url -> when GDELT first saw it
    places: tuple[str, ...] = ()                               # most-mentioned places (themes only)

    @property
    def domains(self) -> set[str]:
        return {domain_of(u) for u in self.urls}


@dataclass
class CoverageHit:
    cik: int
    symbols: list[str]
    day: date
    urls: list[str]
    seen: dict[str, datetime] = field(default_factory=dict)
    need: int = MIN_COVERAGE_DOMAINS      # distinct domains required (3 when only a one-word alias matched)

    @property
    def domains(self) -> set[str]:
        return {domain_of(u) for u in self.urls}


def _order(seen: dict[str, datetime]) -> list[str]:
    return sorted(seen, key=lambda u: (seen[u], u))


def _group_events(events: list[dict]) -> dict[str, GeoCluster]:
    out: dict[str, GeoCluster] = {}
    for e in events:
        root = e["EventRootCode"]
        if e["IsRootEvent"] != "1" or (root not in CONFLICT_ROOTS and e["QuadClass"] != "4"):
            continue
        a1, a2 = e["Actor1CountryCode"], e["Actor2CountryCode"]
        url = e["SOURCEURL"].strip()
        if not (a1 or a2) or not _url_ok(url):     # no country says nothing about where
            continue
        added = _stamp(e["DATEADDED"]) or datetime.strptime(e["SQLDATE"], "%Y%m%d")
        day = added.date()
        key = f"{a1}|{a2}|{root}|{day.isoformat()}"
        c = out.setdefault(key, GeoCluster(key, day, (a1, a2), root, 0, [], {}))
        c.articles += max(int(e["NumArticles"] or 0), 0)
        if url not in c.seen or added < c.seen[url]:
            c.seen[url] = added
    for c in out.values():
        c.urls = _order(c.seen)
    return out


def geo_clusters(events: list[dict]) -> list[GeoCluster]:
    """Root conflict events clustered by (countries, root code, day), kept with 3+ domains."""
    return [c for c in _group_events(events).values() if len(c.domains) >= MIN_GEO_DOMAINS]


def _places(v2locations: str) -> list[str]:
    out = []
    for block in v2locations.split(";"):
        f = block.split("#")
        if len(f) > 1 and f[1]:
            out.append(f[1].split(",")[-1].strip())
    return out


def _group_themes(rows: list[dict]) -> dict[str, GeoCluster]:
    out: dict[str, GeoCluster] = {}
    places: dict[str, Counter] = {}
    for r in rows:
        stamp, url = _stamp(r["DATE"]), r["DocumentIdentifier"].strip()
        if stamp is None or not _url_ok(url):
            continue
        for theme in set(r["Themes"].split(";")) & set(GEO_THEMES):
            key = f"theme|{theme}|{stamp.date().isoformat()}"
            c = out.setdefault(key, GeoCluster(key, stamp.date(), ("", ""), theme, 0, [], {}))
            c.articles += 1
            if url not in c.seen or stamp < c.seen[url]:
                c.seen[url] = stamp
            places.setdefault(key, Counter()).update(set(_places(r["V2Locations"])))
    for key, c in out.items():
        c.urls = _order(c.seen)
        c.places = tuple(p for p, _ in sorted(places[key].items(), key=lambda kv: (-kv[1], kv[0]))[:3])
    return out


def theme_clusters(rows: list[dict]) -> list[GeoCluster]:
    """GKG articles clustered by geo theme and day, kept with 3+ domains."""
    return [c for c in _group_themes(rows).values() if len(c.domains) >= MIN_GEO_DOMAINS]


def _merge_geo(a: GeoCluster | None, b: GeoCluster) -> GeoCluster:
    if a is None:
        return b
    seen = dict(a.seen)
    for u, t in b.seen.items():
        seen[u] = min(t, seen[u]) if u in seen else t
    places = tuple(dict.fromkeys(a.places + b.places))[:3]
    return GeoCluster(a.key, a.day, a.countries, a.root_code, a.articles + b.articles, _order(seen), seen, places)


def score(c: GeoCluster) -> int:
    """How widely a cluster is reported: its count of distinct source domains."""
    return len(c.domains)


def top_per_day(clusters: list[GeoCluster]) -> list[GeoCluster]:
    """The clusters with 3+ domains that rank in the top three of their day by `score`."""
    by_day: dict[date, list[GeoCluster]] = {}
    for c in clusters:
        if score(c) >= MIN_GEO_DOMAINS:
            by_day.setdefault(c.day, []).append(c)
    out = []
    for day in sorted(by_day):
        out += sorted(by_day[day], key=lambda c: (-score(c), -c.articles, c.key))[:TOP_GEO_PER_DAY]
    return out


# --- aliases and coverage ----------------------------------------------------------

def _alias(name: str) -> str:
    toks = re.sub(r"[.,]", " ", name.lower()).split()
    while toks:
        if len(toks) >= 2 and toks[-2] == "class" and toks[-1] in ("a", "b", "c"):
            del toks[-2:]
        elif toks[-1] in SUFFIXES:
            toks.pop()
        else:
            break
    return " ".join(toks)


def aliases(profiles: list[tuple[str, int, str]]) -> dict[str, int]:
    """alias -> CIK from (symbol, cik, name): lowercase, suffixes and share classes stripped;
    kept only when it has 2+ tokens or 6+ characters, is not stoplisted and names one CIK."""
    by_alias: dict[str, set[int]] = {}
    for _sym, cik, name in profiles:
        a = _alias(name or "")
        if not a or a in STOPLIST or not (len(a.split()) >= 2 or len(a) >= 6):
            continue
        by_alias.setdefault(a, set()).add(int(cik))
    return {a: next(iter(c)) for a, c in by_alias.items() if len(c) == 1}


def _group_coverage(rows: list[dict], alias_map: dict[str, int],
                    symbols_by_cik: dict[int, list[str]]) -> dict[tuple[int, date], CoverageHit]:
    out: dict[tuple[int, date], CoverageHit] = {}
    for r in rows:
        stamp, url = _stamp(r["DATE"]), r["DocumentIdentifier"].strip()
        if stamp is None or not _url_ok(url) or not r["V2Organizations"]:
            continue
        names = {o.rsplit(",", 1)[0].strip().lower() for o in r["V2Organizations"].split(";") if o}
        for name in names:
            cik = alias_map.get(name)
            syms = symbols_by_cik.get(cik) if cik is not None else None
            if not syms:
                continue
            need = MIN_COVERAGE_DOMAINS if len(name.split()) >= 2 else MIN_SINGLE_TOKEN_DOMAINS
            h = out.setdefault((cik, stamp.date()), CoverageHit(cik, sorted(syms), stamp.date(), [], {}, need))
            h.need = min(h.need, need)
            if url not in h.seen or stamp < h.seen[url]:
                h.seen[url] = stamp
    for h in out.values():
        h.urls = _order(h.seen)
    return out


def coverage(gkg_rows: list[dict], alias_map: dict[str, int],
             symbols_by_cik: dict[int, list[str]]) -> list[CoverageHit]:
    """One hit per (CIK, UTC day) whose articles come from 2+ distinct domains."""
    return [h for h in _group_coverage(gkg_rows, alias_map, symbols_by_cik).values()
            if len(h.domains) >= h.need]


def _merge_cov(a: CoverageHit | None, b: CoverageHit) -> CoverageHit:
    if a is None:
        return b
    seen = dict(a.seen)
    for u, t in b.seen.items():
        seen[u] = min(t, seen[u]) if u in seen else t
    return CoverageHit(a.cik, b.symbols or a.symbols, a.day, _order(seen), seen,
                       min(a.need, b.need))


# --- items -----------------------------------------------------------------------

def _links(seen: dict[str, datetime]) -> list[Link]:
    """Up to three links, distinct domains first, earliest seen first."""
    chosen, domains = [], set()
    for u in _order(seen):
        if domain_of(u) not in domains:
            chosen.append(u)
            domains.add(domain_of(u))
    chosen += [u for u in _order(seen) if u not in chosen]
    return [Link(u, domain_of(u), seen[u]) for u in chosen[:MAX_LINKS]]


def _meta_urls(seen: dict[str, datetime]) -> dict[str, str]:
    """At most META_URLS urls, one per domain first so the domain count survives a restart."""
    first, domains = [], set()
    for u in _order(seen):
        if domain_of(u) not in domains:
            first.append(u)
            domains.add(domain_of(u))
    rest = [u for u in _order(seen) if u not in first]
    return {u: seen[u].isoformat() for u in (first + rest)[:META_URLS]}


def _countries_text(c: GeoCluster) -> str:
    a, b = c.countries
    return " and ".join(dict.fromkeys(x for x in (a, b) if x))


def geo_title(c: GeoCluster) -> str:
    """A one-line title from our counts and GDELT codes only, at most MAX_CHARS (places dropped first)."""
    tail = f": {c.articles} articles from {len(c.domains)} news sites"
    if c.root_code in THEME_WORDS:
        word = THEME_WORDS[c.root_code]
        for places in (c.places, ()):
            title = f"Elevated reporting on {word}{' in ' + ', '.join(places) if places else ''}{tail}"
            if len(title) <= MAX_CHARS:
                return title
        return title[:MAX_CHARS]
    word = CAMEO_NOUNS.get(c.root_code, "conflict")
    names = " and ".join(dict.fromkeys(COUNTRY_NAMES.get(x, x) for x in c.countries if x))
    for title in (f"Elevated reporting on {word} involving {names}{tail}", f"Elevated reporting on {word}{tail}"):
        if len(title) <= MAX_CHARS:
            return title
    return title[:MAX_CHARS].rsplit(" ", 1)[0]


def coverage_title(h: CoverageHit) -> str:
    return f"{' / '.join(h.symbols)} was named in reports on {len(h.domains)} news sites"


def geo_item(c: GeoCluster) -> Item:
    meta = {"key": c.key, "day": c.day.isoformat(), "countries": list(c.countries), "root_code": c.root_code,
            "articles": c.articles, "domains": len(c.domains), "score": score(c), "places": list(c.places),
            "urls": _meta_urls(c.seen)}
    return Item(id=item_id("gdelt", c.key), kind="geo", symbols=[], occurred_at=min(c.seen.values()),
                title=geo_title(c), summary="", source="gdelt", links=_links(c.seen), importance=2,
                author="equifolio", meta=meta)


def coverage_item(h: CoverageHit) -> Item:
    meta = {"cik": h.cik, "day": h.day.isoformat(), "domains": len(h.domains), "need": h.need,
            "urls": _meta_urls(h.seen)}
    return Item(id=item_id("gdelt", f"cov:{h.cik}:{h.day.isoformat()}"), kind="coverage",
                symbols=list(h.symbols), occurred_at=min(h.seen.values()), title=coverage_title(h), summary="",
                source="gdelt", links=_links(h.seen), importance=1, author="equifolio", meta=meta)


# --- run ---------------------------------------------------------------------------

_STATE: dict = {}


def _profiles(ch) -> list[tuple[str, int, str]]:
    rows = ch.query("SELECT symbol, any(cik), any(name) FROM company_profiles FINAL "
                    "WHERE cik > 0 GROUP BY symbol").result_rows
    return [(r[0], int(r[1]), r[2] or "") for r in rows]


def _last_done(ch) -> datetime | None:
    rows = ch.query("SELECT max(slot), count() FROM news_gdelt_progress FINAL").result_rows
    return rows[0][0] if rows and rows[0][1] else None


def _stored(ch, since: datetime) -> dict[str, Item]:
    got = news_items.read_items(ch, kinds=("geo", "coverage"), since=since, limit=100000)
    return {i.id: i for i in got if i.source == "gdelt"}


def _published(fetch) -> datetime | None:
    """Newest slot GDELT lists as published, or None when lastupdate.txt is unreadable."""
    try:
        text = fetch(LASTUPDATE).decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001 - fall back to the clock
        _log.warning("gdelt: lastupdate.txt unreadable: %s", type(exc).__name__)
        return None
    slots = [_stamp(m) for m in re.findall(r"/(\d{14})\.(?:export|gkg)", text)]
    return max((s for s in slots if s), default=None)


def _seed_geo(it: Item) -> GeoCluster | None:
    m = it.meta
    try:
        seen = {u: datetime.fromisoformat(t) for u, t in m["urls"].items()}
        return GeoCluster(m["key"], date.fromisoformat(m["day"]), tuple(m["countries"]), m["root_code"],
                          int(m["articles"]), _order(seen), seen, tuple(m.get("places", ())))
    except (KeyError, ValueError, TypeError):
        return None


def _seed_cov(it: Item) -> CoverageHit | None:
    m = it.meta
    try:
        seen = {u: datetime.fromisoformat(t) for u, t in m["urls"].items()}
        return CoverageHit(int(m["cik"]), list(it.symbols), date.fromisoformat(m["day"]), _order(seen), seen,
                           int(m.get("need", MIN_COVERAGE_DOMAINS)))
    except (KeyError, ValueError, TypeError):
        return None


def run(ch, now: datetime, fetch=httpx_get, state: dict | None = None) -> int:
    """Ingest the due slots and write the geo and coverage items. Returns the items written. Titles are
    templated, so no model is involved and a cluster whose counts changed is simply rewritten."""
    st = _STATE if state is None else state
    now = _naive(now)

    cap = _published(fetch)
    slots = [s for s in slots_due(_last_done(ch), now) if cap is None or s <= cap]
    events: list[dict] = []
    gkg: list[dict] = []
    done: list[tuple[datetime, int]] = []
    for slot in slots:
        found, missing = 0, 0
        got: dict[str, list[dict]] = {"export": [], "gkg": []}
        for kind, parse in (("export", parse_events), ("gkg", parse_gkg)):
            url = _file_url(slot, kind)
            try:
                blob = fetch(url)
            except NotFound:
                _log.warning("gdelt: %s is missing", url)
                missing += 1
                continue
            except Exception as exc:  # noqa: BLE001 - leave this slot and the rest for the next run
                _log.warning("gdelt: %s failed: %s", url, type(exc).__name__)
                missing = -1
                break
            got[kind] = parse(_zip_lines(blob))
            found += 1
        if missing < 0 or (missing and now - slot < FRESH):
            break      # transient or late file: retry from this slot next run, counting none of it now
        events += got["export"]
        gkg += got["gkg"]
        done.append((slot, found))

    written = 0
    if done:
        written = _process(ch, now, events, gkg, st, done)
    return written


def _process(ch, now: datetime, events: list[dict], gkg: list[dict], st: dict,
             done: list[tuple[datetime, int]]) -> int:
    geo_state: dict[str, GeoCluster] = st.setdefault("geo", {})
    cov_state: dict[tuple[int, date], CoverageHit] = st.setdefault("cov", {})
    new_geo = {**_group_events(events), **_group_themes(gkg)}
    profiles = _profiles(ch)
    by_cik: dict[int, list[str]] = {}
    for sym, cik, _name in profiles:
        by_cik.setdefault(cik, []).append(sym)
    new_cov = _group_coverage(gkg, aliases(profiles), by_cik)

    days = [c.day for c in new_geo.values()] + [k[1] for k in new_cov]
    stored = _stored(ch, datetime.combine(min(days), datetime.min.time())) if days else {}

    geo = dict(geo_state)
    touched_geo = set()
    for key, c in new_geo.items():
        if key not in geo:
            old = stored.get(item_id("gdelt", key))
            geo_seed = _seed_geo(old) if old else None
            if geo_seed:
                geo[key] = geo_seed
        geo[key] = _merge_geo(geo.get(key), c)
        touched_geo.add(key)
    cov = dict(cov_state)
    touched_cov = set()
    for key, h in new_cov.items():
        if key not in cov:
            old = stored.get(item_id("gdelt", f"cov:{key[0]}:{key[1].isoformat()}"))
            cov_seed = _seed_cov(old) if old else None
            if cov_seed:
                cov[key] = cov_seed
        cov[key] = _merge_cov(cov.get(key), h)
        touched_cov.add(key)

    out: list[Item] = [geo_item(c) for c in top_per_day(list(geo.values())) if c.key in touched_geo]
    out += [coverage_item(cov[k]) for k in sorted(touched_cov) if len(cov[k].domains) >= cov[k].need]

    written = news_items.write_items(ch, out)
    # Progress before state: if it cannot be recorded the slots are redone and state must not already hold them.
    ch.insert("news_gdelt_progress", [[s, n] for s, n in done], column_names=["slot", "files"])
    cutoff = now.date() - timedelta(days=KEEP_DAYS)
    geo_state.clear()
    geo_state.update({k: c for k, c in geo.items() if c.day >= cutoff})
    cov_state.clear()
    cov_state.update({k: h for k, h in cov.items() if k[1] >= cutoff})
    return written
