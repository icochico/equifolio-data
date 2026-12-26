"""EPS guidance, read from the company's own earnings release.

Analyst consensus is a vendor's property. A company's own outlook is not: it is
published in the press release attached to an 8-K under Item 2.02, which is a
filing like any other, and so is ours to redistribute.

It is a different claim from consensus and the UI must say which it is showing.
Guidance is what management expects; consensus is what the street expects. They
often disagree, and a company that guides low and beats has told you something
the consensus number does not.

Coverage will be partial by nature, and that is the honest outcome rather than
a gap to paper over. Many companies guide revenue and margins but not EPS —
ServiceNow guides subscription revenue, operating margin and free cash flow —
and some guide nothing at all.

Parsing prose is where accuracy goes quietly wrong, so the rules are strict:

* A figure is read only from a sentence that names **earnings per share** and a
  **period**. A dollar amount near the word "guidance" is not enough: the same
  paragraph often carries revenue in billions and EPS in dollars.
* **GAAP and non-GAAP are recorded separately, never merged.** A release
  usually states both, and they are not interchangeable: the adjusted figure
  excludes what the company chose to exclude.
* A **range** stays a range. Collapsing "$1.20 to $1.30" to a midpoint throws
  away the company's own statement of its uncertainty; the midpoint is derived
  on read, from both ends that were filed.
* Anything ambiguous is skipped and counted, not guessed.

CLI:  python -m src.ingest.eps_guidance NOW AAPL
"""
from __future__ import annotations

import re

SILVER_COLUMNS = ("symbol", "filed", "accession", "scope", "basis",
                  "eps_low", "eps_high", "evidence", "ingested_at")

#: Item 2.02 by its printed name; the numeric code is not in the index text.
RESULTS_ITEM = "Results of Operations"

#: Thousands separators included: without them "$1,250 million" reads as "$1",
#: a plausible-looking EPS built out of a revenue figure.
#: A loss's bracket or minus may sit before the dollar sign, "($0.12)" as well as
#: "$(0.12)": read from the "$" on, 487 releases' losses were stored as profits.
#: The bracket is the amount's own only when it closes on it: in "$5 million
#: ($0.12 per share)" it is an aside. A minus after a figure is a range's dash.
_AMOUNT = (r"(?:\(\s*\$\s*\d[\d,]*(?:\.\d+)?\s*\)|(?<![\d)])(?<![\d)]\s)[-−]\s?\$\s*\d[\d,]*(?:\.\d+)?"
           r"|\$\s*\(?[-−]?\d[\d,]*(?:\.\d+)?\)?)")
#: A magnitude word after the figure means it was never a per-share number.
_MAGNITUDE = re.compile(r"^\s*(?:million|billion|thousand|bn|mm)\b", re.I)
#: "$0.53 +/- $0.05" (Marvell), "$1.20 to $1.30", "$1.20 - $1.30",
#: "$1.20–$1.30", or a single "$1.20".
_RANGE = (rf"(?P<mid>{_AMOUNT})\s*(?:\+\s*/\s*[-−]|±)\s*(?P<pm>{_AMOUNT})"
          rf"|(?P<low>{_AMOUNT})\s*(?:to|through|[-–—]|and)\s*"
          rf"(?P<high>{_AMOUNT}|-?\d[\d,]*\.\d+)"
          rf"|(?P<single>{_AMOUNT})")

#: The words that make a sentence about earnings per share. "EPS" alone counts;
#: "earnings per share" must be contiguous so that "earnings" and a separate
#: "per share" elsewhere in a long sentence cannot combine into a false match.
_EPS_PHRASE = re.compile(
    r"\bEPS\b|earnings\s+per\s+(?:diluted\s+|basic\s+)?share|"
    r"(?:(?:diluted|basic)\s+)?(?:net\s+)?(?:income|loss|earnings)\s+per\s+share|"
    r"per\s+(?:diluted|basic)\s+share",
    re.I,
)
_NON_GAAP = re.compile(r"non[-\s]?GAAP|adjusted", re.I)
_GAAP = re.compile(r"\bGAAP\b", re.I)
#: A sentence has to be forward-looking to be guidance at all.
_FORWARD = re.compile(
    r"expect\w*|guidance|outlook|anticipat\w*|forecast\w*|project\w*|"
    r"\bsees\b|estimat\w*\s+(?:to|that)|\bwill\b",
    re.I,
)
_QUARTER = re.compile(
    r"\b(?:first|second|third|fourth|1st|2nd|3rd|4th|Q[1-4]|next|current|coming)\b[^.]{0,20}?quarter"
    r"|quarter\s+end\w*|\bQ[1-4]\s*(?:FY)?\s*\d{2,4}",
    re.I,
)
#: A whole-year scope. "fiscal 2027" alone is NOT one: "the fourth quarter of
#: fiscal 2027" names a quarter and dates it, and reading that as ambiguous
#: threw away the commonest phrasing there is.
_FULL_YEAR = re.compile(
    r"full[-\s]?year|for\s+the\s+(?:fiscal\s+)?year|fiscal\s+year\s+20\d\d|year\s+end\w+",
    re.I,
)
#: Year-ish only when nothing names a quarter.
_YEAR_LOOSE = re.compile(r"fiscal\s+20\d\d|\bFY\s*20\d\d", re.I)

#: An EPS outside this range is a misread: a revenue figure, a share count, or
#: a percentage that happened to carry a dollar sign.
_MIN_EPS, _MAX_EPS = -100.0, 100.0

#: A guidance UPDATE states the old range before the new one: "updating its
#: adjusted diluted EPS guidance range for the full year 2026 from $13.91 -
#: $14.11 to $13.87 - $14.07". Taking the first range on that sentence records
#: the figure the company has just withdrawn.
_UPDATE = re.compile(r"\bfrom\s+\$", re.I)

#: A reconciliation table's heading, run together with its cells once the
#: table is flattened to text: SmartStop's "Reconciliation of the Range of
#: Estimated GAAP ... Net Income Per Share ... to ... FFO, As Adjusted Per
#: Share" yielded $0.49 labelled non-GAAP EPS — a cell that may be either
#: measure. A table that sets two per-share measures side by side cannot say
#: which column a figure belongs to.
_RECONCILIATION = re.compile(r"^\s*reconciliation\b|\breconciliation of\b.{0,200}\bto\b", re.I)

#: The figure is a component of the guidance, not the guidance: "includes an
#: unfavorable impact of $0.58 per share related to acquired IPR&D". Matched
#: against the words immediately before the amount.
_COMPONENT = re.compile(
    r"(?:impact|charge|benefit|headwind|tailwind|expense|cost|gain|loss|dilution|"
    r"contribution|amortization)\s+of\s*(?:(?:approximately|about|roughly)\s*)?$"
    r"|(?:includ\w+|related\s+to|comprising|consisting\s+of|reflect\w+|excluding)\s*$",
    re.I,
)


#: The amount is a dividend: "declared a quarterly dividend of $0.15 per share",
#: "Dividend Declared: $0.66 per share". Micron's dividend sentence ran into its
#: outlook table, and $0.15 became its quarter's EPS guidance. Matched against
#: the words immediately before the amount.
_DIVIDEND = re.compile(r"\bdividends?\b(?:[^.;]|\.\d){0,60}$", re.I)
#: Two bases named side by side as column titles: "FQ3-26 GAAP (1) Outlook
#: Non-GAAP (2) Outlook". Farther apart they are prose, not a table's head.
_COLUMNS = re.compile(
    r"(?<![-\w])(?P<a>GAAP|non[-\s]?GAAP)\b[^$.;]{0,40}?"
    r"(?<![-\w])(?P<b>non[-\s]?GAAP|GAAP)\b", re.I)


def _money(text: str) -> float | None:
    raw = text.strip()
    negative = "(" in raw or raw.lstrip("$ ").startswith(("-", "−"))
    digits = re.sub(r"[^\d.]", "", raw)
    if not digits or digits.count(".") > 1:
        return None
    try:
        value = float(digits)
    except ValueError:
        return None
    return -value if negative else value


#: The words that make a figure a loss though it is printed bare: "GAAP net
#: loss per share for the third quarter was $0.12". Not "net income (loss) per
#: share", whose figure carries its own sign.
_LOSS_LABEL = re.compile(
    r"(?<!or )(?<!/ )(?<!/)(?<!\()\bloss(?:es)?\s+per\s+(?:diluted\s+|basic\s+|common\s+|ordinary\s+)*share"
    r"|(?<!or )(?<!/ )(?<!/)(?<!\()\bloss(?:es)?\s+(?:of|(?:to\s+be\s+)?(?:in\s+the\s+range\s+of|between))\s*$", re.I)
_PROFIT_LABEL = re.compile(r"\b(?:income|earnings|profit|EPS)\b", re.I)


def _is_loss(lead: str) -> bool:
    """Whether the words leading up to a bare amount call it a loss: the last
    of loss and profit named in them."""
    losses = list(_LOSS_LABEL.finditer(lead))
    if not losses:
        return False
    return not _PROFIT_LABEL.search(lead, losses[-1].end())


def sentences(text: str) -> list[str]:
    """Split on sentence ends, keeping decimals and abbreviations intact."""
    clean = re.sub(r"\s+", " ", text)
    # A period followed by a space and a capital, or a semicolon, ends a
    # sentence; "$1.20" and "Inc." do not.
    return [s for s, _ in segments(clean)]


#: Where one sentence or list item ends: a sentence end, a bullet, or a
#: footnote marker before a capital ("...per share (2) For the full year...").
#: A closing quote may follow the stop and an opening one start the next:
#: Marvell's "...EPS of $3.07 ...,” said Matt Murphy, Chairman and CEO. “We
#: expect..." read as one sentence, and the year's result as its guidance.
_BREAK = re.compile(r"(?<=[.;])\s+(?=[“\"]?[A-Z(])|(?<=[.;][”\"])\s+(?=[“\"]?[A-Z(])"
                    r"|(?<=\(\d\))\s+(?=[A-Z])|\s*([\u2022\u25cf])\s*")
#: An outlook's title standing alone before its bullets, with no colon:
#: "Third Quarter of Fiscal 2027 Financial Outlook • Net revenue is ...".
_TITLE = re.compile(r"^[^.;:!?]{0,100}\b(?:outlook|guidance)$", re.I)


def segments(text: str) -> list[tuple[str, bool]]:
    """Sentences and list items, each flagged True when it is a bullet."""
    return [(piece, kind == "bullet") for piece, kind in _pieces(text)]


def _pieces(text: str) -> list[tuple[str, str]]:
    """Sentences and list items, each with how it began: after a bullet
    ("bullet"), after a footnote marker ("note": the same table or sentence
    run on), or after a sentence end ("text")."""
    clean = re.sub(r"\s+", " ", text)
    out: list[tuple[str, str]] = []
    pos, kind = 0, "text"
    for m in _BREAK.finditer(clean):
        piece = clean[pos:m.start()].strip()
        if piece:
            out.append((piece, kind))
        pos = m.end()
        if m.group(1) is not None:
            kind = "bullet"
        else:
            kind = "note" if clean[m.start() - 1] == ")" else "text"
    piece = clean[pos:].strip()
    if piece:
        out.append((piece, kind))
    return [q for piece, kind in out for q in _heading_off_a_bullet(piece, kind)]


#: The heading of the next block, run onto the last bullet of this one because
#: the heading has no bullet of its own: Astera Labs' "... of approximately 185
#: million Non-GAAP Financial Outlook (2) :". As one piece ending in a colon the
#: bullet read as a heading, and both of its ranges were lost.
_TRAILING_HEADING = re.compile(
    r"\s((?:[A-Z0-9][\w&-]*\s+){0,8}(?:Outlook|Guidance)\b[^.:;]{0,20}:)$")


def _heading_off_a_bullet(piece: str, kind: str) -> list[tuple[str, str]]:
    m = _TRAILING_HEADING.search(piece) if kind == "bullet" else None
    if m is None or not piece[:m.start()].strip():
        return [(piece, kind)]
    return [(piece[:m.start()].strip(), kind), (m.group(1), "text")]


def _table_row(sentence: str, context: str) -> list[dict] | None:
    """An outlook table's EPS row with one range per column: Micron's
    "Diluted earnings per share $18.90 ± $0.40 $19.15 ± $0.40" under "GAAP
    (1) Outlook Non-GAAP (2) Outlook". `context` is the table's heading and
    column titles, split off by their footnote markers. None when the row is
    not two ranges under two named bases."""
    eps = _EPS_PHRASE.search(sentence)
    if eps is None:
        return None
    after = sentence[eps.end():]
    ranges = [m for m in re.finditer(_RANGE, after) if not m.group("single")]
    # The row's two cells: right after its label, and next to each other. A
    # reconciliation puts an adjustment between them, and a row whose cells
    # are elsewhere in a long run of text is not this row.
    if (len(ranges) < 2 or ranges[0].start() > 20
            or after[ranges[0].end():ranges[1].start()].strip()):
        return None
    header = f"{context} {sentence[:eps.start()]}"
    if _RECONCILIATION.search(header) or re.search(r"reconciliation", header, re.I):
        return None
    heads = list(_COLUMNS.finditer(header))
    if not heads:
        return None
    a, b = heads[-1].group("a"), heads[-1].group("b")
    cols = ["gaap" if x.upper() == "GAAP" else "non-gaap" for x in (a, b)]
    scope = _scope_of(header)
    if cols[0] == cols[1] or scope is None:
        return None
    out = []
    for basis, m in zip(cols, ranges[:2], strict=False):
        if m.group("mid"):
            mid, pm = _money(m.group("mid")), _money(m.group("pm"))
            if mid is None or pm is None:
                return None
            low, high = round(mid - abs(pm), 4), round(mid + abs(pm), 4)
        else:
            low, high = _money(m.group("low")), _money(m.group("high"))
            if low is None or high is None:
                return None
        if not (_MIN_EPS <= low <= _MAX_EPS and _MIN_EPS <= high <= _MAX_EPS):
            return None
        evidence = (header + sentence[eps.start():])[-400:]
        out.append({"scope": scope, "basis": basis, "eps_low": min(low, high),
                    "eps_high": max(low, high), "evidence": evidence})
    return out


def _scope_of(text: str) -> str | None:
    """'quarter' or 'year' when the text names exactly one kind of period."""
    is_quarter = bool(_QUARTER.search(text))
    is_full_year = bool(_FULL_YEAR.search(text))
    if is_quarter and not is_full_year:
        return "quarter"
    if is_full_year and not is_quarter:
        return "year"
    if not is_quarter and _YEAR_LOOSE.search(text):
        return "year"
    return None


#: How far past an EPS phrase its figure may be: "EPS for the second quarter of
#: fiscal 2027 is expected to be between $2.28 and $2.48" is 65 characters. A
#: figure farther off, in a flattened table or a run-on slide, is some other
#: cell: Marvell's "$1B+" of synergies, Bloom's cost of sales.
_ANCHOR_REACH = 120

#: The words before an EPS phrase that make it a reconciliation line, not the
#: guidance: NetApp's "Adjustments of Specific Items to Net Income Per Share:".
_ADJUSTMENT_LINE = re.compile(r"adjustments?\b[^$]{0,40}$|\bitems\s+to\s*$", re.I)

#: The figure is a result being compared, not a forecast: "Non-GAAP diluted
#: EPS of $0.47, up $0.32 or 213.3% year-over-year" (Viavi's quarter, in the
#: same run as "above the high end of our guidance").
_REPORTED_CHANGE = re.compile(
    r"^\s*,?\s*(?:up|down|or\s*[+\-−]\s*\d)\b"
    r"|^[^.;$]{0,30}\b(?:year[-\s]over[-\s]year|YoY)\b", re.I)


#: Between an EPS phrase and its figure, a past tense says the figure is a
#: result: AMD's "diluted earnings per share was $1.46".
_PAST = re.compile(r"\b(?:was|were|(?:in|de)creased|rose|fell|grew|declined|totall?ed)\b", re.I)
#: A figure brought in to compare: "versus 2024 Adjusted EPS of $4.49".
_COMPARED = re.compile(
    r"\b(?:versus|vs\.?|compared\s+(?:to|with)|than|prior[-\s]year)\b[^$;]{0,30}$", re.I)
#: A lone figure followed at once by another is a results row's columns:
#: "Diluted Earnings Per Share $ 1.90 $ 1.19 $ 1.19" (this quarter, last
#: quarter, a year ago).
_NEXT_COLUMN = re.compile(rf"^\s*{_AMOUNT}")
#: How far before a figure the words saying it is expected may be. A run-on
#: table of thousands of characters always holds an "outlook" somewhere.
_FORWARD_REACH = 400


def _amount_range(m) -> tuple[float, float] | None:
    if m.group("mid"):
        mid, pm = _money(m.group("mid")), _money(m.group("pm"))
        if mid is None or pm is None:
            return None
        return round(mid - abs(pm), 4), round(mid + abs(pm), 4)
    if m.group("single"):
        v = _money(m.group("single"))
        return None if v is None else (v, v)
    low, high = _money(m.group("low")), _money(m.group("high"))
    return None if low is None or high is None else (low, high)


def _anchored(sentence: str, scope: str, *, forward_from_heading: bool) -> list[dict]:
    """The figure stated for each EPS phrase in `sentence`: the first amount
    after the phrase, within `_ANCHOR_REACH` and before the next phrase, with
    the basis the words at that phrase name.

    Read per sentence instead, a figure anywhere in a run-on table counted
    (Akamai's $0.77, AMD's $1.46, Coherent's $2.37 of revenue), and one basis
    word labelled every figure: Vertiv's "diluted EPS of $2.08 and adjusted
    diluted EPS of $2.25" served the GAAP $2.08 as non-GAAP."""
    anchors = list(_EPS_PHRASE.finditer(sentence))
    # Each phrase's figure: the range just before a "per diluted share" ("net
    # income of $1.82 to $2.19 per diluted share"), else the first amount after
    # it, before the next phrase.
    picks: list[tuple[int, object] | None] = []
    for i, a in enumerate(anchors):
        floor = anchors[i - 1].end() if i else 0
        back = None
        if a.group(0).lower().startswith("per"):
            head = sentence[max(floor, a.start() - 60):a.start()]
            ends = [m for m in re.finditer(_RANGE, head) if len(head) - m.end() <= 3]
            if ends:
                back = (a.start() - len(head) + ends[-1].start(), ends[-1])
        if back is not None:
            picks.append(back)
            continue
        stop = anchors[i + 1].start() if i + 1 < len(anchors) else len(sentence)
        window = sentence[a.end():min(stop, a.end() + _ANCHOR_REACH)]
        found = list(re.finditer(_RANGE, window))
        two_ended = [m for m in found if not m.group("single")]
        if _UPDATE.search(window) and len(two_ended) > 1:
            found = two_ended[-1:]   # an update: the range it changes to
        picks.append((a.end() + found[0].start(), found[0]) if found else None)
    labels = []
    for i, a in enumerate(anchors):
        # The words since the last phrase that had a figure: "Adjusted Diluted
        # Earnings per Share (EPS) of $2.90" names its basis before the first of
        # its two phrases, and the figure follows the second.
        floor = max((anchors[j].end() for j in range(i) if picks[j] is not None), default=0)
        pick = picks[i]
        lo = min(a.start(), pick[0]) if pick else a.start()
        hi = max(a.end(), pick[0]) if pick else a.end()
        ctx = sentence[max(floor, lo - 60):hi]
        labels.append("non-gaap" if _NON_GAAP.search(ctx)
                      else "gaap" if _GAAP.search(ctx) else None)
    out: list[dict] = []
    for i, a in enumerate(anchors):
        if picks[i] is None:
            continue
        if _ADJUSTMENT_LINE.search(sentence[max(0, a.start() - 60):a.start()]):
            continue
        if _COMPARED.search(sentence[max(0, a.start() - 40):a.start()]):
            continue
        basis = labels[i]
        if basis is None:
            if any(lab == "non-gaap" for j, lab in enumerate(labels) if j != i):
                basis = "gaap"  # the other phrase is the adjusted one
            else:
                basis = ("non-gaap" if _NON_GAAP.search(sentence)
                         else "gaap" if _GAAP.search(sentence) else None)
        if basis is None:
            continue  # a release states which; a guess here is a wrong label
        at, m = picks[i]
        window = sentence[at - m.start():]  # so that window[m.start():] is the figure on
        rng = _amount_range(m)
        if rng is None:
            continue
        low, high = min(rng), max(rng)
        if low > 0 and _is_loss(sentence[max(0, min(a.start(), at) - 60):at]):
            low, high = -high, -low
        if not (_MIN_EPS <= low <= _MAX_EPS and _MIN_EPS <= high <= _MAX_EPS):
            continue
        after = window[m.end():]
        if _MAGNITUDE.match(after):
            continue
        before = sentence[max(0, at - 60):at]
        if _COMPONENT.search(before) or _DIVIDEND.search(before) or _COMPARED.search(before):
            continue
        if (_REPORTED_CHANGE.search(after) and not forward_from_heading
                and not _FORWARD.search(sentence[:at])):
            continue
        if at > a.end() and _PAST.search(sentence[a.end():at]):
            continue
        if m.group("single") and _NEXT_COLUMN.match(after):
            continue
        near = sentence[max(0, at - _FORWARD_REACH):at + 80]
        if not forward_from_heading and not _FORWARD.search(near):
            continue
        out.append({"scope": scope, "basis": basis, "eps_low": low, "eps_high": high,
                    "evidence": sentence[:400]})
    return out


def parse_guidance(text: str) -> list[dict]:
    """Every EPS range a release states as an expectation.

    One row per (scope, basis) the release names. Rows carry the sentence they
    came from, so any figure can be checked against the filing that stated it.
    """
    out: list[dict] = []
    seen: set[tuple] = set()
    # The period a list's lead-in names ("For the third quarter of 2026:"),
    # which its bullets inherit when they name none themselves. Teradata states
    # every range that way. It lasts only as long as the list: the first
    # sentence that is not a bullet ends it.
    # Whether the block of headings and bullets is an outlook: "Outlook For
    # the third quarter of 2026:" says so, and the "For the full year 2026,
    # Teradata increases the following ranges:" list after it is still part of
    # it. A bullet in it need not repeat "expected".
    heading: str | None = None
    outlook = False
    # The pieces a footnote marker split off before this one: a table's
    # heading and column titles ("...third quarter of 2026: FQ3-26 GAAP (1)",
    # "Outlook Non-GAAP (2)").
    chain: list[str] = []
    prev = ""
    for sentence, kind in _pieces(text):
        bullet = kind == "bullet"
        chain = [*chain, prev][-3:] if kind == "note" else []
        prev = sentence
        row = _table_row(sentence, " ".join(chain)) if chain else None
        if row:
            for r in row:
                key = (r["scope"], r["basis"], r["eps_low"], r["eps_high"])
                if key not in seen:
                    seen.add(key)
                    out.append(r)
            continue
        if sentence.endswith(":") or (not bullet and _TITLE.match(sentence)):
            # "Non-GAAP Financial Outlook:" under "Third Quarter of Fiscal 2026
            # Financial Outlook" names no period: it is the same outlook's
            # second list, for the same quarter.
            within = outlook and heading and _FORWARD.search(sentence) and not (
                _QUARTER.search(sentence) or _FULL_YEAR.search(sentence) or _YEAR_LOOSE.search(sentence))
            heading = heading if within else _scope_of(sentence)
            outlook = outlook or bool(_FORWARD.search(sentence))
            continue
        if not bullet:
            heading, outlook = None, False
        forward = _FORWARD.search(sentence) or (bullet and heading and outlook)
        if not _EPS_PHRASE.search(sentence) or not forward:
            continue
        if _RECONCILIATION.search(sentence):
            continue
        # A sentence naming a quarter AND a whole year, or naming neither, does
        # not say which period its number belongs to — unless it is a bullet
        # under a heading that does, and names nothing of its own.
        scope = _scope_of(sentence)
        if scope is None and bullet and heading and not (
                _QUARTER.search(sentence) or _FULL_YEAR.search(sentence)):
            scope = heading
        if scope is None:
            continue
        from_heading = bool(bullet and heading and outlook)
        for r in _anchored(sentence, scope, forward_from_heading=from_heading):
            key = (r["scope"], r["basis"], r["eps_low"], r["eps_high"])
            if key not in seen:
                seen.add(key)
                out.append(r)
    return out


def midpoint(row: dict) -> float:
    """The number to show for a range the company gave as two ends."""
    return (row["eps_low"] + row["eps_high"]) / 2


# ── Reported figures ─────────────────────────────────────────────────────────
#
# The same release states what the quarter actually earned, on both bases. The
# non-GAAP one is the number the market quotes and the consensus is struck
# against — and taking it from the release rather than a vendor makes it
# filings-derived, so it may be redistributed like everything else here.

#: An EPS row in a results table: a label naming earnings per share, then the
#: first figure on the row. Releases put the current quarter in the first
#: column — ServiceNow's "Non-GAAP net income per share - diluted (2)(3) $ 0.90
#: $ 0.81 $ 1.87 $ 1.62" is this quarter, the year-ago quarter, then the two
#: six-month columns — so only the first is read and the rest are ignored.
_EPS_ROW = re.compile(
    # The basis qualifier is part of the label, with at most a couple of words
    # between it and the noun ("Non-GAAP diluted earnings per share"). Read
    # from a wider run-up instead, a "Non-GAAP Reconciliation" heading two rows
    # above labelled the GAAP row non-GAAP, and both bases came out identical.
    # "Adjusted (non-GAAP) diluted net income per potential common share" is
    # Ciena's: the qualifier in parentheses, and the share a "potential
    # common" one.
    r"(?P<label>(?:non-?gaap\s+|adjusted\s+(?:\(\s*non-?gaap\s*\)\s+)?)?(?:[a-z-]+\s+){0,2}?"
    r"(?:net\s+(?:income|loss)|earnings|income)\s+per\s+(?:potential\s+common\s+)?share"
    r"[^$]{0,60}?)"
    r"(?P<amt>\(\s*\$\s*[\d,]+\.\d{2}\s*\)|\$\s*\(?[-−]?[\d,]+\.\d{2}\)?)",
    re.I,
)

#: A sentence about what happened, not what is expected. Guidance words are
#: disqualifying: "we reported $0.90 and expect $1.00" says both things and
#: cannot be attributed to one.
_REPORTED = re.compile(
    r"\breported\b|\bwas\b|\bwere\b|deliver\w*|post\w+|came\s+in|"
    r"for\s+the\s+(?:quarter|three\s+months)\s+ended",
    re.I,
)


#: A figure followed by "to $1.30": a range, which only an outlook states. Not
#: a dash: tables print "—" for an empty cell, and "$ 2.52 — $ 1.10" is two
#: columns.
_RANGE_AFTER = re.compile(r"\s*(?:to|through)\s+\$\s*\(?-?\d|\s+[-–]\s+\d+\.\d{2}\b(?!\s*\$)")


#: The cells after a row's first: "$ 0.26 $ (1.59 )". A bracket or minus among
#: them means the row prints its own signs, and a bare figure in a row called
#: "Net loss per share" is a quarter that made money (Hippo's $1.78, INNV's $0.06).
_NEXT_CELLS = re.compile(r"(?:\s*\$?\s*[(\-−]?\s*\$?\s*[-−]?\d[\d,]*\.\d{2}\s*\)?){1,4}")


def _signed_row(text: str, end: int) -> bool:
    cells = _NEXT_CELLS.match(text, end)
    return bool(cells and re.search(r"[(\-−]", cells.group(0)))


def _basis_of(label: str) -> str:
    return "non-gaap" if re.search(r"non-?gaap|adjusted", label, re.I) else "gaap"


#: The words just before a figure's label that make it the one compared with:
#: "compared to GAAP basic and diluted net income per share of $0.07".
_COMPARED_LABEL = re.compile(
    r"\b(?:versus|vs\.?|compare[sd]?\s+(?:to|with)|up\s+from|down\s+from|(?<=,)\s+from)\b[^$;.]{0,110}$", re.I)
#: "Adjusted EPS increased by 11% as compared to the prior-year period to $1.21":
#: the comparison is over, and the figure after "to" is the result.
_RISEN_TO = re.compile(r"(?:\b(?:period|year|quarter)|\d)\s+to\s*$", re.I)
#: A figure for more than the quarter: "$(0.35) for the full year 2024".
_LONGER = re.compile(r"\s*(?:per\s+(?:diluted\s+)?share\s+)?(?:in|for)\s+(?:the\s+)?(?:first\s+)?"
                     r"(?:full[-\s]?(?:fiscal\s+)?year|(?:fiscal\s+)?year\s+ended|(?:six|nine|twelve)[-\s]months?)\b", re.I)
#: A period named with its year: "Q1 2024", "3Q24", "FY'24", "the third quarter
#: of fiscal 2024", "the same period in 2025".
_DATED = re.compile(
    r"(?:\bQ[1-4]\s*(?:FY)?\s*['’]?|\b[1-4]Q\s*['’]?|\bFY\s*['’]?"
    r"|\b(?:quarter|period|year|months\s+ended\s+\w+\s+\d{1,2},?)\s+(?:of\s+|in\s+)?(?:fiscal\s+(?:year\s+)?)?)"
    r"(20\d\d|\d\d)\b(?![.,]\d)", re.I)

#: The years over a table's columns, "2023 2024" or "2023 2024 2023 2024".
_YEAR_HEAD = re.compile(r"(?<![\d,.$])20\d\d(?:\s+(?:Q[1-4]\s+)?20\d\d)+(?![\d,.]\d)")
#: How far above a row its table's column years may be.
_HEAD_REACH = 4000
#: One cell of a results row, with or without its dollar sign.
_CELL = re.compile(r"\s*(?P<v>\$?\s*[(\-−]?\s*\$?\s*[-−]?\d[\d,]*\.\d{2}\s*\)?)")


#: Bare cells between a row's label and its first dollar sign: "0.14 0.18 $ 0.15".
_BARE_CELLS = re.compile(r"(?P<v>(?:\(\s*|[-−])?\d[\d,]*\.\d{2}(?:\s*\))?)"
                         r"(?:\s+\(?\s*[-−]?\d[\d,]*\.\d{2}\s*\)?)*\s*$")
#: Where the words about one figure end and those about its comparison begin.
_OWN_END = re.compile(r"\$|[•●▪§■·◦]|[.;]\s|\b(?:compared?|versus|vs|than|from|over|up|down|higher|lower|"
                      r"increas\w*|decreas\w*|improv\w*|against|and|while|reflect\w*)\b", re.I)
#: Where the clause a figure sits in began: "... in the same period in 2024,
#: and diluted earnings per share of $4.96" starts a new one at the comma.
_CLAUSE_START = re.compile(r"[.;:)•●▪§■·◦]\s|,\s+(?:and|while)\s")
#: A label in capitals right after a period is the next item, not what the
#: period qualifies: "up 14% compared to Q2 FY 2024 Diluted Earnings Per Share
#: $3.11", "compared to the prior-year quarter Earnings per share of $2.60".
_NEXT_ITEM = re.compile(r"(?:\d|\b(?:year|quarter|period))\s+(?:[-–]\s+)?(?=(?:Diluted|Basic|Net|Earnings|Adjusted)\s)")
#: Two figures for two periods: "$(0.25) and $(0.24), respectively".
_RESPECTIVELY = re.compile(rf"\s*(?:and|,)\s*{_AMOUNT},?\s+(?:in\s+\w+\s+\w+,?\s+)?respectively", re.I)


#: Words that put a figure in a whole year, or in the year so far: "adjusted
#: diluted earnings per share in 2025 were $9.11", "were $12.77 in 2023".
_YEAR_SPAN = re.compile(
    r"\bfull[-\s]?(?:fiscal[-\s]?)?year\b|\b(?:fiscal\s+)?year\s+ended\b|\bfor\s+the\s+(?:fiscal\s+)?year\b"
    r"|\byear[-\s]to[-\s]date\b|\b(?:first\s+)?(?:six|nine|twelve)[-\s]months?\b|\b(?:first|second)\s+half\b"
    r"|\b(?:in|for)\s+(?:fiscal\s+(?:year\s+)?)?20\d\d\b|\bfiscal\s+(?:year\s+)?20\d\d\b|\bFY\s?['’]?\d\d\b"
    r"|\b(?:record|milestone)\s+year\b|\b(?:in|for)\s+the\s+current\s+(?:fiscal\s+)?year\b", re.I)
#: Words that put it in a quarter.
_QUARTER_SPAN = re.compile(r"\bquarter(?:ly)?\b|\bthree[-\s]months?\b|\bQ[1-4]\b|\b[1-4]Q", re.I)
#: How far back prose may have named the period it is still speaking of.
_SPAN_REACH = 700


#: A figure stated in prose, not a row's: "per share was $4.84", "EPS of $1.05".
_STATED = re.compile(r"\b(?:was|were|of|to|at|totaled|reached)\s*$", re.I)


#: A year that only says which quarter: "the first quarter of fiscal 2025",
#: "fourth quarter and full year 2024 results", "three and nine months ended".
_OF_A_QUARTER = re.compile(r"(?:\bquarter\b|\bthree\b|\bQ[1-4]\b|\b[1-4]Q)[^.;$]{0,30}$", re.I)
#: Right after a figure: "$12.77 in 2023". Further on, it is the next heading.
_YEAR_NEXT = re.compile(r"\s*(?:per\s+(?:diluted\s+)?share\s+)?(?=(?:in|for|during)\b)", re.I)


#: "$2.66 decreased 11% year to year for the fourth quarter": the period can
#: follow the comparison. Up to the end of the sentence or bullet.
_FOR_THE_QUARTER = re.compile(r"[^•●▪■;$]{0,70}?\b(?:for|in)\s+the\s+(?:\w+\s+)?(?:fiscal\s+)?(?:quarter|three\s+months)\b", re.I)


#: "Grew 4% to $3.00 Cash Flow ... for the Full Year".
_FOR_THE_YEAR = re.compile(r"(?:[^•●▪■;.]|\.(?=\d)){0,80}?\bfor\s+the\s+full[-\s]year\b", re.I)
#: Where the item a figure is part of began.
_ITEM = re.compile(r"[•●▪■◦]|[.;]\s")


def _year_spans(words: str) -> list[int]:
    """Where `words` name a whole year, or the year so far, in its own right."""
    return [m.end() for m in _YEAR_SPAN.finditer(words)
            if not _OF_A_QUARTER.search(words[max(0, m.start() - 45):m.start()])]


def _names_the_quarter(item: str, after: str) -> bool:
    return _quarter_last(item) or bool(_FOR_THE_QUARTER.match(after.split(". ")[0]))


def _told_of_the_quarter(text: str, printed: str) -> bool:
    """Whether the release states the same figure where only a quarter has been
    named for a while, and nowhere in a clause about the year."""
    figure = re.sub(r"[\s$()]", "", printed)
    told = False
    for m in re.finditer(r"\$\s*\(?" + re.escape(figure) + r"(?!\d)", text):
        before = text[max(0, m.start() - _SPAN_REACH):m.start()]
        if _whole_year(_ITEM.split(before[-160:])[-1], text[m.end():m.end() + 110], ""):
            return False
        near = before[-350:]
        told = told or bool(_quarter_last(before) and _QUARTER_SPAN.search(near) and not _year_spans(near))
    return told


def _quarter_last(words: str) -> bool:
    """Whether the last period `words` name is a quarter."""
    quarters = [m.end() for m in _QUARTER_SPAN.finditer(words)]
    return bool(quarters) and quarters[-1] > max(_year_spans(words), default=-1)


def _whole_year(own: str, after: str, before: str) -> bool:
    """Whether a figure in prose covers more than the quarter: by the words
    around it, or, where they name no period, by the last one named in
    `before` ("" to go by its own words alone)."""
    if _FOR_THE_YEAR.match(after):
        return True
    after = _own_words(after) if _YEAR_NEXT.match(after) else ""
    # The last period named is the figure's: "a gain recorded in the third
    # quarter of 2025, adjusted diluted earnings per share in 2025 were $9.11".
    if _quarter_last(own + " " + after):
        return False
    if _year_spans(own) or _year_spans(after):
        return True
    spans = _year_spans(before)
    quarters = [m.end() for m in _QUARTER_SPAN.finditer(before)]
    return bool(spans) and spans[-1] > (quarters[-1] if quarters else -1)


#: An outlook's figure by what follows it: "$9.15 - $9.45", "$3.27-3.32",
#: "$3.74 to 3.81", "$ 10.01 9% to 10%", "$2.00, plus or minus 25 cents".
_OUTLOOK_AFTER = re.compile(
    r"\s*(?:(?:-|–|to)\s*\(?\$?\s*\(?(?P<high>\d[\d,]*\.\d{2})|(?P<other>\d+(?:\.\d+)?\s*%\s*(?:-|–|to)\s*\d+(?:\.\d+)?\s*%"
    r"|,?\s*(?:plus\s+or\s+minus|\+/-|±)))", re.I)
#: The next column of an outlook, whose first is last year's actual: "$3.83 $4.01 - $4.15".
_OUTLOOK_NEXT = re.compile(r"\s*\$\s*(?P<low>\d[\d,]*\.\d{2})\s*(?:-|–|to)\s*\$?\s*(?P<high>\d[\d,]*\.\d{2})")


def _is_range(low: float, high: float) -> bool:
    return 0 < abs(low) and abs(high) != abs(low) and 1 / 1.6 <= abs(high) / abs(low) <= 1.6


def _in_outlook(text: str, printed: str, end: int) -> bool:
    """Whether the figure ending at `end` is one of an outlook's. A hyphen can
    also be an empty cell ("2.52 - $ 1.10"), so its two ends must be near."""
    if (m := _OUTLOOK_AFTER.match(text, end)):
        low = _money(printed)
        if m.group("other") or (low is not None and _is_range(low, float(m.group("high").replace(",", "")))):
            return True
    m = _OUTLOOK_NEXT.match(text, end)
    return bool(m and _is_range(*(float(m.group(g).replace(",", "")) for g in ("low", "high")))
                and float(m.group("high").replace(",", "")) > float(m.group("low").replace(",", "")))


#: The figure is a change, not a level: "increased $0.60, or 29.3%, to $2.65",
#: "a decrease in net loss per share of approximately $0.35", "There was a $0.01 impact".
_CHANGED_BY = re.compile(r"\b(?:increased|decreased|grew|rose|fell|declined|improved)\s+(?:by\s+)?(?:approximately\s+)?$"
                         r"|\b(?:increase|decrease|improvement|decline|reduction)\s+in\b[^.;$]{0,80}$|\bthere\s+was\s+an?\s+$"
                         r"|\bimpact\s+of\s+(?:approximately\s+)?$|\bbetween\s+$|\bapprox\.?\s*$|>\s*$", re.I)
_CHANGE_AFTER = re.compile(r"\s*(?:per\s+(?:diluted\s+)?share\s+)?(?:impact|reduction|increase|decrease|benefit|charge)\b", re.I)
#: Distributable earnings are not the GAAP figure, whatever the row calls itself.
_DISTRIBUTABLE = re.compile(r"\bdistributable\s+(?:earnings\s+per\b|$)", re.I)
_INVESTMENT_INCOME = re.compile(r"\binvestment\s+(?:income\s+per\b|$)", re.I)


def _not_the_eps(lead: str, label: str, printed: str) -> bool:
    """A per-share measure beside the EPS. Net investment income in brackets is
    an aside ("net investment income per share ($0.91) divided by the
    dividend"), not a loss."""
    named = lead[-25:] + label
    return bool((_basis_of(label) == "gaap" and _DISTRIBUTABLE.search(named))
                or ("(" in printed and _INVESTMENT_INCOME.search(named) and not _is_loss(named)))


def _own_clause(before: str) -> str:
    """The words before a figure that belong to it."""
    if _RISEN_TO.search(before):
        return ""
    return _NEXT_ITEM.split(_CLAUSE_START.split(before)[-1])[-1]


def _own_words(after: str) -> str:
    """The words after a figure that still describe it, up to a comparison."""
    return _OWN_END.split(after)[0]


def _stale(words: str, filed: str | None, *, last: bool = False) -> bool:
    """Whether the first (or last) period named in `words` is over before the
    one a release filed on `filed` reports. The year before the filing's is
    still the one reported until April; from May on it is the comparison."""
    if not filed:
        return False
    named = list(_DATED.finditer(words))
    if not named:
        return False
    year = int(named[-1 if last else 0].group(1))
    year += 2000 if year < 100 else 0
    filed_year, month = int(filed[:4]), int(filed[5:7])
    return year < (filed_year if month >= 5 else filed_year - 1)


#: A change column after the two years': "$ 0.10 $ 1.93 (95) %". Such a table
#: sets this period first, whatever years the nearest heading names.
_CHANGE_COLUMN = re.compile(r"\s*(?:\(?\s*[-−]?[\d,.]+\s*\)?\s*%|N/?M\b|up\b|down\b)", re.I)


def _older_year_first(text: str, at: int, end: int) -> bool:
    """Whether the table holding the row at `at` prints last year's column
    before this one's (Alphabet, Rivian): "2023 2024", once or twice over. A
    longer run of years is a history, and says nothing here. Nor does a row
    whose cells after the first (from `end`) are not one per year: the heading
    is then another table's (Array Digital's has a change column)."""
    heads = list(_YEAR_HEAD.finditer(text, max(0, at - _HEAD_REACH), at))
    if not heads:
        return False
    years = [int(y) for y in re.findall(r"20\d\d", heads[-1].group(0))]
    cells, pos = 1, end
    while cells < 6 and (m := _CELL.match(text, pos)):
        cells, pos = cells + 1, m.end()
    if _CHANGE_COLUMN.match(text, pos):
        return False
    return cells == len(years) in (2, 4) and years[1] == years[0] + 1 and years == years[:2] * (len(years) // 2)


def parse_reported(text: str, filed: str | None = None) -> list[dict]:
    """Per-share figures the release states for the quarter just ended.

    `filed` is the release's date, which tells the period reported from the
    year-ago one a sentence compares it with.

    Read from the results tables first, where every release puts them, and from
    prose only for the bases the tables did not carry. Diluted beats basic, and
    the first figure on a row is the quarter being reported.
    """
    found: dict[str, dict] = {}
    # Set once an adjusted figure in prose was left out for its period: a later
    # one that names no quarter itself is no surer (Intermex, Transcat).
    doubtful = False
    # Adjusted figures the release itself gives to the year: Saia says "in 2025
    # were $9.11", then prints 9.11 in a table that names no period.
    years: set[float | None] = set()

    for m in _EPS_ROW.finditer(text):
        label = m.group("label")
        # The qualifier can sit a word or two to the left of the label the
        # regex anchors on — "Non-GAAP diluted earnings per share" — so the
        # basis is read from the run-up, not from the label alone.
        lead = text[max(0, m.start() - 60):m.start()]
        if re.search(r"weighted|shares\s+used|midpoint|\brange\b|book\s+value", label, re.I):
            continue  # a share count, or an outlook's columns: not a result
        if _FORWARD.search(lead + label):
            continue  # guidance; parse_guidance reads that
        if _RANGE_AFTER.match(text, m.end()):
            continue  # "$1.15 to $1.30": an outlook table's range, never a result
        end = m.end()
        own = _own_clause(text[max(0, m.start() - 110):m.start()] + label)
        if _COMPARED_LABEL.search(own):
            continue  # last year's quarter, brought in to compare
        printed = m.group("amt")
        if _not_the_eps(lead, label, printed):
            continue
        if (_in_outlook(text, printed, end) or _CHANGED_BY.search(own)
                or _CHANGE_AFTER.match(text, end)):
            continue
        cells = _NEXT_CELLS.match(text, end)
        first = _BARE_CELLS.search(label)
        if first:
            # "... basic and diluted (0.05 ) $ (0.07 )": the first cell has no
            # dollar sign, and the regex anchored on the second.
            printed = first.group("v")
        elif cells and _older_year_first(text, m.start(), end):
            second = _CELL.match(text, end)
            printed, end = second.group("v"), second.end()
        elif not cells and _stale(_own_words(text[end:end + 90]), filed):
            continue  # "$0.07 in Q1 2024", in a release of 2025
        elif not cells and (
                _stale(own, filed, last=True)
                and not _RESPECTIVELY.match(text, end)):
            continue  # "In 3Q24, ... EPS was $0.04"
        elif not cells and filed and _LONGER.match(text, end):
            continue  # "$(0.35) for the full year 2024"
        elif not cells and filed and _STATED.search(label):
            # "in 2025 were $9.11". Only an adjusted figure is judged by the
            # period last named: the GAAP one is checked against the filing.
            item = _ITEM.split(text[max(0, m.start() - 110):m.start()])[-1] + label
            after = text[end:end + 110]
            if _YEAR_NEXT.match(after) and _year_spans(_own_words(after)):
                # "$5.06 for 2025": only "Third Quarter EPS were $2.42 in 2026" is a quarter's.
                item = item[-(len(label) + 30):]
            quarterly = _names_the_quarter(item, after)
            adjusted = _basis_of(label) == "non-gaap"
            before = text[max(0, m.start() - _SPAN_REACH):m.start()] if adjusted else ""
            if not quarterly and (doubtful and adjusted and not _quarter_last(before)
                                  or _whole_year(own, after, before)):
                if adjusted and _whole_year(own, after, ""):
                    years.add(_money(printed))
                # KBR's headline has the figure under "Third Quarter".
                if not (adjusted and _told_of_the_quarter(text, printed)):
                    doubtful = doubtful or adjusted
                    continue
        value = _money(printed)
        if value is not None and value > 0 and _is_loss(lead + label) and not _signed_row(text, m.end()):
            value = -value
        if value is None or not _MIN_EPS <= value <= _MAX_EPS:
            continue
        basis = _basis_of(label)
        diluted = bool(re.search(r"diluted", label, re.I))
        prior = found.get(basis)
        # First row of each basis wins, except that a diluted row supersedes a
        # basic one: the two sit next to each other and diluted is the figure
        # every comparison is made on.
        if prior is None or (diluted and not prior["diluted"]):
            found[basis] = {"basis": basis, "eps": value, "diluted": diluted,
                            "evidence": text[max(0, m.start() - 40):m.end() + 40].strip()[:400]}

    if "non-gaap" in found and found["non-gaap"]["eps"] in years:
        del found["non-gaap"]
    for sentence in sentences(text):
        if not _EPS_PHRASE.search(sentence):
            continue
        if _FORWARD.search(sentence) or not _REPORTED.search(sentence):
            continue
        # The basis qualifier nearest the per-share phrase, not anywhere in the
        # sentence: "The adjusted tax rate was 14.7 percent. Diluted EPS was
        # $2.03 on a GAAP basis" is a GAAP figure.
        eps_at = _EPS_PHRASE.search(sentence).start()
        window = sentence[max(0, eps_at - 40):eps_at + 120]
        basis = _basis_of(window)
        if basis in found:
            continue
        amounts = [m for m in re.finditer(_AMOUNT, sentence)
                   if not _COMPONENT.search(sentence[max(0, m.start() - 60):m.start()])
                   and not _MAGNITUDE.match(sentence[m.end():])]
        if len(amounts) != 1:
            continue  # "$0.90, compared with $0.77 a year ago" names two quarters
        value = _money(amounts[0].group(0))
        at = amounts[0].start()
        if (_COMPARED_LABEL.search(_own_clause(sentence[:at]))
                or (filed and _LONGER.match(sentence, amounts[0].end()))
                or _stale(_own_words(sentence[amounts[0].end():at + 100]), filed)
                or _stale(_own_clause(sentence[:at]), filed, last=True)):
            continue  # a year-ago figure is not this quarter's
        if (_CHANGED_BY.search(_own_clause(sentence[:at])) or _CHANGE_AFTER.match(sentence, amounts[0].end())
                or _in_outlook(sentence, amounts[0].group(0), amounts[0].end())
                or _not_the_eps(sentence[max(0, eps_at - 25):eps_at], sentence[eps_at:at], amounts[0].group(0))
                or (filed and not _names_the_quarter(_ITEM.split(sentence[:at])[-1], sentence[amounts[0].end():at + 110])
                    and (doubtful and basis == "non-gaap" and not _quarter_last(sentence[:at]) or _whole_year(
                        _own_clause(sentence[:at]), sentence[amounts[0].end():at + 110],
                        sentence[:at] if basis == "non-gaap" else "")))):
            continue
        if value is not None and value > 0 and _is_loss(sentence[max(0, min(eps_at, at) - 60):at]):
            value = -value
        if value is None or not _MIN_EPS <= value <= _MAX_EPS or (basis == "non-gaap" and value in years):
            continue
        found[basis] = {"basis": basis, "eps": value, "diluted": True,
                        "evidence": sentence[:400]}

    return [{k: v for k, v in row.items() if k != "diluted"} for row in found.values()]


# ── Ingest ───────────────────────────────────────────────────────────────────

#: Exhibits are found by the index page's Type column, not by filename.
#: ServiceNow's earnings release is `erq2fy26.htm`, with no "99" in it at all.
_MAX_RELEASES = 8


def release_text(cik: int, accession: str) -> str:  # pragma: no cover - network
    """The EX-99 exhibits of one 8-K, stripped to text; "" when any of them
    cannot be read. Callers keep what this returns for good, and a release
    whose EX-99.1 failed once was kept as its EX-99.2 alone."""
    import html as _html

    from src.ingest import sec
    from src.ingest.earnings_release import exhibit_hrefs

    folder = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}"
    try:
        index = sec.get_text(f"{folder}/{accession}-index.html")
    except Exception:  # noqa: BLE001 - a filing we cannot open is one we skip
        return ""
    out = ""
    for url in exhibit_hrefs(index)[:3]:
        try:
            raw = sec.get_text(url)
        except Exception:  # noqa: BLE001 - tried again on the next run
            return ""
        out += " " + re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", raw)))
    return out


def earnings_releases(cik: int, limit: int = _MAX_RELEASES) -> list[dict]:  # pragma: no cover - network
    """Recent 8-K filings reporting results, newest first."""
    from src.ingest import sec

    recent = sec.submissions(str(cik), max_age_hours=sec.SAME_RUN_HOURS).get("filings", {}).get("recent", {})
    forms = recent.get("form", [])
    items = recent.get("items", [""] * len(forms))
    out = []
    for i, form in enumerate(forms):
        if form != "8-K":
            continue
        # submissions.json carries the numeric item codes; the human-readable
        # name is what eightk_events stores, so accept either.
        item = items[i] or ""
        if "2.02" not in item and RESULTS_ITEM not in item:
            continue
        out.append({"accession": recent["accessionNumber"][i], "filed": recent["filingDate"][i]})
        if len(out) >= limit:
            break
    return out


def ingest_guidance(symbols: dict[str, int] | None = None, as_of: str | None = None,
                    data_dir: str | None = None,
                    releases: int = _MAX_RELEASES,
                    **filing_opts) -> int:  # pragma: no cover - network
    """EPS guidance from each company's recent earnings releases. `filing_opts`
    go to `ingest_filings` (dataset, reported, cache_dir)."""
    if symbols is None:
        from src.ingest.symbols import fetch_symbols

        symbols = {r["ticker"].upper(): int(r["cik"])
                   for r in fetch_symbols() if r.get("ticker") and r.get("cik")}
    filings: list[dict] = []
    skipped: list[str] = []
    for ticker, cik in sorted(symbols.items()):
        try:
            found = earnings_releases(cik, releases)
        except Exception:  # noqa: BLE001 - one company must not stop the run
            skipped.append(ticker)
            continue
        filings += [{"symbol": ticker, "cik": cik, **f} for f in found]
    if skipped:
        print(f"[eps-guidance] {len(skipped)} of {len(symbols)} companies skipped "
              f"(submissions unreadable): {', '.join(skipped[:20])}", flush=True)
    return ingest_filings(filings, as_of=as_of, data_dir=data_dir, companies=len(symbols),
                          **filing_opts)


def ingest_filings(filings: list[dict], *, as_of: str | None = None,
                   data_dir: str | None = None, dataset: str = "eps_guidance",
                   reported: bool = True, cache_dir=None,
                   companies: int | None = None) -> int:  # pragma: no cover - network
    """EPS guidance (and, with `reported`, the EPS reported) from specific 8-Ks:
    dicts of symbol, cik, accession and filed.

    `ingest_guidance` passes earnings releases. The Jev 8-K classifier passes
    catch-all filings it judged to carry guidance, with `reported=False`: an
    investor deck quoting past quarters is not where a quarter's result is
    reported, and eps_reported keys on the filing date. With `cache_dir` the
    exhibits are read through the bronze text cache the revenue-guidance
    parser keeps, so a filing both parsers read is fetched once.
    """
    import os
    import time
    from datetime import UTC, datetime
    from pathlib import Path

    import polars as pl

    as_of = as_of or datetime.now(UTC).date().isoformat()
    ts = datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="seconds")
    root = Path(data_dir or os.environ.get("DATA_DIR", "./data"))

    rows: list[dict] = []
    reported_rows: list[dict] = []
    guided: set[str] = set()
    for f in filings:
        ticker, cik = f["symbol"], int(f["cik"])
        if cache_dir is not None:
            from src.ingest.company_guidance import release_text as cached_text

            text = cached_text(cik, f["accession"], cache_dir)
        else:
            text = release_text(cik, f["accession"])
        if not text:
            continue
        # One fetch, both datasets: the outlook and what the quarter
        # actually earned are in the same exhibit.
        for g in parse_guidance(text):
            guided.add(ticker)
            rows.append({"symbol": ticker, "filed": str(f["filed"]), "accession": f["accession"],
                         **g, "ingested_at": ts})
        if reported:
            for r in parse_reported(text, str(f["filed"])):
                reported_rows.append({"symbol": ticker, "filed": str(f["filed"]),
                                      "accession": f["accession"], **r, "ingested_at": ts})

    out = root / "silver" / dataset / f"dt={as_of}"
    out.mkdir(parents=True, exist_ok=True)
    schema = {"symbol": pl.Utf8, "filed": pl.Utf8, "accession": pl.Utf8, "scope": pl.Utf8,
              "basis": pl.Utf8, "eps_low": pl.Float64, "eps_high": pl.Float64,
              "evidence": pl.Utf8, "ingested_at": pl.Utf8}
    # A part per run, never one data.parquet: the daily reporters' run, the
    # 8-K classifier and a rerun all write the day's partition, and each
    # rewrote the others' rows out of silver (company_guidance does the same).
    pl.DataFrame(rows, schema=schema).write_parquet(out / f"part-{time.time_ns()}.parquet")
    of = companies if companies is not None else len({f["symbol"] for f in filings})
    print(f"[{dataset.replace('_', '-')}] {len(rows)} figure(s) from {len(guided)} of {of} "
          f"companies; the rest guide revenue and margins, or nothing", flush=True)

    if reported:
        out_r = root / "silver" / "eps_reported" / f"dt={as_of}"
        out_r.mkdir(parents=True, exist_ok=True)
        schema_r = {"symbol": pl.Utf8, "filed": pl.Utf8, "accession": pl.Utf8,
                    "basis": pl.Utf8, "eps": pl.Float64, "evidence": pl.Utf8,
                    "ingested_at": pl.Utf8}
        pl.DataFrame(reported_rows, schema=schema_r).write_parquet(
            out_r / f"part-{time.time_ns()}.parquet")
        print(f"[reported] {len(reported_rows)} figure(s) as the companies reported them",
              flush=True)
    return len(rows)


if __name__ == "__main__":  # pragma: no cover - operator entry point
    import sys

    from src.ingest.symbols import fetch_symbols

    wanted = {s.upper() for s in sys.argv[1:]}
    all_syms = {r["ticker"].upper(): int(r["cik"])
                for r in fetch_symbols() if r.get("ticker") and r.get("cik")}
    picked = {k: v for k, v in all_syms.items() if not wanted or k in wanted}
    print(f"companies: {len(picked)}")
    print(f"rows -> silver: {ingest_guidance(picked)}")
