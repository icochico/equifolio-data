# News cards and write buttons (Plan B) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Show equifolio-data's news feed in the dashboard. The company page gets a news card that replaces the Finnhub NewsCard and the MaterialEventsCard, funds get their own variant, and the home page gets a market news card. Buttons write model text on request.

**Architecture:**
- **equifolio-data** gains a `resellable=true` query flag on its two GET news pages, so the app can ask for the sellable edition's view. The app always calls with the internal key. Each `why` also serves the items its sentences cite.
- **equifolio-api** relays `GET /api/news/company` and `GET /api/news/market` and passes the flag while the sellable edition is on.
- **equifolio-dashboard** renders three cards from one shared set of news components, and posts to the existing `POST /api/news/write`.

**Tech Stack:**
- equifolio-data: Python, FastAPI, pytest with chdb.
- equifolio-api: Rust, Axum, inline `#[cfg(test)]` tests.
- equifolio-dashboard: Next.js 16, Tailwind 4 tokens, Playwright e2e.

**Spec:** `equifolio-data/docs/superpowers/specs/2026-10-22-news-feed-design.md`, sections 5.1, 5.1a, 5.2, 7 and 13.

## Global Constraints

**Repos and builds**
- Work in new worktrees on the branch `feat/news-cards` in each of the three repos (`equifolio-data`, `equifolio-api`, `equifolio-dashboard`).
- Never touch the `equifolio-api-ai-tuning` or `equifolio-dashboard-main` worktrees. They belong to another session, on `feat/ai-review`.
- Never push. Never print secrets. Never run `docker compose config`.

**Licensing**
- In the sellable edition, why-it-moved, movers and the fund line must not reach the browser (spec §7, §13.5). Filings, macro, geo and earnings comments are always shown.
- Never show a publisher's headline or snippet. Show only our titles and summaries, plus the source link's domain (spec §4).
- Show `credits` wherever items appear (spec §5.3).

**Model text**
- Every model-written text carries its model label. Use the copy `Written by {model} on request` plus the date from `written_at` (spec §13.4).
- Templated text (market comparison, fund line, macro) carries no model label.
- No call to the model happens without a button press (spec §13).

**Writing and data**
- Anyone signed in may press a write button. The app has no per-user plans; the existing `AI_PATHS` hourly limit applies.
- The app does not cache news GETs. A stored text must show as soon as it is written (spec §13.4). The data API already caches for 60s and bumps a version on each store.
- Call the platform "equifolio-data" in user-facing copy and docs, not "findata". The existing Rust module names stay.

## Review Focus

1. **Double press or a concurrent writer.** The button disables while pending. The first stored text wins, and a refetch shows it (Task 5 e2e `write button shows the stored text`).
2. **Stale facts (409) or a rejected reply.** The app's error string is shown under the button, the card refetches, and the button returns (Task 5 e2e `write error is shown and the button returns`).
3. **Sellable edition.** There is no why block, no movers and no why button. Filing-summary and earnings-comment buttons stay (Task 1 `test_resellable_flag_*`, Task 2 `news_query_marks_sellable`, Task 5 e2e `withheld why is not shown`).
4. **An old earnings comment** (`latest_quarter: false`). It stays under its own quarter label, and the button for the new quarter appears beside it (Task 5 e2e `old earnings comment keeps its quarter and offers the new one`).
5. **The data API down or a symbol with no news.** The company card disappears without an error, the market card hides, and the page does not crash (Task 2 `relay_none_is_error`, Task 5 e2e `empty news hides the card`).

---

### Task 1: equifolio-data — `resellable` flag and cited items on `why`

**Files:**
- Modify: `src/api/routes/news.py` (`symbol_news`, `market_news`, `_referenced`, `_why`)
- Modify: `src/api/models.py` (`Why`, new `WhyCited`)
- Modify: `docs/api.md` (the news section)
- Test: `tests/test_news_route.py`

**Interfaces:**
- Produces:
  - `GET /v1/news/{symbol}?resellable=true` and `GET /v1/news/market?resellable=true` answer exactly as a plan that may not redistribute `news_prices` would.
  - `resellable=false` (the default) changes nothing.
  - The flag only narrows. It never widens a plan.
  - `can_write` and the item `writable` flags keep following the key's plan.
- Produces: `Why.cited: list[WhyCited]`, where `WhyCited = {id: str, title: str, url: str | None, domain: str | None}`.
  - It holds every id cited by `sentences`, apart from `"market"`, that has an item row, in first-cited order.
  - `url` and `domain` come from the item's first link, or are `null` when it has none.

- [ ] **Step 1: Write the failing tests** in `tests/test_news_route.py`, using the existing `_seed`, `_get` and `_key` helpers:
  - `test_resellable_flag_withholds_why_for_internal_key`: GET `/v1/news/NVDA?resellable=true` with the internal plan. Assert `why is None`, `"why_it_moved" in withheld`, `"why" not in writable`, and no macro item merged on a big index day.
  - `test_resellable_flag_withholds_movers`: GET `/v1/news/market?resellable=true` with the internal plan. Assert `gainers is None`, `losers is None` and `"movers" in withheld`.
  - `test_resellable_flag_withholds_fund_line`: fund page. Assert `fund_line is None` and `"fund_line" in withheld`.
  - `test_resellable_flag_keeps_filing_writable`: an SEC item with no summary keeps `writable: True` under the flag with the internal key.
  - `test_resellable_flag_does_not_share_cache_with_internal`: with `_real_cache`, GET with the flag, then without it. The second response has `why`.
  - `test_why_serves_cited_items_with_first_link`: a why whose sentence cites `f0` and `"market"`. Assert `why["cited"] == [{"id": "f0", "title": ..., "url": <first link url>, "domain": <its domain>}]`.

- [ ] **Step 2: Run them and confirm they fail.**
  Run: `.venv/bin/pytest tests/test_news_route.py -k "resellable or cited" -q`
  Expected: 6 failures (unknown query param ignored, or KeyError `cited`).

- [ ] **Step 3: Implement the flag.**
  - Add `resellable: bool = Query(False)` to both routes.
  - `servable = licensing.servable_dataset(plan, "news_prices") and not resellable`.
  - `servable` is already in the cache keys (`_cached([... servable, can_write])`), so the cache needs no change.
  - Extend `_referenced` to select `links`, and give `_why` a `cited` list built per the Interfaces block.
  - Document both changes in `docs/api.md` under the news section. Say the flag is for a caller serving a resellable audience.

- [ ] **Step 4: Run the news tests.**
  Run: `.venv/bin/pytest tests/test_news_route.py tests/test_news_ondemand_chdb.py -q`
  Expected: all pass.

- [ ] **Step 5: Run the full suite, then commit.**
  Run: `make test`. Expected: as green as main; name any failure that was already there.
  Commit: `feat(news): resellable flag on the news pages; why serves the items it cites`

### Task 2: equifolio-api — relay the news pages

**Files:**
- Modify: `src/api/news.rs` (new handlers and a pure helper)
- Modify: `src/main.rs` (routes next to `/api/news/write`, `main.rs:561`)
- Test: inline `#[cfg(test)] mod tests` in `src/api/news.rs`

**Interfaces:**
- Consumes: `services::findata::fetch_v1_value(client, config, path, params, what) -> Option<Value>` (`findata.rs:1852`), `services::sellable::sellable_only() -> bool`, and Task 1's `resellable` flag.
- Produces:
  - `GET /api/news/company?symbol=NVDA&limit=30` gives `ApiResponse<Value>`, equifolio-data's `NewsResponse` relayed whole.
  - `GET /api/news/market` gives `ApiResponse<Value>`, equifolio-data's `MarketNewsResponse` relayed whole.
  - An invalid symbol gives 200 `success:false, error:"Unknown symbol"`.
  - Missing data (`None`) gives 200 `success:false, error:"News is unavailable right now."`.
- Produces: `pub(crate) fn news_query(symbol: Option<&str>, limit: Option<u32>, sellable: bool) -> Option<(String, Vec<(&'static str, String)>)>`. It returns the `/v1` path and the params, or `None` for an invalid symbol.
  - Company: path `news/{SYMBOL}`. The symbol is upper-cased and must match `^[A-Z0-9][A-Z0-9.\-]{0,11}$`. `limit` is clamped to 1..=100, default 30.
  - Market: `symbol = None`, path `news/market`.
  - `("resellable", "true")` is added only when `sellable` is true.

Routes are auth-gated like every `/api/*` route. They are **not** added to `response_cache::PATHS` or to `sellable::VENDOR_ONLY`; the flag does the edition work.

- [ ] **Step 1: Write the failing tests** in `src/api/news.rs`:
  - `news_query_builds_company_path`: `news_query(Some("nvda"), None, false) == Some(("news/NVDA".into(), vec![("limit", "30".into())]))`.
  - `news_query_clamps_limit`: `Some(500)` gives `"100"`, and `Some(0)` gives `"1"`.
  - `news_query_rejects_bad_symbols`: `"../usage"`, `""`, `"A B"` and a 13-character symbol all give `None`.
  - `news_query_marks_sellable`: `sellable = true` adds `("resellable", "true")`, for both company and market.
  - `news_query_market_path`: `news_query(None, None, false) == Some(("news/market".into(), vec![]))`.
  - `relay_none_is_error`: `relay(None)` gives an `ApiResponse` with `success == false` and error `"News is unavailable right now."`. `relay` is a pure helper that maps `Option<Value>` to `ApiResponse<Value>`.

- [ ] **Step 2: Run them and confirm they fail.**
  Run: `cargo test news_query relay_none`
  Expected: compile errors for the missing functions.

- [ ] **Step 3: Implement `news_query`, `relay`, `get_company_news` and `get_market_news`.**
  - The handlers read `Query<{symbol, limit}>` and `state.findata`. When there is no config, `relay(None)`.
  - Register `.route("/api/news/company", get(api::news::get_company_news))` and `.route("/api/news/market", get(api::news::get_market_news))`.

- [ ] **Step 4: Run the tests and clippy.**
  Run: `cargo test api::news && cargo clippy --all-targets 2>&1 | grep -E '^(warning|error).*news' || true`
  Expected: tests pass, and no new clippy finding in `news.rs`.

- [ ] **Step 5: Run the full suite, then commit.**
  Run: `cargo test`. Expected: green.
  Commit: `feat(news): GET /api/news/company and /api/news/market relay equifolio-data, narrowed in the sellable edition`

### Task 3: equifolio-dashboard — news types, hooks and shared pieces

**Files:**
- Create: `app/types/news.ts`
- Create: `app/hooks/useNews.ts`
- Create: `app/components/news/WriteButton.tsx`, `app/components/news/WrittenBy.tsx`, `app/components/news/NewsItemRow.tsx`, `app/components/news/WhyBlock.tsx`, `app/components/news/Credits.tsx`

**Interfaces:**
- Consumes: Task 2's routes; `apiFetch` from `app/lib/api.ts`; `API_BASE` from `app/lib/constants.ts`.
- Produces, in `app/types/news.ts`, TypeScript mirrors of `NewsLink`, `NewsItem`, `WhySentence`, `WhyCandidate`, `WhyCited`, `Why`, `EarningsComment`, `NewsPage`, `Mover` and `MarketNews`. Field names are exactly those of `equifolio-data/src/api/models.py`, plus `Why.cited` from Task 1.
- Produces, in `app/hooks/useNews.ts`:
  - `useNewsPage(symbol: string): { data: NewsPage | null; loading: boolean; reload: () => void }`
  - `useMarketNews(): { data: MarketNews | null; loading: boolean; reload: () => void }`
  - `useNewsWrite(onStored: () => void): { write: (task: NewsTask, subject: string) => Promise<void>; pending: string | null; error: { key: string; message: string } | null }`
  - `type NewsTask = 'filing_summary' | 'earnings_comment' | 'why'`
  - `pending` and `error.key` are `` `${task}:${subject}` ``, so each button knows its own state.
  - All fetches use plain `apiFetch` (no `cachedJson`, so a reload after a write is fresh).
  - A fetch with `success:false` gives `data: null`.
  - `write` posts `{task, subject}`, reads the JSON whatever the status, and shows `json.error` on `!success`. That string covers 429, 403, stale and rejected. A network failure shows "Couldn't reach the server. Try again." On success it calls `onStored()`, and on 409-stale or rejected it calls `onStored()` too, so facts refresh.
- Produces, as components:
  - `<WriteButton label pending onClick error />`: a small outlined button with a lucide `Sparkles` icon. While pending it shows "Writing…", is disabled, and has `aria-busy`. Below it, `error` shows as `text-xs text-down`.
  - `<WrittenBy model writtenAt />`: renders `Written by {model} on request · {d MMM yyyy}`, or nothing when `model` is null.
  - `<NewsItemRow item onWrite pendingKey errorKey />`:
    - Line 1: the date (`occurred_at`, local) and a kind badge (`8-K`, `Earnings`, `Macro`, `Coverage`, `Geo`).
    - Line 2: the title.
    - Then the summary when non-empty, with `<WrittenBy>`.
    - Then the source domains as links (`target=_blank rel=noopener`).
    - When `item.writable` and the summary is empty: `<WriteButton label="Summarise this filing">` with task `filing_summary` and subject `item.id`.
    - Macro items with `figures` show `actual` and `prior` when present.
  - `<WhyBlock why writable onWrite pendingKey errorKey compact? />`:
    - A stat line: `{ret signed %} · S&P 500 {spx_ret signed %}` plus `· peers {peer_ret signed %}` when it is not null. Returns are fractions, so multiply by 100 and show 1 decimal.
    - Each sentence's cites are rendered as superscript numbered links to `why.cited[n].url`. A cite with no url, or `"market"`, gets no marker.
    - `<WrittenBy>` appears when `why.written`.
    - When `sentences` is empty: "Not explained yet." and the candidates as a bulleted list of titles. When `writable` is true, `<WriteButton label="Explain this move">` with task `why`.
    - `compact` drops the candidate list. The market card uses it.
  - `<Credits credits />`: one `text-[10px] text-gray-600` line joined with " · ", or nothing when it is empty.

There is no unit test runner in this repo, and adding one is out of scope. This task is verified by type-check and lint; Tasks 4–5 exercise it end to end.

- [ ] **Step 1: Write the types, hooks and components above.** Match the card conventions: `bg-surface rounded-2xl p-5 border border-edge`, `text-fg`, `text-sub`, `text-muted`, `text-up`, `text-down`, `divide-y divide-edge`, and `animate-pulse bg-elevated` skeletons.

- [ ] **Step 2: Verify.**
  Run: `npx tsc --noEmit && npm run lint`
  Expected: no errors in the new files, and no new warnings beyond main's baseline. Record the baseline count before you start.

- [ ] **Step 3: Commit.** Message: `feat(news): shared news types, hooks and pieces for the news cards`

### Task 4: equifolio-dashboard — company and fund news card

**Files:**
- Create: `app/components/company/CompanyNewsCard.tsx`
- Modify: `app/components/company/OverviewTab.tsx` (the ETF branch around `:569-581`; the company branch's right column around `:611-618`)
- Delete: `app/components/company/NewsCard.tsx`, `app/components/company/MaterialEventsCard.tsx`, once nothing imports them. Confirm with grep.

**Interfaces:**
- Consumes: Task 3's `useNewsPage`, `useNewsWrite`, `WhyBlock`, `NewsItemRow`, `WrittenBy`, `WriteButton` and `Credits`.
- Produces: `<CompanyNewsCard symbol: string />`. One card, titled "News". It branches on `data.kind`.

**Company** (`kind: "company"`), top to bottom:
1. **Why it moved:** `<WhyBlock>`, shown only when `why?.large`. The heading is "Why it moved on {session as ddd d MMM}". `writable` is `data.writable.includes('why')`.
2. **Latest results:** shown when `earnings_comment` is present or `writable` includes `earnings_comment`.
   - The comment text has a quarter label, "Quarter ended {period_end} · filed {filed}", and `<WrittenBy>`.
   - When `writable` includes `earnings_comment`, add `<WriteButton>`. Its label is "Comment on the latest results" when there is no comment, and "Comment on the newer quarter" when `latest_quarter` is false. The task is `earnings_comment` and the subject is the symbol.
3. **Items:** `items` as `<NewsItemRow>` rows, newest first, as served. Show the first 8, then "Show all ({n})" to expand.
4. `<Credits>`.

**Fund** (`kind: "fund"`):
- The `fund_line`, as plain text with no model label, when non-null.
- Then the items. There are no write buttons, since `writable` is `[]` for funds.
- Then `<Credits>`.

**Empty:** with no `why`, `fund_line`, `earnings_comment`, items or `writable`, the card renders `null`. While loading, it shows a skeleton.

**After a write:** `useNewsWrite(reload)`.

**OverviewTab:**
- The company branch's right column becomes `InsightPanel smart_money`, then `<CompanyNewsCard>` (shown in both editions), then `SocialSentimentCard`.
- The ETF branch: `<CompanyNewsCard>` replaces `<NewsCard>` and is shown in both editions. The sellable rule now lives in the API.
- Keep `SocialSentimentCard`'s existing edition handling as it is.

- [ ] **Step 1: Implement `CompanyNewsCard` and rewire `OverviewTab`.**

- [ ] **Step 2: Verify.**
  Run: `npx tsc --noEmit && npm run lint && npm run build`
  Expected: the build succeeds, and lint is at the baseline.

- [ ] **Step 3: Commit.** Message: `feat(news): company and fund news card replaces the Finnhub news and 8-K cards`

### Task 5: equifolio-dashboard — market news card and e2e specs

**Files:**
- Create: `app/components/portfolio/overview/MarketNewsCard.tsx`
- Modify: `app/components/portfolio/overview/PortfolioBriefing.tsx` (insert directly above the "Portfolio map" `Card`, around `:305`)
- Create: `e2e/news.spec.ts`

**Interfaces:**
- Consumes: Task 3's pieces and Task 4's `CompanyNewsCard`.
- Produces: `<MarketNewsCard />`, titled "Market news", using the briefing's local `Card` look.

**Biggest movers** (shown when `gainers` and `losers` are non-null):
- Two columns, gainers and losers, 5 each.
- Each row shows the symbol, its signed return, and a one-line why: the first sentence's text, or "Not explained yet."
- A mover gets `<WriteButton label="Explain">` (task `why`, subject the symbol) when `why?.large && why.candidates.length > 0 && !why.written`.
  - **Ruling** (spec §13.5 leaves it open): movers below the large-move threshold get no button. They have no candidates, so there is nothing to write from.
- Clicking a symbol opens its company page. Use the existing `onSelectSymbol`-style handler that `PortfolioBriefing` already passes to its children, or a link if it has none.

**Macro:** `macro` items as compact `<NewsItemRow>`, showing today's and next session's releases with their figures.

**Geopolitics:** up to 3 `geo` items.

**Footer:** `<Credits>`. While loading, a skeleton. With no movers, macro or geo, render `null`.

**`e2e/news.spec.ts`:** follow `e2e/ai-review-cards.spec.ts`. Use `requireAccount()`, `openApp`, `openCompany`, and `page.route` fakes for `**/api/news/company?*`, `**/api/news/market` and `**/api/news/write`. Tests:
- `why explains a large move with linked cites`: a why with `cited` urls. The cite links point at those urls, and `Written by gemini-3.5-flash on request` is shown.
- `write button shows the stored text`: an unwritten why with candidates and `writable: ['why']`. Click "Explain this move". The button shows "Writing…". The write fake returns success, then the company fake returns the written why. The sentence is shown and the button is gone.
- `write error is shown and the button returns`: the write fake returns 429 with `{success:false, error:"You've used this AI feature 60 times in the last hour. Try again later."}`. That text is shown and the button is enabled again.
- `withheld why is not shown`: `why: null, withheld: ['why_it_moved']`. There is no "Why it moved" heading, and the filing's "Summarise this filing" button is still shown.
- `old earnings comment keeps its quarter and offers the new one`: `latest_quarter: false` and `writable: ['earnings_comment']`. Both the quarter label and "Comment on the newer quarter" are shown.
- `empty news hides the card`: an empty page. There is no "News" card heading, and no page errors (`watchErrors`).
- `fund page shows the fund line without write buttons`.
- `market card lists movers with an Explain button only for large unexplained moves`.

- [ ] **Step 1: Implement `MarketNewsCard`, place it, and write `e2e/news.spec.ts`.**

- [ ] **Step 2: Verify.**
  - Run: `npx tsc --noEmit && npm run lint && npm run build && npx playwright test e2e/news.spec.ts --list`
  - Expected: the build succeeds, and the 8 tests are listed.
  - Do not run the specs: they need the user's `E2E_USER` / `E2E_PASSWORD`, and this session must not use credentials. The user runs `npx playwright test e2e/news.spec.ts`.

- [ ] **Step 3: Commit.** Message: `feat(news): market news card on the dashboard; e2e specs for the news cards`
