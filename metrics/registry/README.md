# Metric registry

Source of truth for every metric the platform computes. One entry per metric.
The compute engine reads these files, builds a dependency DAG (metric → facts /
other metrics), and materialises `metric_values` (and the hot-core `metrics`
table). Fixing a definition = editing YAML + re-running from silver; never
hand-edit gold.

## Files

- `facts.yaml` — **base standardized line items** and their us-gaap tag mappings
  (with fallbacks). These are the `financials_std` fields and double as the seed
  of `transform/gaap_map.yaml`. Everything else is derived from these.
- `income_statement.yaml`, `cash_flow.yaml`, `balance_sheet.yaml`,
  `profitability.yaml`, `efficiency.yaml`, `growth.yaml`,
  `capital_allocation.yaml`, `quality.yaml` — **Tier 1** derived metrics
  (EDGAR/XBRL only).
- `valuation.yaml` — **Tier 2** metrics (also need market price).

Tier 3 (forward P/E, SaaS unit economics, recurring/organic revenue) is **not**
in this registry — no free filings source. See `plan.md`.

## Fact entry schema (`facts.yaml`)

```yaml
- id: revenue                 # snake_case, unique
  name: Revenue
  statement: income           # income | balance | cashflow | dei
  unit: currency
  # us-gaap tags, tried in order; first present wins. Tag drift is the norm.
  xbrl: [RevenueFromContractWithCustomerExcludingAssessedTax, Revenues, SalesRevenueNet]
  sign: as_reported           # as_reported | abs  (abs for outflows reported positive)
  notes: ""
```

## Metric entry schema (all other files)

```yaml
- id: gross_margin
  name: Gross Margin
  category: income_statement
  tier: 1                     # 1 = filings only; 2 = also needs market price
  needs_price: false
  unit: percent               # currency | ratio | percent | per_share | days | x | score
  period_types: [quarterly, annual, ttm]
  ttm_default: true           # flow metrics default to trailing-twelve-months
  definition: "Gross profit as a share of revenue."
  formula: "gross_profit / revenue"
  inputs:                     # DAG edges: each is a fact: or metric: ref
    - metric: gross_profit
    - fact: revenue
  pit: "As-of the filing that reported the period; TTM = last 4 quarters with filed <= as_of."
  edge_cases: "Null when revenue <= 0. Financials/banks report no COGS -> gross_* null."
  difficulty: low
```

## Input kinds

Each `inputs:` entry is one of:
- `{fact: id}` — a base standardized line item from `facts.yaml`.
- `{metric: id}` — another metric in this registry (DAG edge).
- `{price: close}` — the daily EOD price (Tier-2 only).
- `{source: dataset}` — a gold dataset that isn't XBRL facts, one of
  `institutional_holdings` (13F), `insider_transactions` (Form 4),
  `activist_positions` (13D/13G), `corporate_actions`. Metrics built on these are
  aggregations/windows over that table, documented per entry.

## Files (ownership / composites)

- `institutional.yaml` — 13F-derived (Tier 1; some need price). ⚠️ **13F is filed
  up to 45 days after quarter-end — always key on `filed`, never `period_end`,
  or every screen leaks the future.**
- `insider.yaml` — Form 4-derived (Tier 1). Form 4 carries transaction price; ~2
  business-day filing lag.
- `activist.yaml` — 13D/13G-derived (Tier 1).
- `stability.yaml` — dispersion/consistency of historical fundamentals (Tier 1;
  needs a multi-year window).
- `scores.yaml` — **opinionated composite scores.** These are OUR weighted blends
  of other metrics, versioned here and served labeled as scores (not filings
  facts). Weights are explicit so they can be tuned and audited.

## Conventions

- **Flows** (revenue, net income, OCF, …) default to **TTM** = sum of the last 4
  reported quarters as-of the filing date. Annual/quarterly variants also exposed.
- **Stocks/balances** (assets, equity, cash, debt, …) are the as-of period-end value.
- **Averages** (ROE/ROA/turnover denominators) use `(begin + end) / 2` over the
  TTM window unless noted.
- **Point-in-time:** every input is taken as-of its `filed` date; restatements are
  superseded by the later-filed value (ClickHouse `ReplacingMergeTree`). Screens
  and CAGRs must only use data with `filed <= as_of` — no look-ahead.
- **Units:** `percent` = 0–100 (×100 applied at serialization), `ratio`/`x` = raw
  multiple, `per_share`/`currency` in reporting currency.
- **Tier-2** metrics join the latest fundamentals with `filed <= price_date` to a
  daily price; they are computed on the daily price grid.
