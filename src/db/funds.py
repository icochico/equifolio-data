"""Which tickers are funds, for queries that leave them out."""
from __future__ import annotations

#: SEC's fund list keeps a ticker after the fund gave it up: SPCX (now SpaceX,
#: once a SPAC ETF) and IA stood in it, so SpaceX was left out of the movers and
#: had no "why". A ticker whose company files under an operating industry code
#: is a company. Funds file under none, "0000", or a trust's 6221 / 6726.
FUND_TICKERS_SQL = (
    "(SELECT ticker FROM fund_tickers WHERE ticker NOT IN (SELECT symbol FROM company_profiles "
    "WHERE sic NOT IN ('', '0000', '6221', '6726')))")
