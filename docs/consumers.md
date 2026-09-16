# Consumers

## stock-comparison-api (first customer)

Migrates these off Yahoo/FMP onto this platform once the endpoints exist:

| Need | This platform serves | Endpoint | Status |
|---|---|---|---|
| Standardized statements | financials_std | /v1/statements/{symbol} | **live — first source** |
| Derived ratios | metric_values | /v1/metrics/{symbol}?period= | **live — first source** |
| Sector / industry / exchange | company_profiles | /v1/profile/{symbol} | **live — first source** |
| Analyst placements | analyst_placements | /v1/research/{symbol} | **live — first source** |
| Tradable universe / listings | company_profiles + fund_tickers | /v1/symbols | **live — 15,510 stocks & ETFs, resellable** |
| Material events (8-K) | eightk_events | /v1/events/{symbol} | **live — a substitute for news, resellable** |
| Company description, CEO, headcount, HQ | company_narrative + company_profiles | /v1/profile/{symbol} | **live — from 10-K, Form 4 and submissions** |
| Insider transactions | insider_transactions | /v1/insider-transactions/{symbol} | **live — 5,108 symbols, resellable** |
| ETF / fund holdings | etf_holdings | /v1/etf-holdings/{symbol} | **live — 9,536 funds, resellable** |
| Which funds hold a stock | etf_holdings | /v1/etf-exposure/{symbol} | **live — first source** |
| Institutional holdings | institutional_holdings | /v1/holders/{symbol} | live — 14,624 symbols, 9,247 filers |
| Institutional ownership % | metric_values | /v1/metrics/{symbol}?metric=institutional_ownership_pct | **live — could replace Nasdaq** |
| Valuation multiples (P/E, P/B, P/S, EV/EBITDA) | metric_values (quarterly grid) | /v1/metrics/{symbol}?period=quarterly | **live — 13F-derived prices, resellable** |
| Quarter-end price marks | price_marks | /v1/price-marks/{symbol} | **live — 8,612 symbols, public domain** |
| Daily EOD prices | eod_bars | /v1/eod/{symbol} | blocked — Yahoo-sourced, internal keys only |
| Shares outstanding / EPS | financials_std | /v1/statements/{symbol}?statement=dei | available, not yet consumed |
| Short interest | short_interest | /v1/short-interest/{symbol} | **live — 28,436 symbols, internal keys only** |
| Dividends / splits | corporate_actions | — | table exists, ingest not built |

The consumer treats every one of these as *preferred, never required*: a
findata read that fails, is unconfigured, or has no rows falls back to the
vendor path silently (and logs). For ratios the fallback is field-level — the
vendor fills the valuation columns findata cannot compute.

Keeps sourcing **externally** (this platform can't legally serve them from free
data): forward estimates, analyst price targets, live quotes, general news and
social sentiment, and option chains. Note what has left this list since it was
written — peers, ETF holdings, the symbol universe and the company profile all
turned out to be in a filing.
