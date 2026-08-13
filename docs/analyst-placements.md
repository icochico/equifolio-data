# Analyst Leader Placements — source plan

Dataset: for each company, the market categories in which leading analyst firms
(Gartner, Forrester, Omdia, IDC, ISG, KuppingerCole) named it a **Leader**, by
year. Consumed by `stock-comparison-api` to render a "Research" tab showing
whether a company is becoming more or less of a market leader over time.

## Why this is a scraper problem, not an API problem

None of the six firms exposes a public API — the reports *are* the subscription
product, and Gartner restricts reuse of Magic Quadrant content and marks. Two
fallbacks were tested and rejected:

- **Financial news feeds**: 0 hits for placement language across ~1,200 articles
  covering 5 large enterprise vendors (NOW, CRM, MSFT, PANW, CRWD) over 30 days.
  These announcements go out on PR wires and vendor sites, not stock-news feeds.
- **LLM recall** ("which categories did X lead in 2023?"): unacceptable
  fabrication risk for a dataset whose whole purpose is exact counts.

What *is* public: vendors publicise these placements themselves — being named a
Leader is a marketing event. The data exists as unstructured text on vendor
sites, press releases and syndicated copies. So this is an **extraction**
pipeline: fetch real documents, extract structured rows from them, keep a
citation for every row.

## Prototype results (measured, 2026-08-05)

Run against live sources before writing this plan.

**Vendor "analyst recognition" hub pages are the highest-yield source.** One
fetch of CrowdStrike's industry-validation page yielded **54 structured rows
spanning 2022–2026**, each with firm, category, year and tier. That single page
covers five years of history — which removes the historical-backfill problem
that would otherwise sink this dataset.

Extraction quality was good, including on the part that matters most: it
correctly distinguished **non-Leader tiers** that must not be counted —
Gartner *Visionary* (SIEM 2025), Forrester *Strong Performer* (Unified VM 2025),
IDC *Major Player* (SIEM 2024).

Filtering that page to the six in-scope firms and Leader-tier only gives a
directly plottable series:

| Year | Leader categories |
|---|---|
| 2023 | 2 |
| 2024 | 7 |
| 2025 | 6 |
| 2026 | 4 (partial year) |

**Not every vendor hub is reachable.** servicenow.com returns **HTTP 403
site-wide** (bot protection) — both the index and individual report pages. The
fallback works: search-result snippets and syndicated copies (Yahoo Finance,
Seeking Alpha, PR wires, partner blogs) carried the same placements in readable
form. So the fetch layer needs several source types per company, not one.

### Consequences for the design

1. **Firm filtering is mandatory.** Hub pages mix in out-of-scope evaluators —
   Frost & Sullivan, GigaOm, AV-Test, SE Labs, AV-Comparatives, MITRE. Keep an
   explicit allow-list; store the rest but exclude from counts.
2. **Gartner Peer Insights "Customers' Choice" must be excluded.** It is a
   review-based award, not a Magic Quadrant. The CrowdStrike page carried five
   of them; counting them would inflate the number badly.
3. **Category normalisation is the real engineering.** Observed on one page:
   - `Magic Quadrant—Endpoint Protection Platforms` vs `Endpoint Protection Platforms`
   - `Managed Detection and Response Services Wave` vs `Managed Detection and Response Wave`
   - regional variants: `MDR Services` vs `MDR Services in Europe`
   Since the unit is **distinct categories per year**, a bad normaliser directly
   distorts the headline number.
4. **Coverage is self-selecting.** Companies that publicise get counted; a quiet
   leader does not. The consumer UI should say so.

## Architecture

Follows the existing medallion model; nothing new operationally.

```
vendor hub pages ─┐
press releases    ├─▶ bronze (raw HTML/JSON, immutable)
syndicated copies ─┘        │
                            ▼
                     LLM extraction  ──▶ silver/analyst_placements/dt=…/*.parquet
                     (reads the fetched        │
                      document, never recalls) ▼
                                        ClickHouse analyst_placements
                                               │
                                    FastAPI /research/{symbol}
                                               │
                                    stock-comparison-api Research tab
```

The LLM step is **extraction from a document in hand**, not recall — ordinary
information extraction, with the source URL retained per row. Rows below a
confidence threshold land in a review queue rather than the served table.

### Bronze

`data/bronze/analyst/{source_kind}/dt=YYYY-MM-DD/{symbol}__{sha1(url)}.html`
where `source_kind ∈ {vendor_hub, press_release, syndicated}`. Raw response
bytes plus a sidecar `.meta.json` (url, status, fetched_at, symbol).

### Silver — `analyst_placements`

| column | type | notes |
|---|---|---|
| `symbol` | str | resolved via the existing symbol master |
| `company_name` | str | as it appeared in the source |
| `firm` | str | normalised: Gartner / Forrester / Omdia / IDC / ISG / KuppingerCole / other |
| `report_type` | str | Magic Quadrant / Wave / MarketScape / Provider Lens / Leadership Compass / Peer Insights / other |
| `category_raw` | str | verbatim from the source |
| `category` | str | normalised (see below) |
| `year` | int32 | report year |
| `tier` | str | Leader / Visionary / Challenger / Niche / Strong Performer / Major Player / Contender / other |
| `is_leader` | bool | `tier` is a leader-equivalent **and** `report_type` is a ranked evaluation (excludes Peer Insights) |
| `region` | str | `global` unless the source names one |
| `source_url` | str | required — no row without a citation |
| `source_kind` | str | vendor_hub / press_release / syndicated |
| `confidence` | float32 | extractor confidence |
| `extracted_at` | datetime | |

Partitioned by `dt`; `ReplacingMergeTree` on
`(symbol, firm, category, year, region)` so re-runs are idempotent.

### Category normalisation

The step that decides whether the headline number is right.

1. Strip report-type prefixes/suffixes (`Magic Quadrant—`, `… Wave`, `… Radar`,
   `… MarketScape`, `… Leadership Compass`).
2. Strip scope qualifiers into `region` (`Worldwide`, `in Europe`, `Global`,
   `for Enterprise`).
3. Expand known acronyms against a maintained map (`EPP` → Endpoint Protection
   Platforms, `CNAPP`, `ITSM`, `MDR`, `XDR`, `SIEM`, `AIOps`, …).
4. Map to a canonical slug via an explicit YAML alias table checked into the
   repo — **not** fuzzy matching, so the mapping is reviewable and diffable.
5. Anything unmapped goes to the review queue rather than silently becoming its
   own category (which would inflate counts).

### Serving

`GET /research/{symbol}` → per-year Leader counts from the first year with any
lead, the known categories per year, contributing firms, and coverage metadata
(`sources_used`, `last_refreshed`). `stock-comparison-api` already renders this
shape; it currently reads its own curated SQLite tables and would switch to this
endpoint behind its existing cache, keeping the local tables as fallback.

## Universe

Not the full 15k symbols — analyst quadrants only cover enterprise B2B
technology. Realistic addressable set is **~300–800 public companies**, of which
**~150–300** will have a multi-year series worth plotting. Target list: software
/ IT-services / semiconductor / cybersecurity constituents (e.g. IGV, XLK, and
hand-added names), stored as a seed list (`src/ingest/analyst_universe.yaml`)
and expanded as hits are found.

### Market-wide discovery (EDGAR full-text search)

Hub curation is not how this scales, and the numbers say so. Asking "who
announced a placement?" instead of "where does company X publish?" turns
discovery into one query. Uncapped run over all of EDGAR full-text search
(2026-08-13, phrases: Magic Quadrant / Forrester Wave / IDC MarketScape /
Leadership Compass / Provider Lens):

| | |
|---|---|
| Documents | 4,412 |
| Distinct CIKs | 539 |
| Mapped to tickers | **191** |
| Filings mapped to those tickers | 2,249 |
| Coverage | 2002–2026, rising from ~20/yr (2006) to ~200/yr (2024–26) |

191 companies against 5 from hand curation, with no per-company work at all.
Only 539 → 191 map to tickers because the symbol master carries current US
listings: the remainder are foreign private issuers, delisted names and private
filers. Those are a symbol-mastering gap, not a discovery one.

The deep history matters as much as the breadth — the Research tab plots a
series over time, and filings go back to 2002 where a vendor hub shows only what
the vendor currently wants to advertise.

### Measured hit rate on vendor hubs (Phase 6, 2026-08-13)

26 candidate URLs across 25 seed symbols were probed. Result: **2 registerable**
(FTNT, PEGA), 3 thin (a single placement), 7 reachable-but-wrong-page, 11
missing, 3 blocked. That is an **~8% hit rate on pattern-guessed URLs** — which
is why `analyst_discover.py` judges a candidate on extraction yield rather than
on status code, and why nothing reaches the source registry without that
evidence.

The dominant failure is **client-side rendering**, and it revises the addressable
set downward. cloudflare.com/analysts/, tenable.com/analyst-research and
checkpoint.com/analyst-reports/ each return 200 with 100–400 KB of HTML whose
extracted text contains the word "Gartner" **zero times** — the placements exist
only after JavaScript runs. An honest HTTP client cannot reach them, and the
project's rule against impersonating a browser means a headless renderer is a
deliberate decision, not a quiet workaround. Until that decision is taken, the
reachable universe is the subset of vendors that server-render their hubs — on
this sample roughly **a third**, not the ~300–800 originally assumed.

Phrasing variance was the second limit, and has since been addressed. Zscaler's
hub states placements as headlines with **no claim verb at all** ("Zscaler: A
Leader in the 2026 Gartner Magic Quadrant Reports for SASE and SSE"), which the
"<company> named a Leader in …" pattern could not see. Three changes fixed it:

- a headline claim form (`: A Leader in …`), safe to admit because a row still
  requires a firm, a ranked report type, a year and a category — marketing copy
  ("universally recognized as the leader in zero trust") has none of those;
- "Magic Quadrant **Reports** for X", which otherwise read as a category named
  "Reports for X";
- splitting a joint claim ("… for SASE and SSE") into one row per market, but
  **only when both halves are independently known markets** — which is what
  stops "Security Information and Event Management" being torn in half.

That took Zscaler from 1 extractable placement to 3 and made it registerable.
The remaining known gap is the claim-after-title form ("IDC MarketScape
Worldwide DLP 2025 Vendor Assessment — Zscaler DLP is recognized as a Leader"),
where the category precedes the claim. Reading backwards would conflict with the
rule that a claim naming no report takes no category, so it is left unsupported
rather than weakened.

## Effort

Revised **down** after the prototype: the hub-page yield removes most of the
backfill cost.

| Phase | Work | Estimate |
|---|---|---|
| 1 | Hub discovery + fetch (bronze), incl. 403/bot-block fallbacks | 3–4 days |
| 2 | LLM extraction + schema validation + confidence scoring | 3–4 days |
| 3 | Category normaliser + alias table + review queue | 3–5 days |
| 4 | Silver → ClickHouse DDL → `/research` route | 2 days |
| 5 | `stock-comparison-api` consumer (no integration exists today) | 1 day |
| 6 | Seed universe run + accuracy spot-check | 2–3 days |
| | **Total** | **~2.5–3.5 weeks** |

Ongoing: **~2–4 hrs/week** clearing the review queue and adding aliases; a
quarterly refresh cadence is sufficient since reports publish on annual cycles.

## Accuracy spot-check (Phase 6, 2026-08-13)

Every served Leader row was audited against the evidence span it was extracted
from. 24 rows, **2 defects, both the same root cause**: a claim reading past its
own card into the next one's headline.

1. Fortinet — `"…a Leader in SOAR again in 2024. Published: … Download Report
   Gartner Magic Quadrant for CPS Protection Platforms Position: A Challenger"`
   produced a **Leader row in a market Fortinet was named a Challenger in**.
2. Palo Alto — `"…Leader … in Frost & Sullivan's inaugural evaluation for CSPM.
   Read More Prisma Cloud The Forrester Wave : Cloud Workload Security, Q1
   2024"` produced a Forrester CWPP row from a Frost & Sullivan claim.

Both are fixed by bounding a claim at its own card (`_SEGMENT_END`) and by
refusing a category when the claim's own sentence names no report. The second
rule costs a true row (Pega really is a Leader in Gartner's BOAT Platforms MQ)
and that trade is deliberate: this dataset's output *is* a count, so a category
it invented is worse than one it missed.

Post-fix: **22 Leader rows, all grounded in their own evidence.** Tier handling
was already correct — 5 of Fortinet's Challenger placements were properly
excluded, which matters because Fortinet publishes its non-Leader positions too.

Note for operators: a fix like this does **not** retract rows already in
ClickHouse. `ReplacingMergeTree` replaces on `(symbol, firm, category, year,
region)`, and a row with a *wrong category* has a different key, so it survives
every subsequent load. Correcting extraction requires truncating and reloading,
not just re-running.

## Risks

| Risk | Mitigation |
|---|---|
| Bot protection (ServiceNow 403, confirmed) | Multiple source kinds per company; syndicated copies; browser-like headers; accept partial coverage rather than scraping aggressively |
| Category normalisation errors distort counts | Explicit reviewable alias table; unmapped → review queue, never auto-created |
| Peer Insights / non-ranked awards inflating counts | `is_leader` requires a ranked `report_type`; Peer Insights excluded by rule |
| Extraction drift on unusual page layouts | Confidence threshold + review queue; bronze is immutable so any row is re-derivable |
| Legal | Store the *fact* of a placement with a citation to the vendor's own announcement — public news they promote. Never reproduce report content, scores or quadrant graphics |
| Self-selecting coverage | Surface `sources_used` / coverage caveat in the consuming UI |

## Open decisions

1. Refresh cadence — quarterly is proposed; monthly costs more LLM calls for
   little gain given annual report cycles.
2. Whether to store and expose non-Leader tiers (useful context: "Visionary in
   SIEM"), or keep the dataset Leader-only.
3. ~~Whether `stock-comparison-api` proxies this endpoint or replicates the table
   locally for offline resilience.~~ **Decided (Phase 5): it proxies**, reading
   `/v1/research/{symbol}` behind a ~6h cache and falling back to its own
   curated tables when this API is unconfigured, unreachable, or has no rows.
   Replicating was rejected — it would need a second sync path for a dataset
   that changes a few times a year, and the fallback already covers the outage
   case. It also keeps the companies this pipeline cannot reach (ServiceNow
   blocks identified clients) serviceable by hand.
