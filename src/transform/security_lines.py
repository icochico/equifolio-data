"""Which of an issuer's tickers is its common stock.

A CIK registers every security it lists: the common stock, other common
classes, preferred series, baby bonds, ETNs, warrants and units. They share
the issuer's filings, so a figure struck on the issuer's share count is right
for a common line only. Priced as itself, a preferred took the common's
share count: Soluna's 9% preferred SLNHP read $2.69bn (244.6M common shares
x $11.00) against $134M for the common SLNH; Bank of America's BACRP $1.4tn,
Bruker's BRKRP $74.5bn against BRKR's $10.3bn. And the peer lists, keeping
each issuer's largest market cap, listed the preferred in the common's place.

A line is common when the filing's own cover lists it as a class of common
stock (`class_shares`: Alphabet's GOOG and GOOGL, Brown-Forman's BF-A and
BF-B; the cover parser leaves out preferred, depositary shares and notes), or
when it is the issuer's main line: not a warrant, right or unit, a symbol
that reads as shares (not a preferred, note, right, unit or warrant by its
suffix), trading lately (a bar in `eod_bars`), then the one the most 13F
managers hold in the latest settled quarter (`snap_13f_holder_counts`), then
one without a class suffix, then the shorter. Any other line of a CIK with
more than one is not common, nor is a main line that does not read as shares
(an issuer listing only preferreds). A ticker that extends another of its CIK
by a warrant, right or unit suffix is not either, whatever its holders.

So the only line of an issuer that trades and reads as shares is always its
common stock: a renamed issuer's new ticker (TWOD beside TWO), a de-SPAC's
shares beside the old name's unit (ATLQ beside JABRU), an OTC foreign line
beside its unpriced ADR ticker (WILCF beside WILC). Trading was once read
from the stored market cap, which compute stops writing for a line classed
non-common, so a line once lost never came back.

The cost: a second class the cover does not list by ticker loses its market
cap (Kelly's KELYB, Astronics' ATROB); its main line keeps one.
"""
from __future__ import annotations

#: Tickers that extend another ticker of the same CIK by a warrant, right or
#: unit suffix (ONFO -> ONFOW, AACB -> AACBR, AACI -> AACIU). Share classes
#: (GOOG/GOOGL) do not match.
DERIVATIVE_LINES_SQL = (
    "SELECT DISTINCT a.symbol FROM company_profiles AS a "
    "INNER JOIN company_profiles AS b ON a.cik = b.cik "
    "WHERE a.cik > 0 AND a.symbol != b.symbol AND startsWith(a.symbol, b.symbol) "
    "AND match(substring(a.symbol, length(b.symbol) + 1), '^[-.]?(W|WS|WT|WW|R|RT|U|UN|Z|ZZ)$')"
)

#: Days, back from the newest bar on file, within which a line must have an
#: end-of-day bar to count as trading. Read from `eod_bars`, not from the
#: stored market cap: compute writes no cap for a line classed non-common, so
#: a cap-based test kept a line once lost out forever (Two Harbors' TWOD lost
#: to the old TWO). Only the bar's existence is read, never its price. Anchored
#: on the newest bar so a stalled price ingest leaves the ranking as it was. A
#: renamed issuer keeps its old ticker in the profiles: Equity Residential's
#: EQR beside VMRK, ISSC beside IA.
RECENT_DAYS = 7

#: Not shares: a preferred in the dash notation (JPM-PC, SNUS-PH), a warrant,
#: right or unit in the dash or dot notation (ABC-WT, ABC.WS, ABC.U), or a
#: fifth letter that NASDAQ and OTC symbology reserve for a convertible bond,
#: preferred, right, unit or warrant (AILLI, SLNHP, GOOGN, NCOOR, JABRU, CDTTW).
NOT_SHARES_RE = r"(-P[A-Z]?|[-.](W|WS|WT|U|UN|R|RT))$|^[A-Z]{4}[GHIMNOPRUW]$"

_PRICED = (
    "SELECT DISTINCT symbol FROM eod_bars "
    f"WHERE dt >= (SELECT max(dt) FROM eod_bars) - {RECENT_DAYS}"
)

#: 13F holders in the latest settled quarter: an old ticker's peak in an
#: earlier one (TWO's 235 in June, 2 in September) does not keep it main.
_HELD = (
    "SELECT symbol, n AS held FROM snap_13f_holder_counts "
    "WHERE period_end = (SELECT max(period_end) FROM snap_13f_holder_counts)"
)

#: (cik, symbol, cls, shares, rank): each listed ticker of a CIK, whether the
#: cover lists it as a common class (and it reads as shares: the parser read
#: JAB Acquisition's unit JABRU as its Class A shares), whether its symbol
#: reads as shares, and
#: how it ranks for the issuer's main line: not a warrant, right or unit of a
#: sibling ticker (a SPAC's warrants can have more 13F holders than its
#: shares: AERTW 17, AERT 4); read as shares (JABRU, a unit, had 38 holders
#: to ATLQ's 7); trading lately; the most 13F holders in the latest settled
#: quarter; listed on the cover; no class suffix; the shorter. A priced line
#: that reads as shares is therefore never displaced by an unpriced one.
_LINES = (
    "SELECT p.cik AS cik, p.symbol AS symbol, "
    f"NOT match(p.symbol, '{NOT_SHARES_RE}') AS shares, "
    "shares AND p.symbol IN (SELECT symbol FROM class_shares) AS cls, "
    f"(p.symbol NOT IN ({DERIVATIVE_LINES_SQL}), shares, p.symbol IN ({_PRICED}), "
    "h.held, cls, position(p.symbol, '-') = 0, -length(p.symbol), p.symbol) AS rank "
    "FROM (SELECT DISTINCT cik, symbol FROM company_profiles WHERE cik > 0 AND symbol != '') AS p "
    f"LEFT JOIN ({_HELD}) AS h ON h.symbol = p.symbol"
)

#: Tickers of a multi-line CIK that are neither a cover-listed common class nor
#: the issuer's main line, and those that do not read as shares even as the
#: main line (an issuer listing only preferreds: SNUS-PH, SNUS-PI).
SECONDARY_LINES_SQL = (
    "SELECT symbol FROM ("
    "SELECT symbol, cls, shares, count() OVER w AS lines, argMax(symbol, rank) OVER w AS main "
    f"FROM ({_LINES}) WINDOW w AS (PARTITION BY cik)"
    ") WHERE lines > 1 AND NOT cls AND (symbol != main OR NOT shares)"
)

#: Every ticker that is not its issuer's common stock, and so has no market
#: value, no multiple and no place in a peer list or a screen.
NON_COMMON_SQL = f"{DERIVATIVE_LINES_SQL} UNION DISTINCT {SECONDARY_LINES_SQL}"
