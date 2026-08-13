"""Analyst placements — Phase 2: extract structured rows from bronze documents.

Vendors describe their own placements in highly regular language:

    "CrowdStrike Named a Leader in the IDC MarketScape: Worldwide SIEM 2026 …"
    "CrowdStrike Named a Leader in The Forrester Wave™: Extended Detection …, Q2 2026"
    "… a Leader in the 2025 Gartner® Magic Quadrant™ for Endpoint Protection …"

so extraction is deterministic pattern-matching, not model inference. That is
deliberate: this feeds a *counting* dataset, and a regex is reproducible, free
to run, and cannot invent a placement that isn't on the page. An LLM pass is
reserved for pages this doesn't cover (see `unmatched_segments`).

Everything here is pure so it can be tested against real bronze without network.
"""
from __future__ import annotations

import html as _html
import functools
import re
from dataclasses import asdict, dataclass
from pathlib import Path

import yaml

#: Firms whose placements count toward the dataset.
IN_SCOPE_FIRMS = ("Gartner", "Forrester", "IDC", "Omdia", "ISG", "KuppingerCole")

#: canonical firm -> pattern matching how the firm is written on vendor pages.
_FIRM_PATTERNS: dict[str, str] = {
    "Gartner": r"gartner",
    "Forrester": r"forrester",
    "IDC": r"\bidc\b",
    "Omdia": r"omdia",
    "ISG": r"\bisg\b",
    "KuppingerCole": r"kuppinger\s*cole",
    # Recognised but out of scope — captured so counts can be audited rather
    # than silently dropping evaluations the page mixes in.
    "Frost & Sullivan": r"frost\s*&?\s*sullivan|frost\s+radar",
    "GigaOm": r"gigaom",
    "AV-TEST": r"av-?test",
    "AV-Comparatives": r"av-?comparatives",
    "SE Labs": r"se\s+labs",
    "MITRE": r"mitre",
}

#: canonical report type -> pattern. Order matters: Peer Insights before Gartner's
#: Magic Quadrant so a "Peer Insights" line is never read as a quadrant.
_REPORT_PATTERNS: list[tuple[str, str]] = [
    ("Peer Insights", r"peer\s+insights"),
    ("Magic Quadrant", r"magic\s+quadrant"),
    ("Wave", r"\bwave\b"),
    ("MarketScape", r"marketscape"),
    ("Leadership Compass", r"leadership\s+compass"),
    ("Provider Lens", r"provider\s+lens"),
    ("Radar", r"\bradar\b"),
]

#: Placement tiers, longest-first so "Overall Leader" wins over "Leader".
_TIER_PATTERNS: list[tuple[str, str]] = [
    ("Customers' Choice", r"customers[’']?\s*choice"),
    ("Overall Leader", r"overall\s+leader"),
    ("Strong Performer", r"strong\s+performer"),
    ("Major Player", r"major\s+player"),
    ("Company of the Year", r"company\s+of\s+the\s+year"),
    ("Visionary", r"visionary"),
    ("Challenger", r"challenger"),
    ("Contender", r"contender"),
    ("Niche Player", r"niche\s+player"),
    ("Leader", r"leader"),
]

#: Tiers that mean "top of the market" for counting purposes.
_LEADER_TIERS = frozenset({"Leader", "Overall Leader"})

#: Report types that rank vendors. Peer Insights is a review-based award, not a
#: ranked evaluation — counting it would badly inflate a company's leader count.
_RANKED_REPORTS = frozenset(
    {"Magic Quadrant", "Wave", "MarketScape", "Leadership Compass", "Provider Lens", "Radar"}
)

#: Scope words stripped out of a category and recorded as `region` instead.
_REGION_PATTERNS: list[tuple[str, str]] = [
    ("europe", r"\b(?:in\s+)?europe\b"),
    ("north-america", r"\bnorth\s+america\b"),
    ("asia-pacific", r"\basia[- ]pacific\b|\bapac\b"),
    ("global", r"\bworldwide\b|\bglobal\b"),
]

#: Acronyms expanded so "EPP" and "Endpoint Protection Platforms" collapse to one
#: category (the count is of DISTINCT categories, so this directly moves numbers).
_ACRONYMS: dict[str, str] = {
    "EPP": "Endpoint Protection Platforms",
    "EDR": "Endpoint Detection and Response",
    "XDR": "Extended Detection and Response",
    "MDR": "Managed Detection and Response",
    "SIEM": "Security Information and Event Management",
    "CNAPP": "Cloud-Native Application Protection Platforms",
    "CWPP": "Cloud Workload Protection Platforms",
    "SSPM": "SaaS Security Posture Management",
    "ITDR": "Identity Threat Detection and Response",
    "ITSM": "IT Service Management",
    "SSE": "Security Service Edge",
    "SASE": "Secure Access Service Edge",
    "CARS": "Cloud and Application Runtime Security",
    "AIOPS": "AIOps",
}

_ALIAS_PATH = Path(__file__).with_name("analyst_categories.yaml")


@functools.lru_cache(maxsize=1)
def category_aliases() -> dict[str, str]:
    """alias (lowercased) -> canonical category, from the checked-in table."""
    raw = yaml.safe_load(_ALIAS_PATH.read_text()) or {}
    return {str(k).strip().lower(): str(v).strip() for k, v in (raw.get("aliases") or {}).items()}


_YEAR_RE = re.compile(r"\b(20[0-4]\d)\b")
_QUARTER_RE = re.compile(r"\bQ([1-4])\b", re.I)

#: Trailing boilerplate that is not part of a category name.
_CATEGORY_NOISE = re.compile(
    r"\b(vendor\s+assessment|assessment|report|solutions?\s+report|download\s+report"
    r"|evaluation|study|for\s+the\s+\w+\s+(?:consecutive\s+)?(?:time|year)"
    r"|\d+(?:st|nd|rd|th)\s+consecutive)\b.*$",
    re.I,
)

#: End of the hub-page card a claim belongs to. Cards are separated by
#: call-to-action and metadata text, not by punctuation, so without this a claim
#: reads into the NEXT card's report title: Fortinet's "a Leader in SOAR again
#: in 2024. Published: … Download Report Gartner Magic Quadrant for CPS
#: Protection Platforms" yielded a Leader row in the CPS category — a market
#: Fortinet was named a Challenger in. Bounding the segment is what keeps a
#: claim's category its own.
_SEGMENT_END = re.compile(
    r"\s(?:published\s*:|download\s+(?:the\s+)?report|get\s+the\s+report"
    r"|read\s+the\s+report|view\s+the\s+report|watch\s+the"
    # Bare "Read More" / "Learn more" are the most common card separators of
    # all. Palo Alto's "…Leader … in Frost & Sullivan's evaluation for CSPM.
    # Read More Prisma Cloud The Forrester Wave : Cloud Workload Security…"
    # otherwise reports a Frost & Sullivan claim as a Forrester CWPP row.
    r"|read\s+more|learn\s+more|see\s+how|explore\s+"
    r"|position\s*:)\b",
    re.I,
)

#: Leading debris left when a segment starts mid-phrase or after a bullet:
#: "* reports for Robotic Process Automation", "s for Primary Storage Platforms".
_LEADING_JUNK = re.compile(r"^\s*(?:[*•·]+\s*|s\s+for\s+|TM\s*:\s*|reports?\s+for\s+)+", re.I)

#: A press-release dateline follows the market name with no punctuation:
#: "Content Services Platforms Waterloo, ON, November", "… Monitoring NEW YORK".
#: Two or more capitalised words at the end, or a city/state/month run.
#: CASE-SENSITIVE on purpose: the signal is that the words are shouted, and
#: re.I would make "[A-Z][A-Z]{2,}" match any ordinary word — which silently
#: deleted "Endpoint Protection Platforms" down to nothing.
#: Two or more shouted words, never one: a lone all-caps token at the end is an
#: acronym, and eating it deleted "EPP" and the "SSE" half of "SASE and SSE".
_DATELINE = re.compile(
    r"\s+(?:[A-Z]{3,}(?:\s+[A-Z]{2,})+"                           # NEW YORK, SAN JOSE
    r"|[A-Z][a-z]+,\s*[A-Z]{2},\s*[A-Z][a-z]+)\s*$"               # Waterloo, ON, November
)

#: Trailing prose after the market name, in any case.
_TRAILING_CLAUSE = re.compile(
    r",?\s+(?:marking|while|dated|multiregional|announced)\b.*?\s*$", re.I
)

#: Footnote markers glued to the market name: "DevOps platforms2",
#: "IT Service Management Platforms³", "Digital Commerce 1".
_FOOTNOTE = re.compile(r"(?<=[a-z])[¹²³⁰-₟\d]{1,2}\s*$|\s+\d\s*$")

#: Stripped HTML runs headings into body copy with no sentence break, so a
#: category would otherwise swallow the start of the next claim. Cut there.
_CATEGORY_STOP = re.compile(
    r"(?:[“”\"]"                       # a pull-quote starts the next block
    r"|\s(?:named|names|recognized|positioned|placed|download|learn\s+more|read\s+the"
    r"|see\s+why|discover|explore|get\s+the|has\s+been|is\s+the|earns|wins"
    r"|according\s+to|which\s+|where\s+|this\s+recognition|read\s+more|click|\d+%)\b"
    # Filing prose continues past the market name far more often than a hub
    # headline does: "… for Observability Platforms and the Gartner Magic
    # Quadrant for Digital Experience Monitoring", "… for Hybrid Mesh Firewall,
    # ranking highest in ability to execute", "Managed Network Services • Wipro
    # was". Each of these becomes its own bogus category without a cut.
    r"|\s*[•·|]"
    r"|,\s*(?:ranking|ranked|positioned|placed|scoring|with|for\s+the\s+\d)"
    r"|\s+and\s+the\s+(?:gartner|forrester|idc|omdia|isg|kuppingercole)"
    r"|,\s*\d+\s+and\s+the"
    r").*$",
    re.I,
)


@dataclass(frozen=True)
class Placement:
    firm: str
    report_type: str
    category: str
    category_raw: str
    year: int
    tier: str
    region: str
    is_leader: bool
    in_scope: bool
    confidence: float
    evidence: str

    def to_dict(self) -> dict:
        return asdict(self)


def html_to_text(raw: str) -> str:
    """Visible text from an HTML document: scripts/styles dropped, tags removed."""
    t = re.sub(r"<(script|style|noscript)[^>]*>.*?</\1>", " ", raw, flags=re.S | re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    t = _html.unescape(t)
    t = t.replace(" ", " ").replace("™", " ").replace("®", " ").replace("©", " ")
    return re.sub(r"\s+", " ", t).strip()


def is_leader_placement(tier: str, report_type: str) -> bool:
    """Whether a placement counts as leading its category.

    Requires BOTH a leader-equivalent tier and a ranked evaluation, so Gartner
    Peer Insights "Customers' Choice" never counts as a Magic Quadrant Leader.
    """
    return tier in _LEADER_TIERS and report_type in _RANKED_REPORTS


def _first(patterns, text: str):
    for name, pat in patterns:
        if re.search(pat, text, re.I):
            return name
    return None


def normalize_category(raw: str, company_aliases: tuple[str, ...] = ()) -> tuple[str, str]:
    """Canonical category + region from a raw category string.

    Returns ("", "global") when nothing survives normalisation, which the caller
    treats as an unparseable segment rather than inventing a category.
    """
    s = " " + (raw or "").strip() + " "
    # The next claim usually starts by naming the company again — cut there.
    for alias in company_aliases:
        if alias:
            s = re.split(rf"\s{re.escape(alias)}\b", s, maxsplit=1, flags=re.I)[0] + " "
    s = re.split(r"[.!?]", s, maxsplit=1)[0] + " "  # a category never spans a sentence
    s = _CATEGORY_STOP.sub(" ", s)
    # Press-release furniture, which filings carry far more of than hub pages.
    # These produced 50 near-duplicate "markets" in the first market-wide run —
    # "DevOps platforms2", "IT Service Management Platforms³", "Content Services
    # Platforms Waterloo, ON, November", "s for Primary Storage Platforms,
    # marking its". Aliasing those one by one would enshrine the noise as
    # markets; cutting it here fixes every future run too.
    s = _LEADING_JUNK.sub(" ", s)
    s = _DATELINE.sub(" ", s)
    s = _TRAILING_CLAUSE.sub(" ", s)
    s = _FOOTNOTE.sub(" ", s)
    s = re.sub(
        r"^\s*(?:customers[’']?\s*choice|overall\s+leader|strong\s+performer|major\s+player"
        r"|leader|visionary|challenger|contender|niche\s+player)\b",
        " ", s, flags=re.I,
    )
    s = re.sub(r"^\s*(?:for|in|the)\s+", " ", s, flags=re.I)
    region = "global"
    for name, pat in _REGION_PATTERNS:
        if re.search(pat, s, re.I):
            # "worldwide"/"global" are scope words but still mean global
            if name != "global":
                region = name
            s = re.sub(pat, " ", s, flags=re.I)
    s = _CATEGORY_NOISE.sub(" ", s)
    s = _YEAR_RE.sub(" ", s)
    s = _QUARTER_RE.sub(" ", s)
    s = re.sub(r"\b(?:the|for|in|a|an|and|vendor|platforms?\s+report)\b\s*$", " ", s, flags=re.I)
    s = re.sub(r"[\s,:;–—-]+$", " ", s)
    s = re.sub(r"^[\s,:;–—-]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" .,:;-–—")

    # A segment cut short by the next claim can end mid-word ("Unified Vu");
    # that is a truncated read, not a category, so drop the fragment.
    parts = s.split()
    if len(parts) > 1 and len(parts[-1]) <= 2 and parts[-1].lower() not in ("ai", "it"):
        parts = parts[:-1]
        s = " ".join(parts)

    # Collapse known synonyms onto one canonical market name.
    canon = category_aliases().get(s.lower())
    if canon:
        return canon, region

    # Expand a bare acronym so it collapses with its spelled-out form.
    if s.upper() in _ACRONYMS:
        s = _ACRONYMS[s.upper()]
    else:
        # "… for EPP" style trailing acronym
        m = re.search(r"\(([A-Z]{2,6})\)\s*$", s)
        if m and m.group(1) in _ACRONYMS:
            s = s[: m.start()].strip()
    return s, region


def _category_from_segment(seg: str, report_type: str) -> str:
    """Slice the category out of a segment using the report's own phrasing."""
    if report_type == "Magic Quadrant":
        # "Magic Quadrant Reports for X" when a vendor was placed in several at
        # once; without "reports?" the category reads as "Reports for X".
        m = re.search(r"magic\s+quadrant\s*(?:reports?)?\s*(?:for|:)?\s*(.+)$", seg, re.I)
    elif report_type == "Wave":
        m = re.search(r"wave\s*:?\s*(.+)$", seg, re.I)
    elif report_type == "MarketScape":
        m = re.search(r"marketscape\s*:?\s*(.+)$", seg, re.I)
    elif report_type == "Leadership Compass":
        m = re.search(r"leadership\s+compass\s*:?\s*(.+)$", seg, re.I)
    elif report_type == "Provider Lens":
        m = re.search(r"provider\s+lens\s*:?\s*(.+)$", seg, re.I)
    elif report_type == "Radar":
        m = re.search(r"radar\s*:?\s*(?:for\s+)?(.+)$", seg, re.I)
    elif report_type == "Peer Insights":
        m = re.search(r"peer\s+insights\s*[:\-–—]?\s*(?:voice\s+of\s+the\s+customer\s*:?)?\s*(.+)$", seg, re.I)
    else:
        m = None
    if m:
        return m.group(1)
    # Fall back to whatever follows "for", e.g. "… Leader for Observability".
    m = re.search(r"\bfor\s+(.+)$", seg, re.I)
    return m.group(1) if m else ""


def _is_known_market(name: str) -> bool:
    """Whether a name is one this project already recognises as a market."""
    aliases = category_aliases()
    n = name.strip().lower()
    return (n in aliases or n in {v.lower() for v in aliases.values()}
            or name.strip().upper() in _ACRONYMS)


def _split_joint_categories(category: str) -> list[str]:
    """Split "SASE and SSE" into two categories — but only when both halves are
    markets we already know.

    A vendor placed in several quadrants at once states them in one sentence,
    and the dataset counts distinct categories, so leaving them joined
    undercounts. The both-halves-known rule is what keeps this from butchering a
    single market whose real name contains "and" ("Cloud and Application Runtime
    Security", "Security Information and Event Management") — those never split
    because their halves are not themselves markets.
    """
    parts = [p.strip() for p in re.split(r"\s+and\s+", category, flags=re.I)]
    if len(parts) < 2 or not all(_is_known_market(p) for p in parts):
        return [category]
    return [_ACRONYMS.get(p.upper(), p) for p in parts]


#: Marks the start of a placement claim: "<company> named a …".
#: Deliberately matches ONLY the marker and consumes no body text — a pattern
#: that swallowed the following 200 characters would make `finditer` skip every
#: claim inside that window, since matches cannot overlap.
_CLAIM_RE = re.compile(
    r"\b(?:named|recognized|positioned|placed)\s+(?:as\s+)?(?:a|an|the)\s+"
    # Hubs also state placements with no verb at all, as a headline:
    # "Zscaler: A Leader in the 2026 Gartner Magic Quadrant Reports for SASE".
    # Safe to admit because a row still needs a firm, a ranked report type, a
    # year and a category — marketing prose ("the leader in zero trust") has
    # none of those and is dropped downstream.
    r"|:\s*(?:a|an|the)\s+(?=leader\b)",
    re.I,
)


def extract_placements(text: str, company_aliases: tuple[str, ...] = (),
                       min_confidence: float = 0.0) -> list[Placement]:
    """All placements stated in a document's visible text.

    Deduplicates on (firm, category, year, region): a hub page repeats the same
    placement in a heading and again in body copy.
    """
    out: dict[tuple, Placement] = {}
    matches = list(_CLAIM_RE.finditer(text))
    for i, m in enumerate(matches):
        # A claim ends where the next one begins. Without this the window runs
        # into the following claim and picks up ITS firm — a Frost Radar entry
        # reads as Gartner because the next block mentions Gartner.
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        seg = text[start:min(end, start + 200)].strip()
        # A claim also ends at its own card's boundary, not just at the next
        # claim — hub pages put several reports between two "named a …" markers.
        cut = _SEGMENT_END.search(seg)
        if cut:
            seg = seg[:cut.start()].strip()
        # A claim whose own sentence names no report ("… named a Leader.") has
        # not stated which market it leads. Reading on would take the category
        # from whatever headline follows, which is how Pega's bare "Leader."
        # picked up the next card's "Gartner Magic Quadrant for BOAT Platforms".
        # Dropping it loses a real placement, but an invented category inflates
        # the count — and the count is the number this dataset exists to report.
        first_sentence, sep, _ = seg.partition(". ")
        if sep and not _first(_REPORT_PATTERNS, first_sentence):
            seg = first_sentence
        if not seg:
            continue
        tier = _first(_TIER_PATTERNS, seg[:60])  # the tier sits right after "named a"
        if not tier:
            continue
        firm = _first(list(_FIRM_PATTERNS.items()), seg)
        report_type = _first(_REPORT_PATTERNS, seg)
        if not firm or not report_type:
            continue
        ym = _YEAR_RE.search(seg)
        if not ym:
            continue
        year = int(ym.group(1))

        raw_cat = _category_from_segment(seg, report_type)
        category, region = normalize_category(raw_cat, company_aliases)
        if not category or len(category) < 3:
            continue
        # Reject a one-word category unless it is a known market name. A segment
        # cut short by the next claim leaves fragments like "Unified", and a
        # wrong row inflates the count — worse than missing the placement.
        if len(category.split()) < 2 and category.lower() not in category_aliases() \
                and category.upper() not in _ACRONYMS:
            continue

        in_scope = firm in IN_SCOPE_FIRMS
        leader = is_leader_placement(tier, report_type)

        # Confidence reflects how much of the row was read vs. inferred.
        confidence = 0.5
        if raw_cat:
            confidence += 0.2
        if report_type in _RANKED_REPORTS:
            confidence += 0.15
        if len(category.split()) >= 2:
            confidence += 0.15
        confidence = round(min(confidence, 1.0), 2)
        if confidence < min_confidence:
            continue

        for cat in _split_joint_categories(category):
            key = (firm, cat.lower(), year, region)
            cand = Placement(
                firm=firm, report_type=report_type, category=cat, category_raw=raw_cat.strip(),
                year=year, tier=tier, region=region, is_leader=leader, in_scope=in_scope,
                confidence=confidence, evidence=seg[:180],
            )
            prev = out.get(key)
            # Keep the strongest reading of a repeated claim, but never let a
            # non-leader mention overwrite a leader one for the same category/year.
            if prev is None or (cand.is_leader, cand.confidence) > (prev.is_leader,
                                                                    prev.confidence):
                out[key] = cand
    return sorted(out.values(), key=lambda p: (-p.year, p.firm, p.category))


def leader_counts_by_year(placements: list[Placement]) -> dict[int, int]:
    """Distinct in-scope categories led per year — the chart's bar heights."""
    by_year: dict[int, set[str]] = {}
    for p in placements:
        if p.is_leader and p.in_scope:
            by_year.setdefault(p.year, set()).add(p.category.lower())
    return {y: len(c) for y, c in sorted(by_year.items())}
