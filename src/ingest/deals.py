"""Acquisitions and disposals, read from the 8-Ks that announce and close them.

A company must file an 8-K within four business days of signing a material
acquisition agreement (Item 1.01) and of completing one (Item 2.01); stock paid
to the sellers is an unregistered issue (Item 3.02). The 10-Q that follows
records the deal in the balance sheet, the share count and the cash flow, but
until then a valuation built from filed statements does not know it happened:
SpaceX closed its $60 billion all-stock purchase of Cursor on 14 August 2026,
issuing 391 million shares, six weeks after the balance sheet its fair value
was computed from.

Most 8-K Item 1.01 filings are not acquisitions at all — notes offerings,
credit agreements, private placements — so a filing is read as a deal only
when it names a merger or purchase agreement AND says who acquires whom. What
is extracted, all from the item text itself:

* role — the filer is the acquirer, the target, or the seller of a business;
* counterparty — the other party, by the name the filing defines;
* consideration — the headline value ("implied equity value of Cursor of $60.0
  billion", "a total purchase price of approximately $8.2 billion"), the cash
  paid at closing, contingent payments kept apart, and the shares issued when
  a completion states them;
* form — cash, stock or both;
* status — announced (1.01) or completed (2.01).

Nothing is inferred beyond the words. A deal whose price the 8-K does not state
is kept with no consideration: that it happened is still worth knowing.

CLI:  python -m src.ingest.deals SPCX AMD
"""
from __future__ import annotations

import re

SILVER_COLUMNS = ("symbol", "cik", "accession", "filed", "item", "status", "role",
                  "counterparty", "agreement", "consideration", "consideration_basis",
                  "cash", "contingent", "shares_issued", "per_share", "form", "evidence",
                  "url", "ingested_at")

_SCALE = {"billion": 1e9, "million": 1e6, "thousand": 1e3}
#: The scale word tolerates a break the HTML put inside it ("$1.0 billio n").
_MONEY = (r"\$\s*(\d[\d,]*(?:\.\d+)?)"
          r"(?:\s*(b\s?i\s?l\s?l\s?i\s?o\s?n|m\s?i\s?l\s?l\s?i\s?o\s?n|thousand))?")

#: The agreements that make a deal. A "Purchase Agreement" alone is how notes
#: are sold to underwriters, so it counts only beside acquisition language.
_AGREEMENT = re.compile(
    r"Agreement\s+and\s+Plan\s+of\s+(?:Merger|Reorganization|Amalgamation)|Merger\s+Agreement"
    r"|Business\s+Combination\s+Agreement|Arrangement\s+Agreement"
    r"|(?:Asset|Stock|Share|Equity|Membership\s+Interest|Unit)\s+Purchase\s+Agreement"
    r"|Securities\s+Purchase\s+Agreement|Purchase\s+and\s+Sale\s+Agreement", re.I)
_ACQUIRE = re.compile(r"\bacquir(?:e|es|ed|ing)\b|\bacquisition\b|\bmerger\b|\bmerge\s+with\b",
                      re.I)
#: A filer selling its own securities or borrowing: a financing, not a deal.
_FINANCING = re.compile(
    r"\b(?:the\s+)?Company\s+(?:agreed\s+to\s+|will\s+|has\s+agreed\s+to\s+)?(?:issue\s+and\s+sell|"
    r"sell\s+and\s+issue|sold\s+and\s+issued)|private\s+placement|underwriting\s+agreement"
    r"|aggregate\s+principal\s+amount|credit\s+agreement|pre-?paid\s+purchase|subscription\s+agreement"
    r"|at-the-market|convertible\s+(?:promissory\s+)?note", re.I)

#: How any 8-K refers to its filer. Each filing adds its own defined name —
#: "Parker-Hannifin Corporation (“Parker”)" — found by `self_names`.
_GENERIC_SELF = ("the Company", "Company", "the Registrant", "Registrant", "we", "us")


def self_names(text: str, filer: str) -> list[str]:
    """The names a filing uses for its filer: the generic ones, the filer's
    registered name, and the short name the filing defines for it."""
    names = list(_GENERIC_SELF)
    core = re.sub(r",?\s+(?:Inc\.?|Corp\.?|Corporation|Ltd\.?|Limited|plc|N\.V\.|S\.A\.|Co\.|"
                  r"Company|Holdings?|Group)\b.*$", "", filer.strip(), flags=re.I).strip()
    if len(core) >= 3:
        names.append(core)
        m = re.search(re.escape(core) + r"[^()]{0,60}\(\s*(?:the\s+)?[“\"]([^”\"]{2,30})[”\"]",
                      text, re.I)
        if m and m.group(1).lower() not in ("company", "registrant"):
            names.append(m.group(1))
    return names


def _patterns(names: tuple[str, ...]) -> dict[str, re.Pattern]:
    # Case-sensitive: "the Company" is the filer, "a Delaware limited
    # liability company (“Seller”)" is not.
    alts = [re.escape(n) if n not in ("we", "us") else f"[{n[0].upper()}{n[0]}]{n[1:]}"
            for n in sorted(names, key=len, reverse=True)]
    me = r"(?-i:" + "|".join(alts) + r")"
    whole = r"wholly[\s-]owned\s+(?:direct\s+or\s+indirect\s+|indirect\s+|direct\s+)?subsidiar\w+"
    return {
        # "... with Cursor surviving the merger as a wholly owned subsidiary of
        # the Company" — the filer acquires.
        "ours": re.compile(r"surviv\w*\s+(?:the\s+(?:merger|mergers)\s+)?as\s+(?:a|an)\s+"
                           r"(?:direct\s+or\s+indirect\s+|indirect\s+|direct\s+)?" + whole
                           + r"\s+of\s+"
                           + me + r"\b", re.I),
        # "... with the Company surviving as a wholly owned subsidiary of
        # Parent", "merge with and into the Company", "each outstanding share of
        # the Company's common stock ... converted into the right to receive" —
        # the filer is acquired.
        "acquired": re.compile(
            r"(?:with\s+" + me + r"\s+surviv\w*[^.]{0,60}?" + whole + r"\s+of\s+(?!" + me + r"\b))"
            r"|(?:merge\s+with\s+and\s+into\s+" + me + r"\b)"
            r"|(?:acquire\s+(?:all\s+of\s+)?(?:the\s+)?(?:issued\s+and\s+)?(?:outstanding\s+)?"
            r"(?:shares|equity\s+interests?|capital\s+stock)\s+(?:of|in)\s+" + me + r"\b)"
            r"|(?:each\s+(?:issued\s+and\s+)?outstanding\s+share\s+of\s+" + me + r"(?:’|')s\s+"
            r"(?:(?:Class\s+[A-Z]\s+)?(?:common|ordinary)\s+(?:stock|shares))[^.]{0,160}?"
            r"converted\s+into\s+the\s+right\s+to\s+receive)", re.I),
        # "AMD (the “Company”) entered into an Agreement and Plan of Merger ...
        # to acquire", "Parker agreed to acquire Filtration Group", "the
        # Company completed its acquisition of".
        "acquires": re.compile(
            me + r"[”\")\s]*\s+entered\s+into\s+[^.]{0,160}?\bto\s+(?:acquire|purchase)\b"
            r"|" + me + r"\s+(?:has\s+|will\s+|agreed\s+to\s+|has\s+agreed\s+to\s+|completed\s+"
            r"(?:its|the)\s+|consummated\s+(?:its|the)\s+)?(?:acquire[ds]?|acquisition\s+of|purchase[ds]?)\b",
            re.I),
        # A subsidiary of the filer, defined by its role in the deal: "Orion
        # Merger Sub, Inc., ... a wholly owned subsidiary of Arxis", "Novanta
        # Medical Technologies Corp., ... an indirect subsidiary of the Company
        # (“Buyer”)", "Spire Midstream LLC, a wholly owned subsidiary of the
        # Company (the “Seller”)".
        "our_sub_buys": re.compile(
            r"subsidiar\w+\s+of\s+" + me + r"\b[^()]{0,40}\(\s*(?:the\s+)?[“\"]\s*"
            r"(?:Buyer|Purchaser|"
            r"Acquir\w*|Merger\s*Sub[^”\"]{0,12}|Bid\s*Co)\s*[”\"]", re.I),
        "our_sub_sells": re.compile(
            r"(?:subsidiar\w+\s+of\s+" + me + r"\b[^()]{0,40}|" + me + r"[^()]{0,60})"
            r"\(\s*(?:the\s+|together,\s+the\s+)?[“\"]\s*Sellers?\s*[”\"]"
            r"|" + me + r"[^.]{0,80}?\bas\s+sellers?\b", re.I),
        "sells": re.compile(
            me + r"\s+(?:has\s+|will\s+|agreed\s+to\s+|has\s+agreed\s+to\s+)?"
            r"(?:sell|sold|completed\s+"
            r"the\s+(?:sale|divestiture|disposition)\s+of|divest|dispose)", re.I),
        "shares_issued": re.compile(
            r"aggregate\s+of\s+(?:approximately\s+)?(\d[\d,]{3,})\s+(?:newly\s+issued\s+)?shares\s+of\s+"
            + me + r"(?:’|')s\s+(?:Class\s+[A-Z]\s+)?(?:common|ordinary)\s+(?:stock|shares)", re.I),
        "stock_paid": re.compile(
            r"(?:paid|payable|consideration)\s+in\s+(?:the\s+form\s+of\s+)?shares|right\s+to\s+receive\s+"
            r"(?:an\s+aggregate\s+of\s+[\d,]+\s+)?shares|(?:issue|issued|issuance\s+of)\s+"
            r"(?:an\s+aggregate\s+of\s+)?[\d,]*\s*(?:newly\s+issued\s+)?shares\s+of\s+" + me, re.I),
    }


#: The completion sentence, whoever the subject: "completed its previously
#: announced acquisition of", "the completion ... of the acquisition from
#: Vodafone", "completed the previously announced sale of its ownership stake".
_BOUGHT = re.compile(r"complet\w+\s+(?:its|the)\s+(?:[\w-]+\s+){0,3}(?:acquisition|purchase)"
                     r"(?:\s*\([^)]{0,60}\))?\s+(?:of|from)\b"
                     r"|\bcompletion\b[^.]{0,220}?\bof\s+the\s+acquisition\s+(?:of|from)\b", re.I)
_SOLD = re.compile(r"complet\w+\s+(?:its|the)\s+(?:[\w-]+\s+){0,3}"
                   r"(?:sale|divestiture|disposition)\s+of\b"
                   r"|\bagreements?\s+for\s+the\s+sale\s+of\b|\bto\s+sell\s+(?:certain|all|substantially)\b"
                   r"|\bthe\s+(?:recent\s+)?divestiture\s+of\b|\(\s*the\s+[“\"]\s*Purchaser\s*[”\"]\s*\)",
                   re.I)
_ANNOUNCED = re.compile(r"previously\s+announced|Closing\s+Date", re.I)
#: A completion stated outside Item 2.01 counts only in an item's opening:
#: later, "completed its acquisition of" is history, not this filing's event.
_COMPLETION_LEAD = 800
#: "WDT will merge with and into Merger Sub" — the filer's own subsidiary
#: absorbs the other party.
_INTO_OUR_SUB = re.compile(r"merge\s+with\s+and\s+into\s+(?:the\s+)?Merger\s+Sub\b", re.I)

#: The counterparty, by the name the filing defines for it:
#: "and Anysphere, Inc. (“Cursor”)", "with Viatris Inc. (“Viatris”)".
_PARTY = re.compile(
    r"(?:\band\s+|\bwith\s+|\bin\s+|\bof\s+|\bby\s+|\bto\s+|\bacquire\s+|,\s+|\bfrom\s+)"
    r"([A-Z][A-Za-z0-9&.,'’\- ]{2,80}?"
    r"(?:Inc\.|Corp\.|Corporation|Company|Co\.|LLC|L\.L\.C\.|Ltd\.?|Limited|plc|PLC|N\.V\.|S\.A\.|"
    r"AG|GmbH|LP|L\.P\.|Trust|Holdings|Group|B\.V\.|S\.p\.A\.|SE|AB|ASA|Pty))"
    r"(?:,\s+an?\s+[^()“]{0,80})?\s*\(\s*(?:the\s+)?[“\"]([^”\"]{2,40})[”\"]", re.S)
_NOT_A_PARTY = re.compile(r"merger\s*sub|purchaser|buyer|parent|seller|company|registrant|issuer"
                          r"|agent|trustee|lender|investor|holder|sponsor|representative", re.I)

#: The headline value, in the words deals are priced in.
_HEADLINE = re.compile(
    r"(?P<basis>(?:implied\s+)?(?:equity|enterprise|transaction)\s+value|(?:aggregate|total)\s+"
    r"(?:purchase\s+price|consideration|merger\s+consideration|transaction\s+value)|(?:cash\s+)?"
    r"purchase\s+price|aggregate\s+value)[^$.;]{0,60}?(?:of\s+)?(?:approximately\s+|about\s+|"
    r"up\s+to\s+)?" + _MONEY, re.I)
_CASH = re.compile(_MONEY + r"[^.;$]{0,40}?\bin\s+cash\b"
                   r"|\bcash\s+(?:consideration|payment|purchase\s+"
                   r"price)\s+of\s+(?:approximately\s+)?" + _MONEY, re.I)
_CONTINGENT = re.compile(r"up\s+to\s+(?:an\s+additional\s+)?(?:[a-z\- ]+\s+)?(?:dollars\s+)?\(?"
                         + _MONEY + r"\)?[^.;]{0,60}?(?:contingent|milestone|earn-?out)", re.I)
_PER_SHARE = re.compile(r"(?:right\s+to\s+receive|receive)\s+" + _MONEY
                        + r"\s+(?:in\s+cash\s+)?per\s+share|" + _MONEY
                        + r"\s+per\s+share\s+in\s+cash",
                        re.I)
_CASH_PAID = re.compile(r"\bin\s+cash\b|cash\s+consideration|all-cash|cash\s+on\s+hand"
                        r"|cash\s+purchase\s+"
                        r"price", re.I)

#: The items read, by the title that follows a real heading. A cross-reference
#: ("the information in Item 2.01 of this Current Report ...") is not followed
#: by the title and is not a heading.
_TITLES = {
    "1.01": r"Entry\s+into",
    "1.02": r"Termination\s+of",
    "2.01": r"Completion\s+of\s+(?:an\s+)?Acquisition",
    "3.02": r"Unregistered\s+Sales",
}
_HEADING = re.compile(r"\bItem\s+(\d\.\d\d)\.?\s*[—–:\-]?\s*(?=[A-Z])", re.I)
_INTRO = re.compile(r"\b(?:Introductory|Explanatory)\s+Note\b", re.I)


#: Below this a "price" is per share or nominal ("for $1"), not a deal value.
_MIN_TOTAL = 100_000.0


def _amount(num: str, scale: str | None) -> float:
    unit = re.sub(r"\s", "", scale or "").lower()
    return round(float(num.replace(",", "")) * _SCALE.get(unit, 1.0), 2)


def _total(v: float | None) -> float | None:
    return v if v is not None and v >= _MIN_TOTAL else None


def item_sections(text: str) -> dict[str, str]:
    """The text under each Item heading of an 8-K, keyed "1.01", "2.01", ...,
    plus "intro" for an Introductory Note, where large deals are described."""
    heads = [m for m in _HEADING.finditer(text)
             if m.group(1) not in _TITLES or re.match(_TITLES[m.group(1)], text[m.end():], re.I)]
    # Only headings that start a section: the next word is a title, not "of
    # this Current Report" or "above".
    heads = [m for m in heads if not re.match(r"(?:of|above|below|hereof)\b", text[m.end():], re.I)]
    out: dict[str, str] = {}
    for i, m in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
        body = text[m.end():end].strip()
        # The cover page lists items too; the section is the longest body.
        if len(body) > len(out.get(m.group(1), "")):
            out[m.group(1)] = body
    intro = _INTRO.search(text)
    if intro:
        first = next((h.start() for h in heads if h.start() > intro.end()), len(text))
        out["intro"] = text[intro.end():first].strip()
    return out


def parse_deal(text: str, filer: str = "") -> dict | None:
    """The deal an 8-K reports, or None when it reports no acquisition.

    `filer` is the registrant's name, from which the filing's own short name
    for it is found ("Parker" for Parker-Hannifin Corporation).
    """
    sec = item_sections(text)
    pats = _patterns(tuple(self_names(text, filer)))
    intro = sec.get("intro", "")
    # Completion first; then the agreement; then an unregistered issue that
    # IS the announcement — AMD reported World Labs under Item 3.02 alone.
    item = None
    for k in ("2.01", "1.01", "3.02"):
        body = sec.get(k, "")
        if not body:
            continue
        full = body
        if k == "2.01":
            full = intro + " " + body
            # "Please see the disclosure set forth under Item 1.01": the deal
            # is described there.
            if len(body) < 600 and "1.01" in sec:
                full += " " + sec["1.01"]
        if k != "2.01" and not (_AGREEMENT.search(body) and _ACQUIRE.search(body)):
            continue
        if k == "2.01" and not _ACQUIRE.search(full):
            continue
        item, body = k, full
        break
    completed = item == "2.01"
    if item is None:
        # A closing reported only beside the loan that paid for it: Viavi's
        # purchase of Spirent's test business closed under Item 1.01 with the
        # term loan, and no Item 2.01, so it was read as a financing.
        for k in ("intro", "1.01"):
            lead = sec.get(k, "")[:_COMPLETION_LEAD]
            if (m := _BOUGHT.search(lead) or _SOLD.search(lead)) and _ANNOUNCED.search(
                    lead[max(0, m.start() - 120):m.end()]):
                item, body, completed = "1.01", sec[k], True
                break
    if item is None:
        return None
    agreement = _AGREEMENT.search(body)
    # A Securities Purchase Agreement under which the filer sells its own
    # stock is a financing, however it is titled.
    if not completed and _FINANCING.search(body[:1500]) and not re.search(
            r"Plan\s+of\s+Merger|Merger\s+Agreement", body[:1500], re.I):
        return None
    # Most specific first: the filer is acquired; then a subsidiary of the
    # filer named as the buyer or seller; then the filer as the subject of
    # "acquire" or "sell"; then a completion sentence with no subject.
    if pats["acquired"].search(body):
        role = "target"
    elif (pats["our_sub_buys"].search(body) or pats["ours"].search(body)
          or _INTO_OUR_SUB.search(body)):
        role = "acquirer"
    elif pats["our_sub_sells"].search(body):
        role = "seller"
    elif pats["acquires"].search(body):
        role = "acquirer"
    elif pats["sells"].search(body) or (_SOLD.search(body) and not _BOUGHT.search(body)):
        role = "seller"
    elif _BOUGHT.search(body):
        role = "acquirer"
    else:
        return None  # a deal is not read without knowing which side the filer is on

    def named_in_completion() -> str | None:
        """The party named in the completion sentence itself, when no defined
        term introduces it: "acquisition of Spirent Communications plc’s
        high-speed ethernet ... business from Keysight"."""
        if not (m := _BOUGHT.search(body[:_COMPLETION_LEAD])):
            return None
        m2 = re.match(r"\s*([A-Z][A-Za-z0-9&.\-]*(?:\s+[A-Z][A-Za-z0-9&.\-]*){0,5})",
                      body[m.end():])
        if not m2:
            return None
        name = re.sub(r"[’']s$", "", re.split(r"\.\s", m2.group(1))[0]).strip(" ,.")
        own = [n for n in names if n not in ("we", "us")]
        if _NOT_A_PARTY.fullmatch(name) or any(
                name.lower().startswith(n) or n.startswith(name.lower()) for n in own):
            return None  # the filer itself, as the subject of a sale
        return name

    names_raw = [n for n in self_names(text, filer) if n not in ("we", "us")]
    names = {n.lower() for n in self_names(text, filer)}
    # A closing told beside its financing defines the deal, not the party:
    # "... from Keysight Technologies, Inc. (the “Transaction”)" is the seller.
    party = named_in_completion() if completed and item != "2.01" else None
    for m in ([] if party else _PARTY.finditer(body[:3000])):
        term = m.group(2).strip()
        if _NOT_A_PARTY.fullmatch(term) or re.search(r"merger\s*sub|\bsub\b", term, re.I) \
                or term.lower() in names \
                or m.group(1).lower().startswith(tuple(names - {"we", "us"})):
            continue
        # "Plan of Merger with Independence Realty Trust, Inc." -> the name
        # after the last connective; "of" and "and" stay ("Bank of America").
        name = re.split(r"\s(?:with|from|by|to)\s(?=[A-Z])", m.group(1))[-1].strip(" ,")
        # Not a date caught by the list comma, and not the filer's own
        # subsidiary ("Reliance Holdings LLC (“Holdings”), a wholly owned
        # subsidiary of Tiptree").
        if re.match(r"(?:January|February|March|April|May|June|July|August|September|October|"
                    r"November|December)\b", name) or re.match(
                        r"[^.]{0,40}?subsidiar\w+\s+of\s+(?:the\s+)?(?:Company|" + "|".join(
                            re.escape(n) for n in names_raw) + r")", body[m.end():m.end() + 120]):
            continue
        party = name
        break
    if party is None and completed:
        party = named_in_completion()

    head = _HEADLINE.search(body)
    consideration = _total(_amount(head.group(2), head.group(3))) if head else None
    cash = next((v for m in _CASH.finditer(body)
                 if (v := _total(_amount(m.group(1) or m.group(3),
                                         m.group(2) or m.group(4))))), None)
    contingent = next((v for m in _CONTINGENT.finditer(body)
                       if (v := _total(_amount(m.group(1), m.group(2))))), None)
    shares = next((float(m.group(1).replace(",", ""))
                   for m in pats["shares_issued"].finditer(body)), None)
    per = _PER_SHARE.search(body) if role == "target" else None
    per_share = _amount(per.group(1) or per.group(3), per.group(2) or per.group(4)) if per else None
    # Where the headline is the cash itself ("will pay $30,000,000 in cash"),
    # the cash is the price; contingent payments stay apart either way.
    if consideration is None and cash is not None and role != "target":
        consideration = cash
    stock = bool(pats["stock_paid"].search(body)) or "3.02" in sec
    paid_cash = bool(_CASH_PAID.search(body))
    form = "mixed" if stock and paid_cash else "stock" if stock else "cash" if paid_cash else ""

    anchor = head or agreement or _ACQUIRE.search(body)
    at = anchor.start() if anchor else 0
    evidence = body[max(0, at - 300):at + 500].strip()
    return {"item": item, "status": "completed" if completed else "announced",
            "role": role, "counterparty": party or "",
            "agreement": agreement.group(0) if agreement else "",
            "consideration": consideration,
            "consideration_basis": (head.group("basis").lower() if head
                                    else "cash" if cash else ""),
            "cash": cash, "contingent": contingent, "shares_issued": shares,
            "per_share": per_share, "form": form, "evidence": evidence}


# ── Ingest ───────────────────────────────────────────────────────────────────

#: The 8-K items a deal is reported under, in the SEC's wording as the event
#: feed stores it.
_DEAL_ITEMS = ("Completion of Acquisition", "Material Definitive Agreement",
               "Unregistered Sales")
#: Deals of companies smaller than this are not read: a micro-cap's "material
#: agreement" is almost always a financing, and nothing downstream values it.
MIN_MARKET_CAP = 300e6


def _main_document(index_url: str) -> str | None:  # pragma: no cover - network
    """The 8-K itself (not its exhibits), from the filing's index page."""
    from src.ingest import sec

    idx = sec.get_text(index_url)
    for row in re.finditer(r"<tr[^>]*>(.*?)</tr>", idx, re.S | re.I):
        cells = re.findall(r"<td[^>]*>(.*?)</td>", row.group(1), re.S | re.I)
        if len(cells) >= 4 and re.sub(r"<[^>]+>", "", cells[3]).strip() in ("8-K", "8-K/A"):
            href = re.search(r'href="([^"]+)"', cells[2])
            if href:
                return "https://www.sec.gov" + href.group(1).replace("/ix?doc=", "")
    return None


def filing_text(index_url: str, accession: str, cache_dir) -> str:  # pragma: no cover - network
    """An 8-K's text, kept in bronze: a filing never changes."""
    from pathlib import Path

    from src.ingest import sec
    from src.ingest.company_narrative import strip_html

    path = Path(cache_dir) / f"{accession}.txt"
    if path.exists():
        return path.read_text()
    url = _main_document(index_url)
    text = strip_html(sec.get_text(url)) if url else ""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return text


def candidates(ch, since: str,
               symbols: list[str] | None = None) -> list[tuple]:  # pragma: no cover - db
    """Deal-item 8-Ks filed since `since` by companies worth reading, one row
    per (symbol, filing): (symbol, cik, company, accession, filed, url)."""
    like = " OR ".join(f"items LIKE '%{i}%'" for i in _DEAL_ITEMS)
    return ch.query(
        "SELECT e.symbol, e.cik, e.company, e.accession, e.filed, e.url "
        f"FROM eightk_events AS e FINAL WHERE ({like}) AND e.filed >= {{since:Date}} "
        "AND e.symbol != '' AND e.symbol IN (SELECT symbol FROM metric_values "
        "WHERE metric = 'market_cap' GROUP BY symbol HAVING argMax(value, dt) >= {cap:Float64}) "
        + ("AND e.symbol IN {syms:Array(String)} " if symbols else "")
        + "ORDER BY e.filed",
        parameters={"since": since, "cap": MIN_MARKET_CAP, "syms": symbols or []}).result_rows


def ingest(ch, *, since: str, as_of: str | None = None, data_dir: str | None = None,
           symbols: list[str] | None = None) -> int:  # pragma: no cover - network
    """Read every deal 8-K since `since` into silver `corporate_deals`."""
    import os
    import time
    from datetime import UTC, datetime
    from pathlib import Path

    import polars as pl

    as_of = as_of or datetime.now(UTC).date().isoformat()
    ts = datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="seconds")
    root = Path(data_dir or os.environ.get("DATA_DIR", "./data"))
    cache = root / "bronze" / "sec" / "deal_8k"
    rows, parsed = [], {}
    for sym, cik, company, acc, filed, url in candidates(ch, since, symbols):
        if acc not in parsed:
            try:
                parsed[acc] = parse_deal(filing_text(url, acc, cache), company)
            except Exception:  # noqa: BLE001 - one filing must not stop the run
                parsed[acc] = None
        deal = parsed[acc]
        if deal:
            rows.append({"symbol": sym, "cik": int(cik), "accession": acc, "filed": str(filed),
                         **deal, "url": url, "ingested_at": ts})
    out = root / "silver" / "corporate_deals" / f"dt={as_of}"
    out.mkdir(parents=True, exist_ok=True)
    schema = {c: pl.Utf8 for c in SILVER_COLUMNS}
    schema.update({"cik": pl.Int64, "consideration": pl.Float64, "cash": pl.Float64,
                   "contingent": pl.Float64, "shares_issued": pl.Float64, "per_share": pl.Float64})
    # A part per run: a rerun on the same day must not rewrite the first
    # run's deals out of silver.
    pl.DataFrame(rows, schema=schema).write_parquet(out / f"part-{time.time_ns()}.parquet")
    print(f"[deals] {len(rows)} deal(s) from {len(parsed)} filing(s) since {since}", flush=True)
    return len(rows)


if __name__ == "__main__":  # pragma: no cover - operator entry point
    import sys

    from scripts.guidance_backfill import _client

    print(ingest(_client(), since=sys.argv[1] if len(sys.argv) > 1 else "2025-06-01"))
