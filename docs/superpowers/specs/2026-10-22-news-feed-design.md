# Equifolio news feed — design

Date: 2026-10-22. Status: draft for approval.

## 1. Why

The dashboard's news comes from Finnhub, a licensed vendor feed, so it can
never appear in the sellable edition or the data API. The market brief
(Phase 2 of `2026-10-22-market-snapshot-design.md`) was going to use Gemini
with Google Search grounding instead, but Gemini's grounding terms forbid
caching or modifying grounded results and limit them to the user who asked.
That rules out a shared, stored brief.

So we build our own feed, from sources that need no publisher licence, and
every word of it can be resold.

**The test (the user's own words):** opening NVDA's page the morning after a
big move, the feed shows "the why behind the move, with sources". When our
sources hold no cause, it says so and gives "a comment on the latest earnings
results we have of the company".

## 2. Goals, non-goals, anti-goals

**Goals**
- A company feed on each company page that replaces the Finnhub news card
  everywhere.
- A market-wide feed: the biggest movers and why, macro releases, and a few
  geopolitical events.
- Every item resellable: shown in the sellable edition and served by the
  data API.
- The feed becomes the news input for the Phase 2 market brief. Gemini
  writes the brief without Google Search, from our items and our figures.

**Non-goals (v1)**
- Oil prices. The EIA's free daily spot prices are bought from Refinitiv,
  and EIA's reuse terms don't clear them for resale. Out until EIA confirms
  in writing. (User's decision.)
- Intraday "why it moved". v1 explains the last completed session, run
  after the close and refreshed before the open. That is the user's test
  case. (My call.)
- Analyst rating changes and consensus estimates. Both are licensed data.
- Social sentiment.

**Anti-goals: it fails even if it technically works when it…**
- states a cause more confidently than its source supports, or implies an
  8-K or the earnings comment explains a move it doesn't;
- shows a publisher's headline, snippet, image or full article text;
- uses Business Wire, PR Newswire, GlobeNewswire or FRED in any form,
  including scraping them as model input;
- presents an old figure as current, so every earnings comment names the
  quarter and the filing date;
- writes a sentence that cites no source.

## 3. Sources and their terms

Checked on the official pages on 2026-10-22. This is research, not legal
advice; section 9 lists what a lawyer should confirm.

| Source | What we take | Terms | Conditions we must meet |
|---|---|---|---|
| SEC EDGAR | 8-Ks and Exhibit 99.1 earnings releases (already ingested: `eightk.py`, `eightk_classify.py`, `earnings_flash.py`, `earnings_release.py`) | Public, "may be copied or further distributed" | ≤10 requests/s, a declared User-Agent, no SEC seal, cite the SEC. Companies keep copyright in their release text, so we resell our summary, figures and a link, never the full text. |
| BLS | CPI, Employment Situation, PPI, JOLTS | Public domain | Cite BLS; no BLS emblem |
| BEA | GDP, Personal Income and Outlays (PCE) | Public domain; API terms | Show "This product uses the Bureau of Economic Analysis (BEA) Data API but is not endorsed or certified by BEA." Label our summaries as ours, not BEA's. |
| Federal Reserve Board | FOMC statements, minutes | Public domain | Cite the Board; no seal or logo |
| Treasury (fiscaldata.treasury.gov) | Auction results | "copy, adapt, redistribute … commercial purposes" | Cite Treasury. Use fiscaldata, not TreasuryDirect, whose terms couldn't be checked. |
| GDELT | Events 2.0 and GKG 2.x bulk files | "unrestricted use … commercial … redistribute … in any form" | Every screen and every API response credits "The GDELT Project" with a link to gdeltproject.org |

**Excluded:** Business Wire, PR Newswire, GlobeNewswire (no scraping, no
commercial reuse without written consent); FRED (commercial use needs
consent, and its terms bar machine-learning use; we take the same series
from BLS, BEA and the Fed directly); EIA spot prices (see non-goals).

**The FRED exclusion is platform-wide, not just for news.** The Valuation
Index (Phase 3) is sellable too, so its inputs move to the Fed Board's H.15
download (10-year TIPS yield) and BEA's GDP. The market-snapshot spec is
amended to match. The allowed-hosts test in section 12 covers the whole
repo.

**GDELT access:** use the 15-minute bulk files, not the DOC 2.0 API. The
DOC API is limited to one request every 5 seconds and can't back a
production feed.

## 4. What the feed holds

One store of **items** in equifolio-data. An item is one thing that
happened, with:

- `id`, `kind` (`filing` | `earnings` | `macro` | `geo` | `coverage`),
  `symbols` (zero or more), `occurred_at`, `ingested_at`;
- `title` and `summary`: text that is **ours**, either the SEC's item
  wording, our own figures, or a sentence the model wrote under the rules
  in section 6;
- `source` (sec, bls, bea, fed, treasury, gdelt), `links` (each with a URL,
  source domain and time; no publisher headline), `credit` (the attribution
  line that source requires);
- `importance` (0–4), set by a fixed rule per kind. For 8-Ks the rule is
  per item code (2.02 results, 1.01/2.01 deals, 5.02 officer changes,
  etc.). Jev's `price_relevance` covers only the 8.01/7.01 catch-alls and
  carries TypeSafe's no-model-training condition (`licensing.USE_RESTRICTED`).
  So Jev may rank and select items internally, but no Jev field is ever
  served, and the feed carries no resale condition. (My call.)

The existing 8-K headline, cut from the issuer's press release, stays an
internal model input. The sellable title is the SEC item wording plus our
own one-line summary. (My call: a one-sentence quote is low risk, but it
keeps one rule, "nothing of the issuer's text", that is easy to check.)

**Item kinds:**
- **filing**: every 8-K, from the existing ingest and classifier.
- **earnings**: an Item 2.02 release, whose figures come from the existing
  `flash_results` path.
- **macro**: a scheduled release (CPI, payrolls, GDP, PCE, FOMC, auctions).
  It carries the headline number and the prior reading, both from the
  agency, with a link to the release. No consensus figure, since that is
  licensed data.
- **geo**: a market-relevant geopolitical event from GDELT (sanctions,
  armed conflict, trade measures, energy supply). It carries our own event
  line and links to up to three articles.
- **coverage**: GDELT articles that name a company we cover, grouped per
  company per day. This is the only path for causes outside filings (a
  Reuters scoop, a downgrade story), shown only as our line plus links.

GDELT article titles may be **input** to the model writing our line, but
are never displayed or served. Article bodies are never fetched. (My call,
listed in section 9 for the user to check.)

## 5. Surfaces

### 5.1 Company page (replaces the Finnhub NewsCard)

**Top: "Why it moved."** Shown when the last session's move was large for
that stock. The builder picks the threshold rule; a starting point is
|return| ≥ 2× its 60-day daily standard deviation and ≥ 3%. It gives one
or two sentences, each linked to the items it rests on.

The explanation may use:
1. the company's own items since the previous close (8-Ks, earnings);
2. its GDELT coverage that day;
3. macro items that day, but only when the market moved too;
4. our own price comparison: the stock against the S&P 500 and its peers
   (`business_peers`). "Fell 6% as semiconductor peers fell 5%" is a valid
   explanation from our own data.

**When none of these explains the move,** it says so plainly and falls
back to the earnings comment: "No filing, release or report in our sources
explains Tuesday's 6% drop. At its last report…"

**Below: the earnings comment** (on request since 2026-10-23, section 13). Always shown, move or no move. It is two
or three sentences on the latest quarter we hold: revenue growth, margin
trend, and results against the company's own guidance where we have it.
It names the quarter and the filing date, and if the quarter ended more
than 120 days ago it says the figures are old. It is regenerated when a new
quarter is filed.

**Then: the item list,** newest first: filings, earnings, coverage, plus
macro items only on days the stock moved with the market. This list absorbs
the existing `MaterialEventsCard`, so filings aren't shown twice. (My call.)

### 5.1a Fund and ETF pages (user's decision)

Funds have no 8-Ks, earnings or peer group, so the Finnhub card is replaced
by market items:
- one line on how the fund moved against the S&P 500 in the last session,
  built from our own prices and therefore internal-only until the 7.1
  price work lands, like why-it-moved;
- that day's macro items;
- the geo items from the last 24 hours.

No GDELT coverage is matched to fund names. `GET /v1/news/{symbol}` returns
this shape for a fund, with `kind: "fund"`.

### 5.2 Market-wide feed (dashboard)

A card directly below the market snapshot card. Until Phase 2 ships that
card, it sits directly above the Portfolio map. (My call on placement.) It
has:
- **Biggest movers:** the top five gainers and losers of the last session
  among the 500 largest companies, each with its one-line "why";
- **Macro:** that day's and the next session's scheduled releases, with
  actual and prior figures once released;
- **Geopolitics:** up to three geo items from the last 24 hours.

### 5.3 Data API

New equifolio-data endpoints in the existing style, documented in
`docs/api.md`:
- `GET /v1/news/{symbol}`: items, why-it-moved and the earnings comment;
- `GET /v1/news/market`: movers, macro and geo;
- `GET /v1/news/macro?from=&to=`: the macro calendar.

Every response carries the credits its items require: GDELT, BEA's notice,
and the agencies.

### 5.4 Market brief (Phase 2)

The Phase 2 spec changes: Gemini writes the brief **without Google Search**,
from `/v1/news/market` items plus our figures. A source is one of our item
links, never a URL the model wrote. The brief's validation (shape, our
figures agree, every bullet sourced) carries over. Section 3.1's grounding
requirements and section 7.2's search quota no longer apply.

**Scope:** this build delivers the feed only. The brief job and the
snapshot card stay in the Phase 2 plan, which is rewritten against this
section after the feed lands. The brief stays internal-only while it quotes
Yahoo index levels and movers. That is unchanged from the snapshot spec's
section 5. Dropping Google Search doesn't make it sellable on its own.

## 6. Writing rules for any model-written text

> **Amended 2026-10-23 (section 13):** the rules stand, but no job calls a model. Text is written only when a user asks for it, by the app's model.

The rules apply to the why-it-moved text, the earnings comment, the geo
line, the coverage line and the 8-K one-liner.

**The model.** Gemini Flash through the platform's LLM client, ungrounded.
The builder chooses the client if equifolio-data has none for Gemini.

**Input and citation.**
- The model receives only items and figures we supply, each with an id.
- It returns structured JSON: sentences, each with the ids it rests on.

**A text is rejected, and the previous good one kept, if any of these fail:**
- every sentence cites at least one supplied id;
- every number in the text matches a supplied figure (the same ±0.05-point
  rule as the market brief);
- no sentence attributes a cause to an earnings comment;
- a "why" whose only support is coverage items uses hedged wording such as
  "reports said", never "because".

Rejections are logged with the reason.

**Labels.** Model-written text is labelled as Equifolio's in the API (for
example `"author": "equifolio"`), never as the agency's.

## 7. Editions and licensing

**Sellable now:** all items, the earnings comment, macro and geo.

**Internal until the price-vendor work from decision 7.1 lands:** why it
moved and biggest movers. They rest on daily prices scraped from Yahoo,
which can't be resold. In the sellable edition the company page shows the
earnings comment and items, and the market feed shows macro and geo.

When redistributable prices arrive, the same text becomes sellable with no
other change. Gate this through the existing `licensing.NON_REDISTRIBUTABLE`
and the app's `sellable` lists, not by hand.

**In the app:**
- `/api/stocks/news` switches from Finnhub to the findata endpoint and
  leaves `VENDOR_ONLY`.
- The Finnhub client and `news_cache` are removed once nothing calls them.
- The Finnhub key stays in `.env` until the user removes it.

## 8. Timing

> **Amended 2026-10-23 (section 13):** the jobs below keep their timing but write no model text.

**8-Ks:** the existing live poll (every 2 minutes in the trading day) and
the morning sweep. The one-liner is written when the item lands.

**Macro:** polled at each release's scheduled time from the agency's
calendar. Most are at 8:30 or 10:00 ET; FOMC statements are at 2:00 ET.

**GDELT:** each 15-minute file is ingested within 30 minutes of
publication. Geo and coverage lines are written in batches.

**Why it moved:**
- computed after the close (about 17:00 ET);
- refreshed at about 08:00 ET to catch overnight 8-Ks;
- recomputed for a stock when a new item lands for it before the next open.

**Health SLAs:** in the same style as the other jobs.

## 9. Open for counsel (not blocking the build)

1. Whether the sellable edition and API may resell our one-line summaries
   of issuer press releases, and short factual quotes from them.
2. Whether using GDELT article titles as model input (never displayed) is
   safe.
3. Showing links to EU publishers' articles. Links are excluded from the EU
   press publishers' right, but confirm for the API.
4. EIA's written confirmation on spot prices (oil, if wanted later).

## 10. Backfill at launch (my call)

> **Amended 2026-10-23 (section 13):** no model backfill. 8-K items and macro are backfilled without model text; earnings comments are written only on request.

- **8-K one-liners:** the last 90 days, so company pages aren't empty on
  day one. That is roughly 18,000 filings at the existing ~200 a day.
- **Earnings comments:** every covered company, once, at launch.
- **Macro:** the last 12 months of releases. The agency APIs make that
  cheap, and it gives the calendar some history.
- **GDELT:** forward-only from launch. Two years of bulk files (~70,000)
  isn't worth the cost for a feed about today.
- All backfills run as throttled one-off jobs, respecting SEC's 10
  requests/s and the Gemini rate limits.

## 11. Left to the builder

- Table design, partitioning and retention (8-K items kept indefinitely;
  GDELT coverage suggested at 2 years).
- The move threshold rule.
- How GDELT events are scored for market relevance and how companies are
  matched to tickers. Precision matters more than recall: a wrong company
  match is worse than a missed one.
- Prompt wording, batch sizes, retry and backoff.
- The order of work, provided the market brief's AI part (Phase 2) comes
  after the feed it reads from.

## 12. Testing

- **Unit tests** for each validation rule in section 6, including a sentence
  without an id, a mismatched figure, an earnings comment worded as a
  cause, and a coverage-only "because".
- **Fixtures for the user's test case:**
  - a stock with a large move and an 8-K the night before (explained, linked);
  - a large move with only sector peers moving (explained from our data);
  - a large move with nothing (says so, then the earnings comment);
  - an earnings comment on a quarter over 120 days old (says the figures
    are old).
- **Licensing:**
  - a resellable plan never receives movers or why-it-moved while prices are
    Yahoo-sourced;
  - every response with a GDELT item carries the GDELT credit;
  - BEA items carry BEA's notice.
- **Sources:** no code path fetches from the wires or FRED, enforced by a
  test that checks the allowed hosts.

## 13. Amendment (2026-10-23): model text only on request

**The user's decision:** "Gemini should be always on demand", so that a model
is used, and paid for, only when a user asks. Today the app runs Gemini's free
tier, so nothing is charged yet. Later the model may be paid, chosen per user
or in the user's settings. Billing is out of scope.

### 13.1 Who calls the model

- **No equifolio-data job calls a model.** Not the 8-K jobs, the earnings
  comment, why-it-moved or GDELT. The data platform's own Gemini call
  (`writer.write` resolving `analyst_llm`) leaves the news path.
- **The app (equifolio-api) calls the model**, through its existing
  `services/llm.rs` chain (`LLM_MODELS`). This is the one place where a
  per-user or per-setting model choice is added later. Nothing in
  equifolio-data changes when that happens.
- **equifolio-data prepares and checks.** It builds the facts and the prompt,
  and it validates the reply under section 6 before storing it. The app
  never stores model text itself and never shows a reply that failed
  validation.

### 13.2 The exchange

1. **Prepare.** The app asks equifolio-data to prepare a task for one
   subject. It gets back either the stored text, if one already exists for
   that subject, or a prompt plus a fingerprint of the facts behind it.
2. **Write.** The app sends the prompt to its model, with the user's AI
   limit applied: the existing `ai_per_user`, 60 an hour.
3. **Accept.** The app sends the reply, the fingerprint and the model's
   name back. equifolio-data rebuilds the facts:
   - If they changed since prepare, it rejects the reply as stale.
   - Otherwise it runs section 6's checks. A pass is stored with the model's
     name and returned. A fail is logged in `news_rejections`, and the user
     sees "couldn't write a reliable summary, try again".
   - If another user's text landed first, that text wins and is returned.

The prepare and accept endpoints are for the internal plan only. A customer
key cannot write text.

**Tasks and their subjects:**

| Task | Subject | Shown where |
|---|---|---|
| `filing_summary` | an 8-K item id | the one-liner under an 8-K item |
| `earnings_comment` | a symbol (its latest quarter) | company page |
| `why` | a symbol (its latest session's move) | company page, market movers |

GDELT lines are no longer model-written (13.3), so they have no task.

### 13.3 What appears without a model

- **8-K items:** the SEC item wording and the link. `summary` is empty until
  someone asks.
- **Macro:** unchanged. It was always templated.
- **Fund line:** unchanged. It was always templated.
- **Why it moved:**
  - The move statistics are always served: return, the S&P 500, the peer
    median, and whether the move is large.
  - The "nothing in our sources explains it" sentence stays automatic when
    nothing is in the window. It is templated.
  - **New:** when only the market and peer comparison explains the move, the
    line is a template, for example "Moved −6.0% as the median of its 8
    business peers fell 5.0%; the S&P 500 fell 1.2%." It is not model text.
  - When filings, earnings or coverage items are in the window, the why
    block lists them as `candidates`, with `written: false`, and the
    explanation is on request.
- **GDELT geo and coverage:** templated titles built only from our counts
  and GDELT's codes. Example geo title: "Elevated reporting on conflict
  involving Israel and Iran: 41 articles from 17 news sites". Example
  coverage title: "NVDA was named in reports on 6 news sites". The coverage
  title keeps the hedge, and publisher titles are still never shown.
  Publisher titles are no longer kept as model input either, so the counsel
  question in 9.2 lapses. Country names come from a fixed map of GDELT
  codes; an unknown code is shown as the code. (My call.)
- **Earnings comment:** not written by any job. The 8-K hook that wrote one
  when a results 8-K landed is removed, and so is the `news:earnings-comment`
  job.

### 13.4 Labels and caching

- Stored text carries the model that wrote it and when, for example
  `"author": "equifolio", "model": "gemini-3.5-flash"`. The API serves
  both.
- One text per subject is shown to every user, whatever model they use,
  labelled with the model that wrote it. Rewriting with a different model
  waits until model switching exists. (The user's decision.)
- An earnings comment belongs to a quarter. When a newer quarter is filed,
  the old comment stays visible under its own quarter label and the write
  button returns for the new quarter.
- A why belongs to a session. A new session starts empty.

### 13.5 API changes (equifolio-data)

- `GET /v1/news/{symbol}`:
  - `why` is served whenever the latest session has a large move, even
    without text.
  - `why` gains `written`, `model` and `candidates` (item ids with titles).
  - `earnings_comment` gains `model` and `latest_quarter`.
  - The response gains `writable`, listing the tasks a button may offer for
    this page.
- `GET /v1/news/market`: each mover gets the same why shape.
- `POST /v1/news/write/prepare` and `POST /v1/news/write/accept`: internal
  plan only. The builder picks the exact shapes. They keep the licensing
  rule that why-it-moved is internal-only (section 7).

### 13.6 App changes (equifolio-api)

- One route, `POST /api/news/write` with `{task, subject}`, does prepare,
  the model call, then accept, and returns the stored text and model.
- It is listed in `AI_PATHS` so the hourly limit applies.
- A cached hit makes no model call but still counts toward the hourly
  limit. (My call: the limiter runs before the handler knows.)
- The dashboard buttons are Plan B's work.

### 13.7 Rollout

- Until this ships, the scheduler runs with an empty `GEMINI_API_KEY`
  (`equifolio-data/docker-compose.override.yml`). Remove that file once no
  news job calls a model.
- Rows already stored keep their text. There are none at the time of
  writing.
- Section 10's backfill becomes:
  - 8-K items for 90 days, without summaries;
  - macro for 12 months;
  - no earnings comments.

### 13.8 Testing additions

- No news job calls a model: run each job with a completion that fails the
  test if it is called.
- Prepare, then accept with a valid reply, stores the text with its model
  name; a second prepare returns it.
- Accept with changed facts is stale. Accept with a failing reply is
  rejected and logged. Accept after another accept returns the first text.
- A customer plan gets 403 on prepare and accept.
- Templated why for a peers-only move. Templated GDELT titles never contain
  publisher text.
