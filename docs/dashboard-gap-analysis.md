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

**Data the dashboard does not have at all.** `insider_transactions` covers 446
symbols; the dashboard has no insider data of any kind.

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

**Institutional holdings — low effort.** `thirteenf.py` exists and works; the
table holds one symbol because the job has not been run at scale.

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
