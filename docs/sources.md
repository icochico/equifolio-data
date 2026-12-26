# Data sources — ToS / redistribution log

Before adding a source, record its terms here. **Do not redistribute** data from
sources whose ToS forbid it (e.g. Yahoo Finance) in the paid product.

| Source | Datasets | Redistribution | Rate limit | Notes |
|---|---|---|---|---|
| SEC EDGAR | 10-K/Q, 8-K, DEF 14A, S-1, 13F, Form 4, 13D/G, XBRL companyfacts | Public domain | 10 req/s, descriptive User-Agent required | The foundation |
| SEC fails-to-deliver (CNS) | CUSIP↔ticker map, fails balances | Public domain | semi-monthly ZIPs | The only free authoritative CUSIP↔ticker join. Resolves 77% of held 13F CUSIPs against name-matching's 24%. |
| SEC Form 8-K (via daily index) | Material events | Public domain | ~200 filings/day | The events a company must announce, in the SEC's own wording. The filings-derived answer to a news feed. |
| SEC Form 3/4/5 data sets | Insider transactions (Section 16) | Public domain | quarterly ZIPs (~14 MB) | Names the issuer's ticker directly — no identifier resolution needed. 273k transactions, 5,108 symbols. |
| SEC Form N-PORT data sets | Fund portfolio holdings (ETFs and mutual funds) | Public domain | quarterly ZIPs (~440 MB) | Every registered fund's whole portfolio. 1.16M equity holdings over 9,536 funds. |
| SEC company_tickers_mf.json | Fund share class → series id | Public domain | on demand | Makes N-PORT addressable by ticker, and half the symbol master. |
| SEC company_tickers.json | Ticker → CIK for operating companies | Public domain | on demand | The other half. Retires Alpha Vantage's listing feed, which permits no resale. |
| SEC Form 13F data sets | Whole-universe institutional holdings; **quarter-end price marks** | Public domain | quarterly ZIPs (~95 MB) | Every 13F-HR in a filing window. 9,247 filers vs the daily-index crawl's 342. Value÷shares also yields the closing price — see below. |
| FINRA | Consolidated equity short interest (exchange-listed + OTC) | ❌ **non-commercial only** | API, 5,000 rows/page | Free to obtain, not to resell — see below. Attribution required. |
| govinfo (GPO), Federal Register | Bill status and text, rules, proclamations, executive orders (`policy_events`) | Public domain | bulk files and open API, daily | Official record of each measure's stage. The readings stored beside it are our own model output. |
| Caldara and Iacoviello, GPR index | Geopolitical risk by country (`country_risk`) | ⚠️ free to download, cite the authors; resale terms not stated | one monthly file | Credit: Caldara, Dario, and Matteo Iacoviello (2022), "Measuring Geopolitical Risk," American Economic Review 112(4). Shown as context; no number depends on it. |
| Wikidata, Wikimedia Commons | Photos of companies' officers (`officer_photos`) | ✅ free licenses only, with credit | one query a tie, ~100 calls a week | Wikidata is CC0; each photo keeps its own license (CC BY, CC BY-SA, CC0 or public domain) and author, served with it. |
| Stooq | EOD OHLCV (US equities/ETFs) | ⚠️ verify terms | polite | Symbol universe from a static list first |
| ECB | FX reference rates | Free | daily | Daily fix |
| Crypto exchanges (CCXT) | OHLCV | per-exchange | per-exchange | Binance/Coinbase/Kraken |
| IEX (HIST) | Daily bars built from IEX's TOPS feed (`eod_bars_iex`) | ✅ with attribution | one ~10 GB file per session | IEX-only trades, last 12 months. Credit: "Data provided for free by IEX. By accessing or using IEX Historical Data, you agree to the IEX Historical Data Terms of Use." |
| TypeSafe Jev (model, not data) | 8-K classifications (`eightk_classifications`), dilution feed | ✅ **on condition** | 80 req/s | Master Customer Agreement (23 Sep 2026): output assigned to us (§4.2); no distillation, imitation or competing models (§2.3(b)); we answer for customers' use. So customers get the rows with a no-model-training condition (`licensing.USE_RESTRICTED`, docs/api.md). Open: whether stored output may be kept after the agreement ends is not stated; get it in writing before this is a paid line. |
| Yahoo Finance | EOD OHLCV (current `eod_bars` source) | ❌ **internal use only** | polite | Gated at the API — see below |
| Clerk of the House, financial disclosures | Members' trades and yearly holdings (`official_*`) | ❌ **no commercial use** (5 U.S.C. §13107(c), news media excepted) | one yearly index, daily | PDFs. Filers of paper scans are left out. |
| Office of Government Ethics, forms 278 and 278-T | The President's trades and yearly holdings (`official_*`) | ❌ **no commercial use** (same law) | daily | Partly scans, read with Tesseract; a line not read with certainty is dropped and counted. |
| Wikimedia Commons, Wikipedia page views | Photos and popularity order of Top Investors (`investor_people`) | ✅ with each photo's credit | weekly | The Senate's disclosure site refuses automated reading, so senators are not covered. |

## Not usable for the paid product (redistribution prohibited)
- **FINRA equity short interest** — free and keyless, but the Equity Data terms
  permit redistribution for "non-commercial personal or professional use" only,
  forbid charging an end user any fee for it, and require FINRA be named as the
  owner and source. Ingested and gated: `GET /v1/short-interest/{symbol}` returns
  403 on `free`/`pro` and serves `internal`. A resellable substitute would have
  to be licensed from an exchange.
- **Yahoo Finance** — EOD prices, forward estimates, analyst targets, sentiment. The
  dashboard uses these directly; this platform must not resell them. Forward data
  waits for a licensed estimates feed.

## The price we can actually sell

No free source licenses US equity EOD for redistribution, and that looked like a
hard floor: every valuation metric needs a price. It is not, because **13F
filings already contain one.** Each holding reports a market value and a share
count for the same quarter-end, so `value / shares` is that filer's own
arithmetic on the closing price, and the median across thousands of filers
recovers it — median error 0.0000%, p95 0.0026% over 8,200 validated
symbol-quarters. Public domain, therefore redistributable.

`transform/price_marks.py` derives them into the `price_marks` table (41,502
marks, 8,746 symbols, 24 dates) from two filing families — 13F for fiscal quarter
ends and N-PORT for the months between, since funds report monthly and `METRIC_PRICE_SOURCE` — default
`price_marks` — points the metric engine at them, which is what makes market
cap, P/E, EV/EBITDA and the rest of Tier 2 sellable rather than internal.

Two properties to keep in mind:

- **Periodic, not daily.** Quarter ends from 13F, month ends from N-PORT. Enough
  for valuation ratios, which are fundamentals-paced. Not enough for moving
  averages, RSI or a price chart — those metrics yield NULL under this source and
  are dropped, which is the honest outcome.
- **As traded, never split-adjusted.** A vendor's `close` is adjusted backwards
  through later splits; Amazon's 2021 quarter-end reads $166 adjusted and $3,334
  as it traded. Pairing an adjusted price with an as-reported share count gives a
  P/E nobody could have observed.

Setting `METRIC_PRICE_SOURCE=eod_bars` restores daily granularity and the price
analytics family, and makes everything computed from it internal-use only.

## The price-feed licence gate

**This is enforced in code, not by memory.** `ingest/eod.py` records
`redistributable` + `license` per provider; `api/licensing.py` reads that same
registry at serving time. `GET /v1/eod` filters to licensed sources **in SQL**,
so an unlicensed row never leaves ClickHouse, and reports what it withheld in a
`license` block rather than returning a silently short series. Price-*derived*
metrics (findata's `daily` grid: P/E, market cap, EV/EBITDA) are refused with a
403 on customer plans while the configured feed is internal-use-only — a derived
value does not launder its input's licence.

Entitlement rides on the **plan**: `free` and `pro` are customers and are
filtered; `internal` is first-party (our own dashboard) and is not. Mint one with
`findata create-api-key --plan internal --email ops@…`. Never issue an internal
key to a customer.

### What the exchanges actually require

US equity data at least one full trading day old needs **no exchange licence and
no SIP entitlement** — Monday's closes become historical at Tuesday's opening
bell. Every restriction we are under for EOD is therefore a *vendor contract*,
not a regulatory one, which is why a redistributable feed is cheap and available
rather than a compliance project.

### Signing a feed

1. Write two pure functions — `fetch_raw(symbol, date, full_history) -> str` and
   `parse(raw, symbol) -> list[dict]` matching `_schema()`.
2. `register_provider(EodProvider(name, redistributable=True, license="<the
   agreement that grants it>", …))`. A redistribution claim without a named
   licence is refused at registration.
3. Set `EOD_PROVIDER=<name>` and backfill.

Nothing else changes: the gate opens for that source automatically. Candidates
whose published terms permit external redistribution (verified Sep 2026, both
needing an account to confirm wire formats): **Databento `EQUS.SUMMARY`**
(consolidated closes across all NMS venues, "most datasets can be redistributed
internally or externally after 24 hours", usage-priced) and **Finazon US Equities
Basic** ($19/mo, "no agreement required", licence-free commercial use).
