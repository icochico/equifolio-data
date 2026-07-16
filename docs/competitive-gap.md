# Tiingo vs. us: coverage & gaps from free/redistributable sources

Question: what does Tiingo sell, how much of it can we serve from free sources we
may legally redistribute, and what's genuinely missing?

## Tiingo's product surface

| Pillar | What it is | Underlying source |
|---|---|---|
| **EOD prices** | ~80k+ tickers (incl. delisted), 30+ yrs, adjusted OHLCV + dividends/splits | exchange/SIP licensed |
| **IEX intraday** | near-real-time last price + intraday bars | IEX exchange |
| **Fundamentals** (paid add-on) | statements + daily valuation metrics + definitions, ~10+ yrs | SEC filings |
| **News** | curated, entity-tagged financial news | licensed/partners |
| **Crypto** | OHLCV + top-of-book, many exchanges | exchange APIs |
| **Forex** | spot + intraday | bank quotes |

## Our coverage from free + redistributable sources

Numbers are from the metric registry (`metrics/registry/`): **121 entries = 33
standardized facts + 88 derived metrics + 8 scores.**

| Tiingo pillar | Us | Notes |
|---|---|---|
| Fundamentals — statements | ✅ **have** | SEC/EDGAR companyfacts → 33 standardized fields, PIT-correct restatement handling. Public domain. Their fundamentals are a *paid add-on*; ours are the core. |
| Fundamentals — metrics (Tier 1) | ✅ **have** | **77 of 88 metrics need no price** — profitability, growth, quality, efficiency, balance-sheet, cash-flow. All free + redistributable. |
| Fundamentals — scores | ✅ **have** | **All 8 scores are price-free** (financial_health, profitability, growth, quality, moat, risk, capital_allocation, compounder). Redistributable. |
| Valuation metrics (Tier 2) | ⚠️ **blocked on price** | **11 metrics** need a close price: market_cap, enterprise_value, pe_ratio, price_to_book, price_to_sales, ev_ebitda, ev_revenue, price_to_fcf, fcf_yield, dividend_yield, altman_z_score. Formulas are written; they light up the moment a price feed lands. |
| EOD prices | ❌ **licensed input** | Adapter layer built (`ingest/eod.py`), but no *free* source may be redistributed. Requires a paid exchange/vendor license (Polygon/Databento/EODHD/Nasdaq Basic). |
| Price-derived analytics | ❌ **not even in registry** | returns (1D/1M/1Y/YTD), total return, realized volatility, beta, 52-wk high/low, 50/200-DMA, RSI, max drawdown, avg $-volume/liquidity. We have zero of these — no price series to compute them from. |
| Crypto OHLCV | 🟡 **designed, unbuilt** | `crypto_ohlcv` table + ccxt plan exist; exchange data is free + redistributable. Buildable now. |
| Forex | 🟡 **designed, unbuilt** | `fx_rates` table exists; **ECB daily reference rates are public domain** (redistributable). Intraday bank quotes are not free. |
| IEX intraday / real-time | ❌ **gap** | No free redistributable intraday since IEX Cloud shut down (2024). Likely out of scope for a fundamentals+ownership product. |
| News | ❌ **gap** | No free redistributable news feed. Possible substitute: an **8-K / filing-event stream from EDGAR** (public domain) as "material events," not general news. |

## What Tiingo does NOT have (our edge)

Sourced from EDGAR ownership filings — all public domain, all redistributable,
and absent from Tiingo entirely:

- **Institutional** (13F): 7 metrics (new/closed positions, concentration, smart-money).
- **Insider** (Form 4): 6 metrics (buy/sell pressure, insider-confidence score).
- **Activist** (13D/G): 3 metrics.

This is a genuine differentiator, not a parity play.

## Bottom line — what we're missing

1. **One structural gap: the price series.** It is the single licensed input. It
   (a) activates the 11 dormant valuation metrics and (b) unlocks an entire
   price-analytics category we don't yet model at all. Everything else on the
   fundamentals side is already free and redistributable — and deeper than
   Tiingo's, because of PIT handling, 88 metrics, 8 scores, and ownership.
2. **Two free wins already designed:** crypto OHLCV (ccxt) and FX (ECB) —
   redistributable, tables exist, ingesters not yet built.
3. **Two probable punts:** real-time/intraday (no free redistributable source)
   and general news (substitute an EDGAR 8-K event stream if we want the slot).

### Priority ordering
1. License a redistributable **EOD price feed** → unlocks 11 metrics + enables the
   missing price-analytics category (new registry work).
2. Build **crypto** + **FX (ECB)** ingesters → free breadth Tiingo charges for.
3. Add **price-derived analytics** metrics once (1) exists.
4. (Optional) **EDGAR 8-K event stream** as the "news" slot.
