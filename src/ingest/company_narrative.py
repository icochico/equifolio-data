"""Business description and headcount from the 10-K.

The dashboard buys "what does this company do" and "how many people work there"
from a vendor. Both are in every annual report: Item 1 is the business
description a company writes about itself, and Regulation S-K requires the
human-capital disclosure that carries the employee count.

Neither is XBRL-tagged — `dei:EntityNumberOfEmployees` does not exist — so this
is text extraction rather than a field lookup, and it is the only ingest in the
pipeline that reads prose. Two consequences shape the design:

* **A miss is silence, never a guess.** A company whose 10-K does not parse gets
  no description and no headcount, and the dashboard falls back. Inventing a
  summary from the wrong section of a filing would be worse than the vendor.
* **Bronze holds the stripped text, not the raw HTML.** A 10-K is ~1.5 MB of
  markup and ~225 KB of words; at universe scale that is the difference between
  a 15 GB bronze and a 2 GB one. `company_profile.py` makes the same trade for
  the same reason. Re-parsing without re-fetching still works, which is what
  bronze is for.

CLI:  python -m src.ingest.company_narrative AAPL MSFT
"""
from __future__ import annotations

import html
import re
from pathlib import Path

from src.ingest import sec
from src.ingest.base import BaseScraper, reuse, write_atomic

SILVER_COLUMNS = ("symbol", "cik", "description", "employees", "accession",
                  "filed", "fetched_at")

#: Item 1 runs until Item 1A. The heading appears several times in a 10-K: once
#: in the table of contents, once as the section, and again wherever the filing
#: cross-references itself ("see Item 1. Business"). The real one is the first
#: whose body is substantial — a contents entry is followed immediately by the
#: next contents line, and a cross-reference sits inside a later section.
#:
#: A heading set in styled spans can come out of the HTML with a space inside a
#: word — NetScout's reads "Ite m 1. Business" and "PA RT I" — so each letter
#: may be followed by one stray space. 678 of 7,796 annual reports had one;
#: NetScout's matched only its contents entry and it had no description.
def _spaced(word: str) -> str:
    return " ?".join(re.escape(c) for c in word)


_ITEM = _spaced("Item")
_ITEM_1 = re.compile(rf"{_ITEM}\s*1\.?\s*[-–—:]?\s*{_spaced('Business')}", re.I)
_ITEM_1A = re.compile(
    rf"{_ITEM}\s*1 ?A\.?\s*[-–—:]?\s*{_spaced('Risk')}\s*{_spaced('Factors')}", re.I)

#: Not every filer writes "Business" in the heading — Microsoft's section is
#: headed "PART I Item 1" and opens on forward-looking statements. Tried only
#: when the explicit form finds nothing, because a bare "Item 1" also matches
#: page furniture.
_ITEM_1_BARE = re.compile(rf"{_ITEM}\s*1\b(?!\s*[A-C]\b)", re.I)

#: Filers do not agree on the noun. Walmart has associates, Exxon a workforce,
#: banks have colleagues. Matching only "employees" silently loses them.
_HEADCOUNT_NOUN = (r"employees|associates|team\s+members|colleagues|workforce"
                   r"|persons\s+employed|people\s+employed")

#: The verb form: "we employed 223,000 people". Filers split about evenly
#: between stating a count next to a noun and stating it after a verb, and
#: matching only the first loses Microsoft.
_EMPLOYED_VERB = re.compile(
    r"employ(?:s|ed|ing)?\s+(?:approximately\s+|about\s+|over\s+|more\s+than\s+)?"
    r"([\d][\d,]*(?:\.\d+)?)\s*(million|thousand)?",
    re.I,
)

#: "approximately 166,000 full-time equivalent employees". The qualifiers are
#: optional because filers word it a dozen ways; the number and the noun are not.
_EMPLOYEES = re.compile(
    r"([\d][\d,]*(?:\.\d+)?)\s*(million|thousand)?\s+"
    r"(?:full[-\s]?time\s+)?(?:equivalent\s+)?(?:and\s+part[-\s]?time\s+)?"
    r"(?:global\s+|worldwide\s+)?"
    rf"(?:{_HEADCOUNT_NOUN})",
    re.I,
)

#: A description longer than this is a table of contents or a whole filing that
#: failed to segment, not a summary.
MAX_DESCRIPTION = 1_400
#: How much of the business section peer matching reads. Twice the description
#: and more: an opening pitch fills the first 1,400 characters, the products
#: come after it. Longer still dilutes every match (see transform/business_peers).
BUSINESS_TEXT_CHARS = 3_000

#: Below this a candidate section is a contents line, not Item 1.
MIN_SECTION = 1_500



def strip_html(raw: str) -> str:
    """HTML → one line of readable text. Pure."""
    # Script and style bodies are not prose and would otherwise land mid-sentence.
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", raw)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    # Non-breaking spaces survive unescaping as U+00A0 and break word matching.
    return re.sub(r"\s+", " ", text.replace("\xa0", " ")).strip()


_ITEM_HEADING = re.compile(rf"\b{_ITEM}\s*\d+[A-C]?\s*\.", re.I)


_MENTION = re.compile(r"[\"“‘'(]\s*$|\b(?:see|refer to|under|in|and|of|with|our|part i,?)\s*$", re.I)


_ITEM_1B = re.compile(rf"{_ITEM}\s*(?:1 ?B|1 ?C|2)\.?\s*[-–—:]?\s*"
                      r"(?:Unresolved|Cybersecurity|Properties)", re.I)


def risk_section(text: str) -> str:
    """Item 1A of a 10-K, whole. "" when absent."""
    for m in _ITEM_1A.finditer(text):
        if _MENTION.search(text[max(0, m.start() - 24):m.start()]):
            continue
        stop = next((e.start() for e in _ITEM_1B.finditer(text, m.end())), len(text))
        # A contents entry is followed at once by the next item's.
        if stop - m.end() >= MIN_SECTION:
            return text[m.end():stop].strip()
    return ""


def business_section(text: str) -> str:
    """Item 1 of a 10-K, whole. "" when absent.

    Takes the *last* "Item 1. Business" heading: the first is the table of
    contents entry, and starting there yields a list of page numbers.
    """
    # A mention ("Refer to “Item 1A. Risk Factors”") does not end the section.
    ends = [m.start() for m in _ITEM_1A.finditer(text)
            if not _MENTION.search(text[max(0, m.start() - 24):m.start()])]

    def first_substantial(pattern) -> str:
        """The first Item 1 heading with a real section under it.

        First rather than largest. Both were tried: taking the largest span
        catches a late cross-reference that runs on to a much later Item 1A, and
        it broke Coca-Cola and Walmart, which the first-match rule gets right.
        A contents entry is followed immediately by its own Item 1A line, so the
        length floor is what excludes it.

        The known cost: a filing whose Item 1 opens with a forward-looking
        statements notice leads with that notice. Microsoft's does. Skipping it
        would mean recognising boilerplate by sight, which is a bigger promise
        than this extractor should make.
        """
        for m in pattern.finditer(text):
            start = m.end()
            stop = next((e for e in ends if e > start), len(text))
            body = text[start:stop].strip()
            # A table of contents whose "Item 1A" line is spelled so the end
            # pattern misses it ("Item 1 A .") passes the length floor: 122
            # companies, Bank of America and FedEx among them, were described
            # by their own contents page. Four item headings in the opening
            # stretch is a contents page, not a business.
            if len(body) >= MIN_SECTION and len(_ITEM_HEADING.findall(body[:MIN_SECTION])) < 4:
                return body
        return ""

    return re.sub(r"^\W+", "", first_substantial(_ITEM_1) or first_substantial(_ITEM_1_BARE))


def extract_business(text: str, limit: int = MAX_DESCRIPTION) -> str:
    """The opening of Item 1, trimmed to `limit` characters. "" when absent."""
    body = business_section(text)
    if not body:
        return ""
    # Filings open the section with boilerplate before the business itself.
    return _trim_at_sentence(skip_corporate_preamble(body), limit)


#: The words of a corporate-structure paragraph: formation, listing, the
#: holding-company plumbing.
_LEGAL = re.compile(
    r"was (?:initially )?(?:formed|incorporated|organized)|Delaware (?:corporation|limited)"
    r"|initial public offering|\bIPO\b|joint venture|managing member|non-controlling interest"
    r"|reorganization|business combination|spin-?off|we refer to|subsidiar", re.I)
#: A heading that starts the business proper.
_OVERVIEW = re.compile(
    r"(?<=[.”)\s])(?:Business\s+)?Overview\b|(?<=[.”)\s])Our\s+(?:Company|Business)\b"
    r"(?!\s+(?:Segments?|Strateg\w*|Model|Lines?|Units?|Operations)\b)(?=\s+[A-Z])"
    r"|(?<=[.”)\s])(?:Company|Business)\s+Overview\b")
_PREAMBLE_SPAN = 4_000


def skip_corporate_preamble(body: str) -> str:
    """Item 1 from its "Overview", when it opens with corporate structure.

    Fluence's Item 1 opens with "Inception and Organization": the Siemens and
    AES joint venture, the IPO, the managing-member structure — 1,300
    characters that filled the whole description, so the one sentence that
    says what Fluence does ("a global market leader delivering intelligent
    energy storage") never made it in, and its description matched other
    holding companies instead of other energy-storage firms.

    The opening is skipped only when an Overview heading follows soon and the
    text before it is mostly legal structure. A blank-check company, whose
    formation is its business, has no such heading and keeps its opening.
    """
    m = _OVERVIEW.search(body, 1, _PREAMBLE_SPAN)
    if not m:
        return body
    head = body[:m.start()]
    if len(_LEGAL.findall(head)) < 3:
        return body
    return body[m.start():]


#: A prospectus has no Item 1. Its summary opens with a notice that it is a
#: summary, then the business under one of these headings.
_SUMMARY = re.compile(r"PROSPECTUS\s+SUMMARY", re.I)
_SUMMARY_LEAD = re.compile(
    r"\b(?:Our\s+Mission|Overview|Our\s+Company|Who\s+We\s+Are|Our\s+Business)\b")
_SUMMARY_WINDOW = 4_000


def extract_prospectus_business(text: str, limit: int = MAX_DESCRIPTION) -> str:
    """The business, from an IPO prospectus's summary. "" when absent.

    For a company that has listed but not yet filed an annual report — SpaceX
    listed in June 2026 with only a 10-Q since — the prospectus is the only
    filing that says what it does. The LAST "Prospectus Summary" heading is the
    section (the first is the table of contents), and the business starts at
    the first of its usual headings after the standard "this summary
    highlights..." notice.
    """
    # Not a reference to it: Quantinuum's prospectus ends on "See ... “Prospectus
    # Summary—Recent Developments", 850,000 characters after the section.
    heads = [m for m in _SUMMARY.finditer(text)
             if not re.search(r"[“\"‘']\s*$", text[max(0, m.start() - 4):m.start()])]
    if not heads:
        return ""
    start = heads[-1].end()
    lead = _SUMMARY_LEAD.search(text, start, start + _SUMMARY_WINDOW)
    if not lead:
        return ""
    body = text[lead.start():lead.start() + limit * 3]
    return _trim_at_sentence(body, limit) if len(body) >= 300 else ""


def _trim_at_sentence(text: str, limit: int) -> str:
    """Cut at the last sentence end within `limit`, so it never ends mid-word."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    stop = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return (cut[:stop + 1] if stop > limit // 3 else cut).strip()


#: What a company says of its buyers and of those who would take them.
_CUSTOMERS = re.compile(r"\bcustomers?\b|\bclients?\b|\bcompet|\bend[- ]markets?\b|\bdevelopers\b|"
                        r"\bconsumers?\b|\bguests\b|\bpatients\b|\bmembers\b|\bdistributors\b|"
                        r"\bsubscribers\b|\bborrowers\b|\btenants\b", re.I)
#: Law and risk, not the business.
_NOT_CUSTOMERS = re.compile(r"\bhsr\b|lawsuit|antitrust|privacy|regulat|compensation|talent|hiring|"
                            r"annual report|forward-looking|table of contents", re.I)
#: Sentences that say who the customers are or why they choose the company, as
#: against those that only mention them.
_TELLING = re.compile(
    r"our (?:\w+ )?(?:customers|clients|members|tenants)\b|customers (?:include|are|choose|rely|value|benefit|depend)|"
    r"customer base|competitive (?:advantage|strength|factor|position)|we (?:primarily )?compete|competitors include|"
    r"differentiat|loyal|renewal|retention|installed base|switching|trusted|lower (?:cost|price)|ecosystem|"
    r"million (?:\w+ ){0,2}(?:developers|members|customers|users|clients|subscribers|households)", re.I)
#: Room for what it says of customers, and of competitors, which come last in
#: Item 1 and would never fit behind a long product list.
CUSTOMER_TEXT_CHARS, COMPETITOR_TEXT_CHARS = 6_500, 2_500


def extract_customers(text: str) -> str:
    """The sentences of Item 1 about customers and competitors, in order: what a
    summary of who buys, and why, is written from."""
    body = skip_corporate_preamble(business_section(text))
    found = [(n, s.strip()) for n, s in enumerate(re.split(r"(?<=[.!?])\s+(?=[A-Z•])", body))
             if 40 <= len(s) <= 900 and _CUSTOMERS.search(s) and not _NOT_CUSTOMERS.search(s)]
    out: list[tuple[int, str]] = []
    room = {False: CUSTOMER_TEXT_CHARS, True: COMPETITOR_TEXT_CHARS}
    for n, s in sorted(found, key=lambda x: (not _TELLING.search(x[1]), x[0])):
        rival = re.search(r"\bcompet", s, re.I) is not None
        if len(s) <= room[rival]:
            out.append((n, s))
            room[rival] -= len(s) + 1
    return " ".join(s for _, s in sorted(out))


#: What keeps a company's rivals out, in its own words...
_GUARDS = re.compile(
    r"\bpatents?\b|proprietary|trade ?marks?\b|\bbrands?\b|ecosystem|installed base|network effect|switching|"
    r"long-term (?:contract|agreement|relationship)|recurring|economies of scale|our (?:\w+ )?scale\b|\band scale\b|lowest[- ]cost|low-cost|"
    r"(?:largest|leading|only) (?:\w+ ){0,4}(?:provider|producer|manufacturer|network|supplier|operator|retailer|company)|"
    r"barriers? to entry|competitive (?:advantage|strength|position)|differentiat|exclusiv|irreplaceable|"
    r"million (?:\w+ ){0,2}(?:developers|members|customers|users|subscribers|households)|"
    r"research and development|retention rate|renewal rate|licen[sc]es? (?:from|to operate)|years of (?:experience|data)", re.I)
#: ...and what could let them in.
_ERODES = re.compile(
    r"\bcompetit(?:ors?|ion|ive)\b|new entrants?|alternative (?:products|technolog|solutions)|substitut|"
    r"(?:design|develop|build|make)(?:ing)? their own|in-house|insourc|lower[- ]priced|price pressure|pricing pressure|"
    r"commoditi[sz]|obsole|patents? (?:\w+ ){0,4}expir|expiration of|loss of exclusivity|generic|biosimilar|"
    r"concentrat|limited number of customers|export control|disintermediat|market share", re.I)
_BOILERPLATE = re.compile(r"annual report|forward-looking|table of contents|stock price|stockholders|"
                          r"indemnif|lawsuit|key personnel|qualified personnel|hire|talent|takeover", re.I)
GUARD_TEXT_CHARS, ERODE_TEXT_CHARS = 5_500, 4_500


def _sentences(body: str, wanted, room: int) -> str:
    """The sentences of `body` that say the most `wanted` things, in their own
    order, within `room`."""
    found = [(n, s.strip()) for n, s in enumerate(re.split(r"(?<=[.!?])\s+(?=[A-Z•])", body))
             if 60 <= len(s) <= 700 and wanted.search(s) and not _BOILERPLATE.search(s)]
    out = []
    for n, s in sorted(found, key=lambda x: (-len({m.lower() for m in wanted.findall(x[1])}), x[0])):
        if len(s) <= room:
            out.append((n, s))
            room -= len(s) + 1
    return " ".join(s for _, s in sorted(out))


def extract_moat(text: str) -> str:
    """What a 10-K says keeps rivals out, then what could let them in: the
    source of the Moat tab's summary."""
    return (_sentences(skip_corporate_preamble(business_section(text)), _GUARDS, GUARD_TEXT_CHARS)
            + "\n\n" + _sentences(risk_section(text), _ERODES, ERODE_TEXT_CHARS)).strip()


_TURNOVER = re.compile(
    r"\b(?:turnover|attrition)(?:\s+rate)?\b[^.%]{0,90}?\b(\d{1,2}(?:\.\d+)?)\s*(?:%|percent)", re.I)
#: A part of the workforce, or other turnover altogether.
_PART_TURNOVER = re.compile(
    r"inventor|asset|portfolio|tenant|receivable|customer|revenue|industry|average for|manager|"
    r"involuntary|part-time|management turn|leadership|executive|hourly|sales|regrett|key |annual turnover|worldwide|global turnover|"
    r"\btax|fine|less than|contributed|tech services", re.I)
#: "a 3.9% turnover rate in 2025 compared to 6.8% in 2024": the figure comes first.
_FIRST = re.compile(r"(\d{1,2}(?:\.\d+)?)\s*(?:%|percent)\s+(?:[a-z]+\s+){0,2}$", re.I)


def extract_turnover(text: str) -> float | None:
    """The share of employees who left in the year, where the company states
    it, as a fraction."""
    for m in _TURNOVER.finditer(text):
        before = text[max(0, m.start() - 60):m.start()]
        first = _FIRST.search(before)
        pct = float(first.group(1) if first else m.group(1))
        if not _PART_TURNOVER.search(before + text[m.start():m.end()]) and 0 < pct <= 90:
            return round(pct / 100, 4)
    return None


#: A company stating its own headcount: "we employed approximately 19,700
#: people", "a workforce of approximately 109,000 people", "and its subsidiaries
#: had approximately 10,300 employees".
_ABOUT = r"(?:(?:approximately|about|o\s?ver|more\s+than|nearly|roughly|around|a\s+total\s+of|an\s+aggregate\s+of|some)\s+){0,2}"
_STATED = re.compile(
    r"\b(?:h\s?ad|have|has|(?-i:With)|employ(?:s|ed)?|(?:team|workforce|staff|headcount)\s+(?:of|was|totall?ed|consist(?:s|ed)\s+of)"
    r"|(?:employees|associates|team\s+members)\s+(?:totall?ed|(?:was|were)?\s*(?:consisted|comprised)\s+of)|our)\s+" + _ABOUT + r"(?P<n>\d[\d,]*(?:\.\d+)?)\s*(?P<scale>million|thousand)?\s+"
    r"(?P<kind>(?:[A-Za-z][A-Za-z-]*,?\s+){0,5}?)"
    r"(?:employees|associates|team\s*members|teammates|colleagues|people|persons|individuals)\b(?!\s+(?:stock|visit\w*|who\s+purchased|and\s+preferred\s+customer))", re.I)
#: "Boeing's total workforce was approximately 182,000", with no noun after it, and
#: "our workforce from 29,957 to 123,670 employees".
_WORKFORCE_WAS = re.compile(
    r"\b(?:workforce|headcount|number\s+of\s+employees)\s+(?:(?:was|of|is|totall?ed)\s+" + _ABOUT
    + r"|from\s+(?:approximately\s+)?\d[\d,]*\s+to\s+(?:approximately\s+)?)(\d{1,3}(?:,\d{3})+)\b"
    r"(?!\s*(?:%|percent|million|thousand|with\s+strengths))", re.I)
#: "Total worldwide employment at the end of 2025 was approximately 25,430", and
#: Unisys, which "employed approximately 15,000 professionals".
_EMPLOYMENT_WAS = re.compile(
    r"\btotal\s+(?:worldwide\s+|global\s+)?employment\b[^.$]{0,40}?\bwas\s+" + _ABOUT + r"(\d{1,3}(?:,\d{3})+)\b"
    r"|\bemployed\s+" + _ABOUT + r"(\d{1,3}(?:,\d{3})+)\s+professionals\b", re.I)
#: "1,800 employees who are represented by unions ... and approximately 26,700
#: employees who are not represented by unions": the two together.
_UNION_AND_NOT = re.compile(
    r"(\d[\d,]*)\s+employees\s+who\s+(?:are|were)\s+represented\s+by\b[^.]{0,120}?\band\s+(?:approximately\s+)?"
    r"(\d[\d,]*)\s+employees\s+who\s+(?:are|were)\s+not\s+represented", re.I)
#: "53,859 full-time and 1,474 part-time employees": the two together.
_FULL_AND_PART = re.compile(
    r"(\d[\d,]*)\s+(?:regular\s+)?full[-\s]?time\s+(?:employees\s+)?and\s+(?:approximately\s+)?(\d[\d,]*)\s+"
    r"(?:regular\s+)?part[-\s]?time\s+(?:employees|associates|team\s*members|colleagues)", re.I)
#: Prudential's "Region Number of Employees ... U.S. 13,879 13,687 ... Total 36,824".
_TABLE_TOTAL = re.compile(
    r"\bnumber\s+of\s+(?:employees|associates)\b(?:(?!\bTotal\b)[^$]){0,250}?\bTotal\s+(\d{1,3}(?:,\d{3})+)\b(?!\s*%)", re.I)
#: Someone else's employees, or people who no longer are.
_NOT_OURS = re.compile(
    r"\b(?:customers?|clients?|portfolio\s+compan\w+|worksite|employers|employer\s+groups?|participants?|members\s+of|(?<!non-)union|"
    r"terminat\w+|laid\s+off|reduc\w+|eliminat\w+|sever\w+|layoffs?|franchisees?|tenants?|contractors?|experience|RSUs?|units|shares|options|audience|readers|subscribers|visitors|reach\w*)\b",
    re.I)


def _headcount(num: str, scale: str | None) -> int:
    return int(float(num.replace(",", "")) * {"million": 1_000_000, "thousand": 1_000}.get((scale or "").lower(), 1))


def _is_year(num: str) -> bool:
    return bool(re.fullmatch(r"(?:19|20)\d\d", num))


def extract_employees(text: str) -> int | None:
    """Headcount from the human-capital disclosure, or `None`.

    A sentence in which the company states its own headcount comes first, the
    largest of them: parts of a workforce (a region, a union) are stated the
    same way. Only with none does any number beside the word count, again the
    largest. Taking the largest number anywhere served Principal its
    customers' 3.3 million employees, Flowers a cost of $1,430,136 thousand
    and IBM the year of its 2014 Employees Stock Purchase Plan.
    """
    stated: list[int] = []
    for m in _STATED.finditer(text):
        around = text[max(0, m.start() - 60):m.start()] + " " + m.group("kind")
        if not _is_year(m.group("n")) and not _NOT_OURS.search(around.rsplit(". ", 1)[-1]):
            stated.append(_headcount(m.group("n"), m.group("scale")))
    stated += [_headcount(m.group(1), None) for m in _WORKFORCE_WAS.finditer(text)
               if not _NOT_OURS.search(text[max(0, m.start() - 60):m.start()].rsplit(". ", 1)[-1])]
    stated += [_headcount(m.group(1) or m.group(2), None) for m in _EMPLOYMENT_WAS.finditer(text)
               if not _NOT_OURS.search(text[max(0, m.start() - 60):m.start()].rsplit(". ", 1)[-1])]
    for m in [*_FULL_AND_PART.finditer(text), *_UNION_AND_NOT.finditer(text)]:
        stated.append(_headcount(m.group(1), None) + _headcount(m.group(2), None))
    stated += [_headcount(m.group(1), None) for m in _TABLE_TOTAL.finditer(text)]
    if good := [n for n in stated if 100 <= n <= 5_000_000]:
        return max(good)

    best: int | None = None
    for m in list(_EMPLOYEES.finditer(text)) + list(_EMPLOYED_VERB.finditer(text)):
        around = text[max(0, m.start() - 60):m.start()]
        after = text[m.end():m.end() + 20]
        if (_is_year(m.group(1)) or "$" in around[-3:] or _NOT_OURS.search(around)
                or re.match(r"[-\s]related|\s+(?:stock|costs?|compensation)\b", after, re.I)):
            continue
        n = _headcount(m.group(1), m.group(2))
        # A bare number under 100 next to "employees" is a percentage, a plan
        # participant count or a footnote reference far more often than a
        # workforce, and taking the maximum means one bad match wins outright.
        if 100 <= n <= 5_000_000 and (best is None or n > best):
            best = n
    return best


def latest_annual(cik: int) -> tuple[str, dict] | None:
    """(form, filing) of a company's newest 10-K, else its newest prospectus;
    None with neither. One submissions read answers both."""
    subs = sec.submissions(str(cik), max_age_hours=sec.SAME_RUN_HOURS)
    for form in ("10-K", "424B4"):
        if filings := sec.filings_in(subs, form, limit=1):
            return form, filings[0]
    return None


def _head(path: Path) -> list[str]:
    """A cached report's metadata line: cik, accession, filing date, form."""
    with path.open(encoding="utf-8") as fh:
        return fh.readline().rstrip("\n").split("\t")


class CompanyNarrativeScraper(BaseScraper):
    source = "sec"
    dataset = "company_narrative"

    def __init__(self, symbols: dict[str, int], data_dir=None) -> None:
        super().__init__(data_dir)
        #: {ticker: cik}
        self.symbols = symbols
        self.fetch_errors = 0

    @staticmethod
    def _on_disk(bdir: Path) -> dict[str, Path]:
        """{accession: cached report} from the newest earlier folder and this one.
        The folder is per run, so every Sunday downloaded every company's 10-K
        again: 7,557 of 7,665 on 22 December 2026 were the week before's. (The
        text is stored stripped: after a change to `strip_html`, move the old
        folders away so the reports are read again.)"""
        earlier = sorted(d for d in bdir.parent.glob("dt=*") if d.is_dir() and d < bdir)
        out: dict[str, Path] = {}
        for d in [*earlier[-1:], bdir]:
            for f in d.glob("*.txt"):
                parts = _head(f)
                if len(parts) == 4:
                    out[parts[1]] = f
        return out

    def fetch(self, date: str) -> Path:
        bdir = self.bronze_dir(date)
        bdir.mkdir(parents=True, exist_ok=True)
        errors = 0
        have = self._on_disk(bdir)
        latest: dict[int, tuple[str, dict] | None] = {}
        for ticker, cik in sorted(self.symbols.items()):
            out = bdir / f"{ticker}.txt"
            if out.exists():          # idempotent: a re-run resumes
                continue
            try:
                # A listed company without an annual report yet (a recent IPO)
                # is described by its prospectus instead.
                if cik not in latest:   # one lookup for all a company's tickers
                    latest[cik] = latest_annual(cik)
                if latest[cik] is None:
                    continue
                form, f = latest[cik]
                if (old := have.get(f["accession"])) is not None and _head(old) == [
                        str(cik), f["accession"], f["filing_date"], form]:
                    reuse(old, out)
                    continue
                raw = sec.get_text(
                    sec.doc_url(str(cik), f["accession"], f["primary_doc"]))
            except Exception:  # noqa: BLE001 - one company must not stop the run
                errors += 1
                continue
            # First line is metadata, the rest is the stripped filing.
            write_atomic(
                out, f"{cik}\t{f['accession']}\t{f['filing_date']}\t{form}\n{strip_html(raw)}")
            have[f["accession"]] = out
        self.fetch_errors = errors
        return bdir

    def parse(self, bronze_dir: Path) -> object:
        from datetime import UTC, datetime

        import polars as pl

        ts = datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="seconds")
        rows = []
        for f in sorted(bronze_dir.glob("*.txt")):
            head, _, body = f.read_text(encoding="utf-8").partition("\n")
            parts = head.split("\t")
            if len(parts) not in (3, 4):
                continue
            cik, accession, filed = parts[:3]
            form = parts[3] if len(parts) == 4 else "10-K"
            extract = extract_prospectus_business if form == "424B4" else extract_business
            description = extract(body)
            business_text = extract(body, BUSINESS_TEXT_CHARS)
            employees = extract_employees(body)
            if not description and employees is None:
                continue  # nothing extracted is not a row
            rows.append({
                "symbol": f.stem, "cik": int(cik), "description": description,
                "business_text": business_text,
                "customer_text": extract_customers(body) if form == "10-K" else "",
                "moat_text": extract_moat(body) if form == "10-K" else "",
                "turnover": extract_turnover(business_section(body)),
                "employees": employees, "accession": accession, "filed": filed,
                "fetched_at": ts,
            })
        schema = {"symbol": pl.Utf8, "cik": pl.Int64, "description": pl.Utf8,
                  "business_text": pl.Utf8,
                  "customer_text": pl.Utf8, "moat_text": pl.Utf8, "turnover": pl.Float64,
                  "employees": pl.Int64, "accession": pl.Utf8, "filed": pl.Utf8,
                  "fetched_at": pl.Utf8}
        return pl.DataFrame(rows, schema=schema) if rows else pl.DataFrame(schema=schema)


def ingest_narrative(symbols: dict[str, int] | None = None, as_of: str | None = None,
                     data_dir: str | None = None) -> int:  # pragma: no cover - network
    from datetime import UTC, datetime

    as_of = as_of or datetime.now(UTC).date().isoformat()
    if symbols is None:
        from src.ingest.symbols import fetch_symbols

        symbols = {r["ticker"].upper(): int(r["cik"])
                   for r in fetch_symbols() if r.get("ticker") and r.get("cik")}
    scraper = CompanyNarrativeScraper(symbols, data_dir=data_dir)
    df = scraper.parse(scraper.fetch(as_of))
    scraper.write_silver(df, as_of)
    return len(df)


if __name__ == "__main__":  # pragma: no cover - operator entry point
    import sys

    from src.ingest.symbols import fetch_symbols

    wanted = {s.upper() for s in sys.argv[1:]}
    all_syms = {r["ticker"].upper(): int(r["cik"])
                for r in fetch_symbols() if r.get("ticker") and r.get("cik")}
    picked = {k: v for k, v in all_syms.items() if not wanted or k in wanted}
    print(f"companies: {len(picked)}")
    print(f"rows -> silver: {ingest_narrative(picked)}")
