# News Model Text on Request: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** No news job calls a model any more. Model text (8-K one-liners, the earnings comment, why it moved) is written only when a user presses a button. The app's model writes it, and equifolio-data checks and stores it.

**Architecture:**
- The scheduled news jobs keep producing items, stats and templated lines.
- A new `src/news/ondemand.py` turns a task and subject into a prompt plus a fingerprint of the facts behind it (prepare). It then validates a model reply against freshly rebuilt facts and stores it with the model's name (accept).
- Two internal-only routes expose prepare and accept.
- equifolio-api gets one rate-limited route that runs prepare → its own `llm.rs` chain → accept.

**Tech Stack:** Python 3.14, FastAPI, ClickHouse (chdb in tests), pytest. Rust/Axum for equifolio-api (Task 8).

**Spec:** `docs/superpowers/specs/2026-10-22-news-feed-design.md`. Section 13 is the authority, and sections 1–12 still bind where section 13 doesn't override them.

**Branch:** `feat/news-on-demand`, cut from `audit/accuracy` (a peer session's unmerged branch, main + accuracy fixes) because any image we deploy must contain those commits. equifolio-api work is on `feat/news-write`, cut from equifolio-api `main`, in worktree `../equifolio-api-news-write`.

**Test python:** `/Users/enrico/claude-projects/equifolio/equifolio-data/.venv/bin/python -m pytest`

## Global Constraints

- "No equifolio-data job calls a model." Not the 8-K jobs, the earnings comment, why-it-moved or GDELT.
- "The app never stores model text itself and never shows a reply that failed validation."
- Prepare and accept are for the internal plan only (`auth.Plan.internal`). Any other plan gets 403.
- Section 6's checks apply unchanged to every accepted reply: cites, numbers ±0.05, no_cause_earnings, hedge_coverage, no_copy (6 words).
- Stored text carries `model` (the name the app sends) and when it was written. The API serves them with `"author": "equifolio"`.
- One text per subject is shown to everyone. If another accept already stored one, the first text wins and is returned.
- The tasks are exactly `filing_summary` (subject: news item id), `earnings_comment` (subject: symbol), and `why` (subject: symbol, meaning its latest session's move).
- Why-it-moved and movers stay withheld from resellable plans (`licensing.NON_REDISTRIBUTABLE["news_prices"]`). That includes the new `candidates` and `writable` fields.
- GDELT titles are built only from our counts and GDELT codes. Publisher page titles are not stored or used anywhere.
- Don't touch `data/silver/**/*.loaded`, and don't run a silver replay (the peer session's request).

## Review Focus

1. **A why prepared for a session that is no longer the market's latest:** prepare must answer 404 (`nothing to write`), not write yesterday's reason as today's. Test in Task 6.
2. **An 8-K whose documents can't be fetched** (EDGAR down, cache miss): prepare answers 404 with a reason, never a 500, and never offers a prompt without source text. Test in Task 6.
3. **A model reply wrapped in prose or code fences, or holding no JSON:** accept logs a rejection and answers 422. It must not store `""`. Test in Task 6.
4. **A resellable plan reading `/v1/news/{symbol}`** after a why has been written on request: `why` stays null, `withheld` names it, and no candidate ids leak through `writable`. Test in Task 7.
5. **equifolio-data unreachable or answering 5xx while the app writes:** the user gets a plain "try again" message, the model is not called if prepare failed, and the data platform's error text is never passed through. Test in Task 8.

---

### Task 1: Writer split into prompt, fingerprint and check

**Files:**
- Modify: `src/news/writer.py`
- Test: `tests/test_news_writer.py`

**Interfaces:**
- Produces:
  - `writer.prompt(instructions: str, facts: list[Fact]) -> str`: the current `_prompt`, made public.
  - `writer.fingerprint(instructions: str, facts: list[Fact]) -> str`: sha256 hex of a canonical JSON of the instructions plus each fact's (id, kind, text, figures sorted).
  - `writer.check(raw: str, facts: list[Fact], *, max_sentences: int, max_chars: int) -> tuple[list[Sentence] | None, list[str]]`. It returns `(sentences, [])` when valid (possibly `[]` meaning "facts don't support"), and `(None, reasons)` when the reply is unparseable (`["parse: unreadable model response"]`) or invalid.
- `writer.write` stays for now; Task 6 deletes it.

- [ ] **Step 1: Write failing tests**
  - `test_fingerprint_is_stable_and_order_insensitive_for_figures`: same facts with figures dicts in a different key order give the same fingerprint. Changing one fact's text changes it.
  - `test_fingerprint_changes_with_instructions`.
  - `test_check_valid_reply`: `check('{"sentences":[{"text":"Revenue rose 12.0%.","cites":["rev"]}]}', [Fact("rev","Revenue grew 12.0%",{"g":12.0},"earnings")], max_sentences=3, max_chars=220)` returns `([Sentence("Revenue rose 12.0%.", ["rev"])], [])`.
  - `test_check_fenced_reply_parses`: the same JSON inside a markdown json fence parses.
  - `test_check_unparseable`: `check("Sorry, I can't", ...)` returns `(None, ["parse: unreadable model response"])`.
  - `test_check_invalid_number`: a sentence saying 13.5% against a 12.0 figure returns `None` plus a reason starting with `numbers`.
  - `test_check_empty_sentences`: `{"sentences":[]}` returns `([], [])`.
- [ ] **Step 2:** Run `pytest tests/test_news_writer.py -q`. Expected: the new tests FAIL (no attribute `check`/`fingerprint`/`prompt`).
- [ ] **Step 3:** Implement. Have `write` call `prompt` and `check` so there is one code path.
- [ ] **Step 4:** Run `pytest tests/test_news_writer.py -q`. Expected: all PASS.
- [ ] **Step 5:** Commit `feat(news): writer prompt, fingerprint and check for on-request text`.

### Task 2: 8-K jobs write no model text

**Files:**
- Modify: `src/news/filings.py`, `src/news/__main__.py` (`backfill filings`), `src/runtime.py` (`_news_filings*`)
- Test: `tests/test_news_filings.py`

**Interfaces:**
- Consumes: `writer.Fact`.
- Produces:
  - `filings.summary_facts(item: Item, doc_text: str) -> list[Fact]`: the two facts `summarise` builds today.
  - `filings.SUMMARY_INSTRUCTIONS: str`: today's `_INSTRUCTIONS`, renamed.
  - `filings.MAX_SUMMARY_CHARS` (160).
  - `filings.documents_text(cik: int, accession: str, docs=None, data_dir=None) -> str`: joined document text, or `""` when unreadable (today's logic from `_build`).
- `run` and `poll` lose their `complete` parameter. `_store` no longer calls `earnings_comment.run`. `summarise` is deleted.

- [ ] **Step 1: Write failing tests**
  - `test_run_stores_items_without_summary_and_never_calls_a_model`: call `run` with a `docs` fake that records calls. Every stored item has `summary == ""`, and the docs fake was not called, because no text is needed without a model.
  - `test_results_8k_does_not_write_earnings_comment`: monkeypatch `earnings_comment` and assert nothing of it is called.
  - `test_summary_facts_shape`: ids `["source", "filing"]`, the source text cut to `EXCERPT_CHARS`.
  - Update the existing tests that pass `complete=` so they no longer do.
  - With no model, `retry_empty` has nothing left to retry. Remove the parameter from `run` and `runtime._news_filings`, along with its `summarised_only` query branch, and make `_stored` return every stored id. That way a stored 8-K is never rewritten, which also keeps an on-request summary safe.
- [ ] **Step 2:** Run `pytest tests/test_news_filings.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement. Keep `poll`'s mark logic unchanged. Update `runtime._news_filings` and `__main__` callers.
- [ ] **Step 4:** Run `pytest tests/test_news_filings.py tests/test_news_cli.py -q`. Expected: PASS.
- [ ] **Step 5:** Commit `feat(news): 8-K jobs store items without model text`.

### Task 3: Why it moved without a model

**Files:**
- Create: `src/db/clickhouse/ddl/049_news_on_request.sql` (migration numbering continues after the peer's 048)
- Modify: `src/news/moves.py`, `src/news/__main__.py` (`why`), `src/runtime.py` (`_news_why`)
- Test: `tests/test_news_moves.py`, `tests/test_news_moves_chdb.py`

**Interfaces:**
- 049 adds, with `ADD COLUMN IF NOT EXISTS`:
  - `news_why.candidates Array(String)`, `news_why.model String DEFAULT ''`, `news_why.written_at Nullable(DateTime)`;
  - `news_items.summary_model String DEFAULT ''`, `news_items.summary_at Nullable(DateTime)`;
  - `news_earnings_comment.model String DEFAULT ''`, `news_earnings_comment.written_at Nullable(DateTime)`.
- Produces:
  - `moves.why(ch, m, now, prior, *, prev_session=None, fresh=True) -> dict`, with no `complete`. The row is one of:
    - (a) **no items and the market doesn't explain the move:** `_no_cause` as today;
    - (b) **no items and the market explains it:** `explained=1`, one templated sentence from `peer_line(m)` citing `"market"`;
    - (c) **items in the window:** `explained=0`, `sentences=[]`, `candidates` set to the item ids (oldest first), `model=""`.
    A `prior` row that already has `model != ""` is kept unchanged: written text is never overwritten by a job.
  - `moves.peer_line(m: MoveStats) -> str`. With peers: `f"Moved {_pct(m.ret)} as the median of its {m.peers_n} business peers {verb} {abs pct}; the S&P 500 {verb} {abs pct}."`, where verb is "rose" or "fell" and pct has one decimal. Without peers: `f"Moved {_pct(m.ret)} as the S&P 500 {verb} {abs pct}."`. Example: `"Moved −6.0% as the median of its 8 business peers fell 5.0%; the S&P 500 fell 1.2%."` Use the same minus sign `_pct` uses.
  - `moves.why_task(ch, m, now, prev_session) -> tuple[str, list[Fact], int] | None`: (instructions, facts, max_sentences) for the on-request `why` (today's `_INSTRUCTIONS` with all candidate facts plus the market fact). `None` when there are no item facts.
  - `_COLUMNS` gains `candidates`, `model`, `written_at` (`written_at=None` for job rows).
- `run(ch, now, mode)` loses `complete`.

- [ ] **Step 1: Write failing tests**
  - `test_peer_line_with_peers`: ret −0.06, peer −0.05 with 8 peers, spx −0.012 gives `"Moved −6.0% as the median of its 8 business peers fell 5.0%; the S&P 500 fell 1.2%."`
  - `test_peer_line_without_peers`.
  - `test_why_items_in_window_lists_candidates_without_text`: sentences `[]`, `explained == 0`, `candidates == [ids…]`.
  - `test_why_market_only_is_templated`: `explained == 1`, one sentence citing `["market"]`.
  - `test_why_keeps_written_prior`: a prior with `model="gemini-x"` is returned unchanged.
  - chdb: `test_migration_049_columns_exist` and `test_run_close_never_calls_a_model`. Monkeypatch `src.transform.analyst_llm.gemini_completion` to raise, and confirm the run completes.
- [ ] **Step 2:** Run `pytest tests/test_news_moves.py tests/test_news_moves_chdb.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement the migration and the moves changes. Remove `_MARKET_INSTRUCTIONS` (replaced by `peer_line`).
- [ ] **Step 4:** Run the same command. Expected: PASS.
- [ ] **Step 5:** Commit `feat(news): why it moved is templated or lists candidates; no model in the job`.

### Task 4: GDELT templated titles

**Files:**
- Modify: `src/news/gdelt.py`, `src/runtime.py` (`_news_gdelt`)
- Test: `tests/test_news_gdelt.py`

**Interfaces:**
- Produces:
  - `gdelt.COUNTRY_NAMES: dict[str, str]`: the 3-letter codes GDELT uses for actor countries, mapped to English short names. Cover at least the G20, the Middle East, Taiwan, Ukraine, Russia and the major oil producers. An unknown code is shown as the code.
  - `gdelt.geo_title(c: GeoCluster) -> str`:
    - Event clusters: `f"Elevated reporting on {CAMEO_ROOTS[root] lowercased} involving {A and B}: {articles} articles from {domains} news sites"`.
    - Theme clusters: `f"Elevated reporting on {THEME_WORDS[root]}{' in ' + places joined by ', ' if places}: {articles} articles from {domains} news sites"`.
    - Both are capped at `MAX_CHARS` (140) by dropping places first.
  - `gdelt.coverage_title(h: CoverageHit) -> str`: `f"{' / '.join(h.symbols)} was named in reports on {domains} news sites"`.
  - `geo_item(c) -> Item` and `coverage_item(h) -> Item`, with no `complete` and no `ch`, and `author="equifolio"`.
- Delete: `CoverageHit.titles` and the `<PAGE_TITLE>` parsing (`_TITLE_RE`, `MAX_TITLES`), `_write_line`, the two `_INSTRUCTIONS`, `MAX_CALLS`, `REJECT_SKIP`, `_recently_rejected` and `REWRITE_GROWTH`. A stored item's title is simply recomputed whenever its counts change.
- `run` loses `complete`.

- [ ] **Step 1: Write failing tests**
  - `test_geo_title_event_cluster`: countries ("ISR", "IRN"), 41 articles, 17 domains, root "19" give `"Elevated reporting on <cameo word> involving Israel and Iran: 41 articles from 17 news sites"`.
  - `test_geo_title_unknown_code_kept`.
  - `test_geo_title_capped_at_140`.
  - `test_coverage_title`: `"NVDA was named in reports on 6 news sites"`.
  - `test_coverage_title_has_hedge`: the title contains "reports".
  - `test_no_publisher_title_stored`: GKG rows carrying `<PAGE_TITLE>Scoop headline</PAGE_TITLE>` produce items whose title, summary and meta don't contain "Scoop headline".
  - `test_run_never_calls_a_model`.
- [ ] **Step 2:** Run `pytest tests/test_news_gdelt.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the same command. Expected: PASS.
- [ ] **Step 5:** Commit `feat(news): GDELT geo and coverage titles are templated from counts`.

### Task 5: Earnings comment is never written by a job

**Files:**
- Modify: `src/news/earnings_comment.py`, `src/scheduler.py` (remove `news:earnings-comment`), `src/runtime.py` (its runner), `src/api/health.py` (its SLA), `src/news/__main__.py` (remove `backfill earnings-comments`)
- Test: `tests/test_news_earnings_comment.py`, `tests/test_news_earnings_comment_chdb.py`, `tests/test_news_cli.py`, and scheduler/health tests that list job names

**Interfaces:**
- Produces:
  - `earnings_comment.INSTRUCTIONS: str` (today's `_INSTRUCTIONS`, renamed).
  - `earnings_comment.task_for(ch, symbol: str, today: date) -> tuple[QuarterFacts, list[Fact]] | None`: the latest quarter and its facts. `None` when there is no quarter or no facts.
  - Kept as they are: `latest_quarter`, `facts`, `lead`, `with_stale_notice`, `MAX_SENTENCES`, `MAX_CHARS`, `TASK`.
- Delete: `run`, `comment`, `_candidates`, `BATCH`, `MAX_CALLS`, `REJECT_DAYS`.

- [ ] **Step 1: Write failing tests**
  - `test_task_for_returns_quarter_and_facts` (chdb).
  - `test_task_for_none_without_figures`.
  - `test_scheduler_has_no_earnings_comment_job`: `"news:earnings-comment" not in scheduler.JOBS`, and not in `health.SLA_MINUTES`.
  - CLI: `backfill earnings-comments` is no longer a choice (argparse exits 2).
- [ ] **Step 2:** Run `pytest tests/test_news_earnings_comment.py tests/test_news_earnings_comment_chdb.py tests/test_news_cli.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement. Fix whichever existing scheduler/health tests enumerate job names. Find them with `grep -rn "earnings-comment" tests src`.
- [ ] **Step 4:** Run the full suite (`pytest -q`). Expected: all PASS.
- [ ] **Step 5:** Commit `feat(news): no scheduled earnings comment; facts kept for on-request writing`.

### Task 6: On-request prepare and accept

**Files:**
- Create: `src/news/ondemand.py`
- Modify: `src/news/writer.py` (delete `write`, `DEFAULT`, `NEWS_MODEL` and the `analyst_llm` import), `src/news/items.py` (`Item.summary_model: str = ""`, `Item.summary_at: datetime | None = None`, carried by `write_items`/`read_items`)
- Test: `tests/test_news_ondemand_chdb.py`

**Interfaces:**
- Consumes:
  - Task 1: `writer.prompt`, `writer.fingerprint`, `writer.check`.
  - Task 2: `filings.summary_facts`, `SUMMARY_INSTRUCTIONS`, `MAX_SUMMARY_CHARS`, `documents_text`.
  - Task 3: `moves.why_task`, `moves.last_session`, `news_why` columns.
  - Task 5: `earnings_comment.task_for`, `INSTRUCTIONS`, `lead`, `MAX_SENTENCES`, `MAX_CHARS`, `TASK`.
- Produces:
  - `TASKS = ("filing_summary", "earnings_comment", "why")`.
  - `class NothingToWrite(Exception)`, whose message is user-safe, e.g. "no large move in the latest session", "filing text unavailable".
  - `@dataclass Stored(task, subject, text: str, sentences: list[dict], model: str, written_at: datetime, extra: dict)`. `extra` is `{"period_end","filed"}` for an earnings comment and `{"session","cited_items"}` for a why.
  - `@dataclass Ready(task, subject, prompt: str, fingerprint: str)`.
  - `@dataclass Rejected(reasons: list[str])` and `@dataclass Stale()`.
  - `prepare(ch, task: str, subject: str, now: datetime, *, docs=None) -> Stored | Ready`. Raises `NothingToWrite`, or `ValueError` for an unknown task.
  - `accept(ch, task, subject, fingerprint: str, raw: str, model: str, now: datetime, *, docs=None) -> Stored | Rejected | Stale`.
- Subject rules:
  - `filing_summary`: a `news_items` id with source `sec`. Stored when the summary is non-empty. The facts are `summary_facts(item, documents_text(...))`, and an empty text raises `NothingToWrite`.
  - `earnings_comment`: an upper-cased symbol. Stored when `news_earnings_comment` has a row for `task_for`'s quarter with `filed >=` that quarter's filed date. The stored text is `lead(q, today) + " ".join(sentences)`.
  - `why`: an upper-cased symbol. Use the `news_why` row for the market's latest session (the max session over non-funds, the same rule as `routes.news._market_session`). There must be a row with `large=1`. Stored when `model != ""`. Otherwise `why_task` must return facts, or raise `NothingToWrite`. On accept, write a new row version with `explained=1`, the sentences, `cited_items` (the cited item ids, without `"market"`), `model` and `written_at`, keeping all the stats.
- Accept order:
  1. Re-run prepare's lookup. If that finds the text already Stored, return it (first text wins).
  2. Recompute the fingerprint. A mismatch returns `Stale()`.
  3. Run `writer.check`. If it returns `None`, call `items.log_rejection(ch, task, subject, reasons, raw)` and return `Rejected(reasons)`.
  4. If it returns `[]`, return `Rejected(["empty: the facts did not support a text"])` and log the rejection.
  5. Otherwise store and return `Stored`.

- [ ] **Step 1: Write failing tests** (chdb, fixtures in the style of `test_news_moves_chdb.py`):
  - `test_prepare_then_accept_stores_with_model`, for each of the three tasks. A second `prepare` returns `Stored` with `model == "gemini-test"`.
  - `test_accept_stale_when_facts_changed`: insert a new 8-K item for the symbol between prepare and accept of `why`. Expect `Stale`.
  - `test_accept_rejected_logs`: a reply citing an unknown id returns `Rejected`, and a `news_rejections` row exists.
  - `test_accept_unparseable_reply_is_rejected_not_stored` (Review Focus 3).
  - `test_accept_after_accept_returns_first_text`.
  - `test_prepare_why_for_old_session_is_nothing_to_write` (Review Focus 1): the symbol's only large row is the session before the market's latest.
  - `test_prepare_filing_without_documents_is_nothing_to_write` (Review Focus 2): the `docs` fake raises.
  - `test_unknown_task_raises_value_error`.
  - `test_writer_has_no_model_client`: `not hasattr(writer, "write")`, and `"analyst_llm"` is not in `writer.py`'s source.
- [ ] **Step 2:** Run `pytest tests/test_news_ondemand_chdb.py -q`. Expected: FAIL (no module).
- [ ] **Step 3:** Implement. Then remove `writer.write` and fix any remaining import (`grep -rn "writer.write\|writer.DEFAULT\|NEWS_MODEL" src tests`).
- [ ] **Step 4:** Run the full suite (`pytest -q`). Expected: all PASS.
- [ ] **Step 5:** Commit `feat(news): on-request prepare and accept of model text`.

### Task 7: Data API: write routes and the new read shapes

**Files:**
- Modify: `src/api/routes/news.py`, `src/api/models.py`, `docs/api.md` (News section)
- Test: `tests/test_news_route.py`

**Interfaces:**
- Consumes: Task 6's `ondemand.prepare`, `accept`, `Stored`, `Ready`, `Rejected`, `Stale` and `NothingToWrite`.
- Routes:
  - `POST /v1/news/write/prepare`, body `{"task","subject"}`:
    - 200 `{"status":"stored", "text", "sentences", "model", "written_at", ...extra}`;
    - 200 `{"status":"ready", "prompt", "fingerprint"}`;
    - 404 `{"detail": <NothingToWrite message>}`;
    - 422 for an unknown task;
    - 403 for a non-internal plan.
  - `POST /v1/news/write/accept`, body `{"task","subject","fingerprint","raw","model"}`:
    - 200 stored (same shape);
    - 409 `{"detail":"stale"}`;
    - 422 `{"detail":"rejected","reasons":[...]}`;
    - 403 for a non-internal plan.
  - After a store, the read pages must show the new text at once. `src/api/cache.py` has no delete, so `_cached` adds a version to every key: `cache.get(cache.make_key("news", "version")) or 0`. A store bumps it with `cache.set(that key, v + 1, ttl=86400)`.
- Response model changes:
  - `NewsItem` gains `model: str | None` (from `summary_model`, `None` when empty) and `writable: bool` (sec items with an empty summary, internal plans only).
  - `Why` gains `written: bool`, `model: str | None` and `candidates: list[{"id","title"}]`. `_why` serves a row when it is large or has sentences, no longer only when it has sentences.
  - `EarningsComment` gains `model` and `latest_quarter: bool` (whether the stored quarter is `task_for`'s quarter).
  - `NewsResponse` gains `writable: list[str]`:
    - `"why"` when the served why has candidates and is not written;
    - `"earnings_comment"` when `task_for` gives facts and there is no comment for that quarter.
  - Resellable plans never get `"why"` in `writable`, and get no `writable: true` on items. Only internal plans can write.
  - `Mover.why` uses the same `Why`.

- [ ] **Step 1: Write failing tests**
  - `test_prepare_forbidden_for_customer_plan` and `test_accept_forbidden_for_customer_plan`: 403.
  - `test_prepare_accept_roundtrip_internal`: for `why`, a later `GET /v1/news/NVDA` shows `why.written == true` and `why.model == "gemini-test"`.
  - `test_accept_stale_is_409` and `test_accept_rejected_is_422_with_reasons`.
  - `test_unwritten_why_is_served_with_candidates`: `written false`, candidate titles present, `"why" in writable`.
  - `test_resellable_plan_gets_no_why_and_no_writable` (Review Focus 4): after a written why, a pro (resellable) key gets `why is None`, `"why_it_moved" in withheld`, and `writable == []`.
  - `test_earnings_comment_latest_quarter_flag`.
  - Update the existing route tests to the new shapes.
- [ ] **Step 2:** Run `pytest tests/test_news_route.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement, and document both write routes and the new fields in `docs/api.md`.
- [ ] **Step 4:** Run the full suite (`pytest -q`). Expected: all PASS.
- [ ] **Step 5:** Commit `feat(api): news write prepare/accept routes; why, comment and item shapes for on-request text`.

### Task 8: equifolio-api `POST /api/news/write`

**Files** (repo `equifolio-api`, worktree `../equifolio-api-news-write` on `feat/news-write` from `main`):
- Create: `src/services/news_write.rs`, `src/api/news.rs`
- Modify:
  - `src/services/findata.rs`: `news_prepare` and `news_accept`;
  - `src/api/mod.rs` and `src/services/mod.rs`;
  - `src/main.rs`: route inside the authenticated group that carries `ai_per_user`;
  - `src/api/rate_limit.rs`: `AI_PATHS` gains `"/api/news/write"`.
- Test: unit tests in `news_write.rs` and `rate_limit.rs`.

**Interfaces:**
- `findata::news_prepare(client, cfg, task, subject) -> Result<Prepared, FindataError>`, where:
  - `Prepared` is `Stored(serde_json::Value)`, `Ready{prompt, fingerprint}` or `Nothing(String)` (a 404's detail);
  - it uses `X-API-Key: FINDATA_API_KEY`, which is the internal key.
- `findata::news_accept(client, cfg, task, subject, fingerprint, raw, model) -> Result<Accepted, FindataError>`, where `Accepted` is `Stored(Value)`, `Stale` or `Rejected(Vec<String>)`.
- `news_write::write(state, task, subject) -> Result<serde_json::Value, String>`:
  1. prepare;
  2. if Stored, return it with no model call;
  3. if Ready, call `llm::generate(&state.client, &state.llm, &llm::Request{task:"news-write", prompt, json:true, temperature:0.2, effort:llm::Effort::Low, timeout:60s})`;
  4. accept with `reply.model`;
  5. map the outcome to a user message.
- Messages (exact):
  - Nothing: the detail, capitalised.
  - Stale: "The news changed while we were writing. Press again."
  - Rejected: "We couldn't write a reliable summary this time. Try again."
  - Findata error or 5xx: "News writing is unavailable right now. Try again in a minute."
  - LLM error: the `llm::generate` error string, which is already user-safe.
- `api::news::write_news(State, Json<WriteBody{task, subject}>) -> Json<ApiResponse<Value>>`. It rejects a task outside the three with "Unknown task".

- [ ] **Step 1: Write failing tests**
  - `ai_paths_include_news_write`.
  - `message_for_stale`, `message_for_rejected` and `message_for_findata_error` (Review Focus 5) against a pure `fn message(outcome: &Outcome) -> String`.
  - `prepare_failure_never_calls_model`: `write_with` takes the three steps as injected async closures, so the test can count model calls. `write` wires the real ones.
  - `unknown_task_is_rejected`.
- [ ] **Step 2:** Run `cargo test news_write rate_limit`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `cargo test` and `cargo clippy -- -D warnings`. Expected: PASS and clean.
- [ ] **Step 5:** Commit `feat(news): POST /api/news/write — on-request news text through the app's model chain`.

---

**After the plan (go-live, with the user's go-ahead at each step):**
1. Merge both branches, coordinating with the peer that owns `audit/accuracy`.
2. Build images from a clean detached worktree of the merged head and run migrate (049).
3. Recreate api and scheduler, and delete `equifolio-data/docker-compose.override.yml` in the same step.
4. Run the backfills: `backfill filings --days 90` and `backfill macro --months 12`.
5. Check `/v1/news/*` on an internal and a pro key, and one on-request write through `:3001`, with the user's sign-in.
