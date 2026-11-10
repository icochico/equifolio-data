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
when it is the issuer's main line: not a warrant, right or unit, priced
lately, then the one the most 13F managers hold over the settled quarters
(`snap_13f_holder_counts`), then one without a class suffix, then the
shorter. Any other line of a CIK with more than one is not common. A ticker
that extends another of its CIK by a warrant, right or unit suffix is not
either, whatever its holders.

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
    "AND match(substring(a.symbol, length(b.symbol) + 1), '^(W|WS|WW|R|RT|U|UN|Z|ZZ)$')"
)

#: Days within which a line's market cap must have been computed for it to
#: count as trading. A renamed issuer keeps its old ticker in the profiles:
#: Equity Residential's EQR beside VMRK, ISSC beside IA.
RECENT_DAYS = 30

#: (cik, symbol, cls, rank): each listed ticker of a CIK, whether the cover
#: lists it as a common class, and how it ranks for the issuer's main line:
#: not a warrant, right or unit (a SPAC's warrants can have more 13F holders
#: than its shares: AERTW 17, AERT 4); priced lately; not a preferred series
#: in the dash notation (JPM-PC); the most 13F holders in a settled quarter;
#: listed on the cover; no class suffix; the shorter.
_LINES = (
    "SELECT p.cik AS cik, p.symbol AS symbol, "
    "p.symbol IN (SELECT symbol FROM class_shares) AS cls, "
    f"(p.symbol NOT IN ({DERIVATIVE_LINES_SQL}), "
    f"p.symbol IN (SELECT symbol FROM snap_market_cap WHERE last_dt >= today() - {RECENT_DAYS}), "
    "NOT match(p.symbol, '-P[A-Z]?$'), h.held, cls, position(p.symbol, '-') = 0, "
    "-length(p.symbol), p.symbol) AS rank "
    "FROM (SELECT DISTINCT cik, symbol FROM company_profiles WHERE cik > 0 AND symbol != '') AS p "
    "LEFT JOIN (SELECT symbol, max(n) AS held FROM snap_13f_holder_counts GROUP BY symbol) AS h "
    "ON h.symbol = p.symbol"
)

#: Tickers of a multi-line CIK that are neither a cover-listed common class nor
#: the issuer's main line.
SECONDARY_LINES_SQL = (
    "SELECT symbol FROM ("
    "SELECT symbol, cls, count() OVER w AS lines, argMax(symbol, rank) OVER w AS main "
    f"FROM ({_LINES}) WINDOW w AS (PARTITION BY cik)"
    ") WHERE lines > 1 AND NOT cls AND symbol != main"
)

#: Every ticker that is not its issuer's common stock, and so has no market
#: value, no multiple and no place in a peer list or a screen.
NON_COMMON_SQL = f"{DERIVATIVE_LINES_SQL} UNION DISTINCT {SECONDARY_LINES_SQL}"
