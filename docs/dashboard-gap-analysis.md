# What the dashboard needs, and what findata can serve

Measured 2026-08-14 against a live ClickHouse and the running
`stock-comparison-api`. The goal is not to replace every third party — it is for
findata to be the **best available source for everything it can legitimately
serve**, and to close the cheap gaps.

## What findata holds today

| Table | Rows | Symbols | Note |
|---|---|---|---|
| `financials_std` | 5.86M | **6,846** | SEC XBRL, standardised |
| `metric_values` | 5.11M | 5,095 | computed metrics |
| `scores_wide` | 183K | 4,987 | derived scores |
| `insider_transactions` | 1,017 | 446 | Form 4 |
| `analyst_placements` | 239 | 46 | see analyst-placements.md |
| `institutional_holdings` | 1,643 | **1** | effectively unpopulated |
| `prices`, `eod_bars` | **0** | **0** | see below |
| `fundamentals`, `shares_outstanding`, `short_interest`, `corporate_actions` | **0** | **0** | empty |

## The price gap is a licensing decision, not a build task

`prices` and `eod_bars` are empty, and the consequence is larger than the tables
suggest: **`pe_ratio`, `market_cap`, `price_to_sales` and `ev_to_ebitda` have
zero rows for every symbol**, because they are computed from prices.
Fundamentals-only metrics are healthy (`current_ratio` 4,399 symbols,
`net_margin` 4,912).

The ingest is already written and provider-agnostic (`src/ingest/eod.py`). What
is missing is a configured provider: there is no `TIINGO_API_KEY`, and Stooq now
answers with a JS challenge. `eod.py` states the real constraint — *no free
source licenses US equity EOD for redistribution* — so free adapters are
`redistributable=False`. The dashboard's own 370K Yahoo bars cannot be poured in
to fix this, for the same reason.

**This is the single highest-leverage decision available**, and it is a
commercial one: it unblocks EOD history, moving averages, and every valuation
metric at once.

## Where findata is already the better source

**Financial statements.** findata covers **6,846 symbols**. The dashboard's own
tables hold 66 (income), 122 (balance), 127 (cash flow) — it falls back to
per-symbol EDGAR/FMP calls for everything else. This is not incremental; it is
the difference between a feature that works for a handful of names and one that
works for the market.

**Data the dashboard does not have at all.** `insider_transactions` now covers
**5,108 symbols and 273k transactions** (Sept 2026), from the SEC's quarterly
Form 3/4/5 data sets — the daily-index crawl it replaced had reached 90. The
dashboard still has no insider panel, which is now the gap rather than the data.

Two source-quality traps handled on the way in: issuers with no listed security
file Section 16 too and put "NONE" in the ticker field (1,556 rows), and one
filer entered a position's whole value in the price-per-share box — $24,035,774
for a stock trading at $0.24 — which outweighed every other company in the
net-insider-value ranking by six orders of magnitude.

**Data that is already served but not obviously.** The empty
`shares_outstanding` table is a red herring: the data lives in `financials_std`
and `GET /v1/statements/{symbol}` already returns it. Nothing needs building —
only knowing which `statement` value to ask for:

| Field | Symbols | Ask for |
|---|---|---|
| `eps_basic` / `eps_diluted` | 5,828 / 5,774 | `statement=income` |
| `shares_diluted` | 5,806 | `statement=income` |
| `shares_outstanding` | 5,987 | `statement=dei` |

`dei` is the discoverability problem here — it is the XBRL entity-information
section, and nobody guesses it. Worth surfacing in `/catalog`.

## Cheap gaps, closed or worth closing

**Company profile — done.** The dashboard buys sector/industry from a third
party. EDGAR gives it away: `data.sec.gov/submissions/CIK##########.json`
carries `sic`, `sicDescription`, `exchanges` and `fiscalYearEnd` for every
filer, free and keyless, and findata already has the CIK list. Added as
`company_profiles` + `GET /v1/profile/{symbol}`.

SIC is coarser than a vendor's GICS sector and it is self-reported — which is
also its virtue: it is auditable and never disagrees with the filings the rest
of the pipeline is built from. Computers and software are promoted out of
"Manufacturing"/"Services" into Technology, since a mostly-tech universe is
otherwise unusable. An unmapped code stays `Unknown`; a wrong sector silently
corrupts every sector aggregate, an absent one does not.

**Institutional holdings — done (Sep 2026).** The table held one symbol, and the
cause was not scale: 13F identifies securities by CUSIP, the CUSIP→ticker map was
bootstrapped from the holdings' own issuer names, so the first ingest of every
filing wrote `symbol = ""`. Because the serving table sorts on
`(symbol, period_end, holder_cik)`, blank symbols collapsed each filer-quarter to
a single row — 177k silver rows served 2,831.

Three fixes: SEC's fails-to-deliver files now supply an authoritative CUSIP↔ticker
map (`ingest/ftd.py`, 20,344 entries, 77% of held CUSIPs vs name-matching's 24%);
`backfill:ownership-symbols` re-stamps already-ingested silver; and repeated
info-table lines are summed rather than left for the merge to discard. Name
matching survives only as a fallback — it was also *wrong* 42% of the time,
handing 339 iShares ETFs Suncor's ticker because a fund family files every
product under one issuer name.

A fourth fix followed, because the first three exposed the real limit: the
per-filer crawl had reached **342 of ~9,200 managers**, without Vanguard,
BlackRock or State Street. Ownership computed from that sample put Apple at 4.0%
against a true 63.8%. `ingest/thirteenf_bulk.py` reads the SEC's quarterly bulk
windows instead — every 13F-HR in a three-month filing window, one ZIP.

**Now: 9.2M rows, 14,624 symbols, 9,247 filers, 79 quarters.** Apple's top
holders are BlackRock, Vanguard, State Street, Geode and FMR, and
`institutional_ownership_pct` reads 63.8% (AAPL), 71.7% (MSFT), 73.9% (KO),
41.7% (TSLA — correctly lower, given insider ownership).

Two scale problems came with it, both now fixed: `institutional_closed_positions`
built a (symbol × holder × quarter) grid, ~10 billion rows at this size, and died
on the memory limit — it now detects gaps in each holder's own quarter sequence.
And every ownership metric was reading the newest quarter present, which is
always a thin slice of early filers; they now skip any quarter whose filer
coverage is under half that symbol's best-covered quarter.

**Short interest — moderate.** FINRA publishes bi-monthly files free. The table
is already defined; only the ingest is missing. The dashboard currently has 678
symbols from FINRA/Nasdaq.

## Leave with third parties

Live and intraday quotes, news, social sentiment, ETF holdings, analyst price
targets and forward estimates. These are not derivable from filings, and a
filings-derived platform should not pretend otherwise.

## Recommended order

1. Wire statements into the dashboard (client is built and tested).
2. Decide the EOD price provider — the gate on everything valuation-shaped.
3. Serve `shares_outstanding` and EPS from `financials_std` (query-only).
4. Run the 13F job at universe scale.
5. Short-interest ingest from FINRA.
