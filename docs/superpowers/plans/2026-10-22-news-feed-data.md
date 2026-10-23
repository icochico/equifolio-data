# News Feed (equifolio-data) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** build the resellable news feed in equifolio-data and serve it from
the data API: filings, earnings, macro, geopolitical and coverage items,
plus "why it moved", the earnings comment, movers and fund lines.

**Architecture:**
- A new `src/news/` package holds:
  - one item model and one ClickHouse store;
  - one ingest module per source, each of which writes items;
  - one shared model-writer that validates every sentence against the facts
    it was handed;
  - two derived products (the earnings comment, and moves with their "why").
- Scheduler jobs run each module.
- A new `src/api/routes/news.py` serves three endpoints, gated through
  `licensing`.

The app endpoint and the dashboard cards are Plan B, written after this
plan lands.

**Tech Stack:** Python 3.14, ClickHouse (clickhouse-connect; chdb in tests),
FastAPI, httpx, Gemini through `src.transform.analyst_llm.gemini_completion`.

**Spec:** `docs/superpowers/specs/2026-10-22-news-feed-design.md`

## Global Constraints

**Allowed sources:**
- The feed fetches only from these hosts: sec.gov, bls.gov, bea.gov,
  federalreserve.gov, fiscaldata.treasury.gov, gdeltproject.org, and the
  Gemini API.
- Never from businesswire.com, prnewswire.com, globenewswire.com,
  fred.stlouisfed.org or api.stlouisfed.org.
- The FRED ban is platform-wide.

**What we may show and serve:**
- Never a publisher headline, snippet, image or article body.
- GDELT titles may be model input but are never stored in a served
  column.
- Never the issuer's press-release text: the 8-K title is the SEC item
  wording plus our own one-liner.
- No Jev field (`eightk_classifications.*`) is ever served. Jev may only
  rank or select.

**Model-written text:**
- Every sentence cites at least one supplied fact id.
- Every number matches a cited fact: it appears literally in the fact's
  text, or equals one of its figures within ±0.05.
- No causal wording is attributed to the earnings comment.
- A sentence resting only on coverage items is hedged ("reports said"),
  never "because".
- A rejected text keeps the previous good one and is logged with its
  reason to `news_rejections`.

**Credits**, exact text, carried on every response that holds the source:
- `sec`: "Source: U.S. Securities and Exchange Commission (EDGAR)"
- `bls`: "Source: U.S. Bureau of Labor Statistics"
- `bea`: "Source: U.S. Bureau of Economic Analysis. This product uses the
  Bureau of Economic Analysis (BEA) Data API but is not endorsed or
  certified by BEA."
- `fed`: "Source: Board of Governors of the Federal Reserve System"
- `treasury`: "Source: U.S. Department of the Treasury, Fiscal Data"
- `gdelt`: "Source: The GDELT Project (https://www.gdeltproject.org/)"

**Licensing:**
- why-it-moved, movers and fund lines rest on Yahoo `eod_bars`. They go
  under the new `licensing.NON_REDISTRIBUTABLE["news_prices"]` and are
  withheld from non-internal plans; everything else is servable.
- Every move row records `price_source`.

**Rules from the spec:**
- Large move: |return| ≥ 2 × 60-session daily standard deviation and
  |return| ≥ 3%.
- The earnings comment says its figures are old when the period ended
  more than 120 days ago.
- No oil anywhere in v1.

**Repo rules:**
- Model: `NEWS_MODEL = "gemini-3.5-flash"`.
- SEC requests stay ≤10 per second with the declared User-Agent, through
  `src.ingest.sec`.
- Don't print secrets.
- Migrations are additive.
- Don't restart the scheduler without the user's go-ahead (Task 9).

## Review Focus

1. **A symbol with fewer than 61 sessions** (a recent IPO, a new listing)
   gets no why-it-moved and no movers entry. Nothing fails. Test in
   Task 7.
2. **Share classes** (GOOG and GOOGL, BRK-A and BRK-B): a coverage match
   for the company lands on every symbol of that CIK, and the alias isn't
   rejected as "ambiguous" because of its own sibling class. Test in
   Task 5.
3. **A scheduled macro release that doesn't appear** (a shutdown, a delay)
   stays `scheduled`, shows no number, is retried, and doesn't trip
   health. Test in Task 4.
4. **Gemini unavailable** (no key, or errors): items still land with an
   empty `summary`. The why stays null when there were candidate items;
   the plain "nothing explains it" sentence is deterministic and still
   written. Test in Tasks 2 and 7.
5. **Reruns and overlapping runs** (catch-up after a scheduler restart)
   produce no duplicate items or duplicate why rows, because ids are
   deterministic and the tables are ReplacingMergeTree. Test in Task 1.

---

### Task 1: Item model, store, credits and the source guard

**Files:**
- Create: `src/news/__init__.py` (empty), `src/news/items.py`,
  `src/db/clickhouse/ddl/045_news.sql`
- Test: `tests/test_news_items.py`, `tests/test_news_items_chdb.py`,
  `tests/test_news_sources_guard.py`

**Interfaces:**
- Produces, in `src/news/items.py`:
  - `KINDS = ("filing", "earnings", "macro", "geo", "coverage")`
  - `CREDITS: dict[str, str]`, keys sec, bls, bea, fed, treasury and
    gdelt, with the exact text from Global Constraints
  - `@dataclass(frozen=True) Link(url: str, domain: str, at: datetime | None)`
  - `@dataclass Item(id: str, kind: str, symbols: list[str], occurred_at: datetime, title: str, summary: str, source: str, links: list[Link], importance: int, author: str, meta: dict)`
    - `author` is one of "sec", "template" or "model";
    - `meta` holds figures, status and the like, as JSON.
  - `item_id(source: str, key: str) -> str`: the first 16 hex characters
    of sha1(f"{source}:{key}")
  - `write_items(ch, items: list[Item]) -> int`
  - `read_items(ch, *, symbol: str | None = None, kinds: tuple[str, ...] | None = None, since: datetime | None = None, until: datetime | None = None, limit: int = 50) -> list[Item]`,
    newest first
  - `credits_for(items: list[Item]) -> list[str]`: distinct, in the order
    of `CREDITS`
  - `log_rejection(ch, task: str, subject: str, reasons: list[str], raw: str) -> None`
- Tables in `045_news.sql`, all `ReplacingMergeTree(ingested_at)`:
  - `news_items`, `ORDER BY id`. Columns: `id, kind, symbols Array(String),
    occurred_at DateTime, title, summary, source, links String (JSON),
    importance UInt8, author, meta String (JSON), ingested_at`. Add a
    `bloom_filter` skip index on `symbols`.
  - `news_why`, `ORDER BY (symbol, session)`. Columns: `symbol, session
    Date, ret, sigma60, spx_ret, peer_ret Nullable(Float64), peers_n,
    large UInt8, explained UInt8, sentences String (JSON [{text, cites}]),
    cited_items Array(String), price_source, ingested_at`.
  - `news_earnings_comment`, `ORDER BY (symbol, period_end)`. Columns:
    `symbol, period_end Date, filed Date, text, figures String (JSON),
    ingested_at`.
  - `news_rejections`, `MergeTree ORDER BY (task, at)`. Columns: `task,
    subject, reasons Array(String), raw String, at DateTime DEFAULT now()`.
  - `news_gdelt_progress`, `ORDER BY slot`. Columns: `slot DateTime, files
    UInt8, ingested_at`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_news_items.py
def test_item_id_is_deterministic_and_source_scoped():
    assert items.item_id("sec", "0001-26-1") == items.item_id("sec", "0001-26-1")
    assert items.item_id("sec", "x") != items.item_id("bls", "x")
    assert len(items.item_id("sec", "x")) == 16

def test_credits_for_dedupes_and_orders_by_registry():
    its = [_item(source="gdelt"), _item(source="sec"), _item(source="gdelt")]
    assert items.credits_for(its) == [items.CREDITS["sec"], items.CREDITS["gdelt"]]

def test_bea_credit_carries_the_api_notice():
    assert "is not endorsed or certified by BEA" in items.CREDITS["bea"]

# tests/test_news_items_chdb.py  (chdb fixture as in test_market_fear_greed_chdb.py)
def test_rewriting_the_same_item_does_not_duplicate(ch):
    it = _item(id=items.item_id("sec", "a1"), symbols=["GOOG", "GOOGL"])
    items.write_items(ch, [it]); items.write_items(ch, [it])
    assert [i.id for i in items.read_items(ch, symbol="GOOGL")] == [it.id]

def test_read_items_filters_kind_and_window_newest_first(ch): ...
    # three items, two kinds, one outside [since, until): asserts ids and order

# tests/test_news_sources_guard.py
FORBIDDEN = ("businesswire.com", "prnewswire.com", "globenewswire.com",
             "fred.stlouisfed.org", "api.stlouisfed.org")
def test_no_code_fetches_from_excluded_sources():
    hits = [(p, h) for p in Path("src").rglob("*.py")
            for h in FORBIDDEN if h in p.read_text()]
    assert hits == []
```

- [ ] **Step 2: Run the tests and confirm they fail**

Run: `python -m pytest tests/test_news_items.py tests/test_news_items_chdb.py tests/test_news_sources_guard.py -q`
Expected: the items tests fail with `ModuleNotFoundError: src.news`. The
guard test may already pass, which is correct: it pins the ban going
forward.

- [ ] **Step 3: Implement `045_news.sql` and `src/news/items.py`**

Follow the insert style of `market_fear_greed.build`
(`ch.insert(table, rows, column_names=...)`). Store `links` and `meta` as
JSON strings. `read_items` uses `FINAL`, and `has(symbols, %(symbol)s)`
when a symbol is given.

- [ ] **Step 4: Run the tests and confirm they pass**

Run: same command as Step 2.
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/news src/db/clickhouse/ddl/045_news.sql tests/test_news_items*.py tests/test_news_sources_guard.py
git commit -m "feat(news): item model, store, credits and excluded-source guard"
```

---

### Task 2: The model writer and its validation

**Files:**
- Create: `src/news/writer.py`
- Test: `tests/test_news_writer.py`

**Interfaces:**
- Consumes: `items.log_rejection`, and `analyst_llm.gemini_completion`
  and `analyst_llm.Completion`.
- Produces, in `src/news/writer.py`:
  - `NEWS_MODEL = "gemini-3.5-flash"`
  - `@dataclass(frozen=True) Fact(id: str, text: str, figures: dict[str, float] = {}, kind: str = "")`
    - `kind` is one of "filing", "earnings", "macro", "geo", "coverage",
      "market", "earnings_context" or "source_text".
    - `source_text` facts (GDELT titles, filing excerpts) may be read, but
      their wording may not be copied.
  - `@dataclass(frozen=True) Sentence(text: str, cites: list[str])`
  - `CAUSAL = ("because", "due to", "driven by", "as a result", "after", "following", "on news", "sent", "pushed")`
  - `HEDGES = ("reports said", "according to reports", "was reported", "reportedly")`
  - `validate(sentences: list[Sentence], facts: list[Fact], *, max_sentences: int, max_chars: int) -> list[str]`
    returns the reasons; an empty list means valid.
  - `write(task: str, subject: str, instructions: str, facts: list[Fact], *, max_sentences: int, max_chars: int, complete: Completion | None, ch=None) -> list[Sentence] | None`
    returns None on no model, a parse failure or a rejection, and logs a
    rejection when `ch` is given.

**Validation rules, in this order** (each reason string names the rule):
1. **shape:** 1 ≤ n ≤ `max_sentences`, and each sentence is ≤
   `max_chars`.
2. **cites:** every sentence has at least one cite, and every cite is a
   supplied fact id.
3. **numbers:** every number token (regex `-?\d[\d,]*\.?\d*%?`) appears
   literally in a cited fact's `text`, or is within 0.05 of a value in a
   cited fact's `figures`. Strip `%` and `,` before comparing.
4. **no_cause_earnings:** a sentence citing an `earnings_context` fact
   contains no `CAUSAL` word.
5. **hedge_coverage:** a sentence whose cites are all `coverage` facts
   contains no `CAUSAL` word and at least one `HEDGES` phrase.
6. **no_copy:** a sentence shares no run of 6 consecutive words
   (lowercased, punctuation stripped) with any `source_text` fact.

**The prompt** is `instructions`, then the facts as JSON lines
(`{"id","kind","text","figures"}`), then: "Use only these facts. Return
JSON {\"sentences\":[{\"text\":...,\"cites\":[ids]}]}. Return
{\"sentences\":[]} if the facts do not support the task." Parse it
tolerantly, the way `analyst_llm` does with code fences. An empty
`sentences` list returns `[]`, which means "not supported" and is not a
rejection.

- [ ] **Step 1: Write the failing tests**

One test per rule, plus the paths through `write`. All values are exact:

```python
F = [Fact("e1", "8-K filed Oct 21: export licence requirement for H20 chips", kind="filing"),
     Fact("m1", "NVDA -6.2%; S&P 500 -0.4%", figures={"ret": -6.2, "spx": -0.4}, kind="market"),
     Fact("c1", "Coverage: 14 articles from 9 outlets on NVDA and export rules", kind="coverage"),
     Fact("q1", "Quarter ended Jul 27, 2026: revenue +56% y/y", figures={"rev_yoy": 56.0}, kind="earnings_context"),
     Fact("t1", "Nvidia shares tumble as Washington tightens chip export rules", kind="source_text")]

def test_valid_explanation_passes():
    s = [Sentence("NVDA fell 6.2% after an 8-K disclosed a new export licence requirement.", ["e1", "m1"])]
    assert validate(s, F, max_sentences=2, max_chars=220) == []

def test_uncited_sentence_rejected():        # reasons contain "cites"
def test_unknown_cite_rejected():            # cite "zz" -> "cites"
def test_number_not_in_facts_rejected():     # "fell 7.5%" -> "numbers"
def test_number_within_tolerance_passes():   # "fell 6.24%" vs figure 6.2: off by 0.04 <= 0.05 -> []
def test_causal_word_on_earnings_context_rejected():   # "...because revenue grew 56%" citing q1 -> "no_cause_earnings"
def test_coverage_only_must_hedge():          # "fell because of export rules" citing c1 -> "hedge_coverage"
def test_coverage_only_hedged_passes():       # "Reports said export rules were tightened." citing c1 -> []
def test_copying_six_words_of_a_title_rejected():  # "shares tumble as Washington tightens chip" -> "no_copy"
def test_too_many_sentences_rejected():       # 3 with max 2 -> "shape"
def test_write_returns_none_without_a_model():  # complete=None -> None
def test_write_logs_rejection_and_returns_none(fake_ch):  # model returns an uncited sentence
def test_write_empty_sentences_means_unsupported():  # model returns {"sentences":[]} -> []
```

- [ ] **Step 2: Run the tests and confirm they fail**

Run: `python -m pytest tests/test_news_writer.py -q`
Expected: FAIL, because `src.news.writer` does not exist.

- [ ] **Step 3: Implement `src/news/writer.py`** to the interfaces and rules above.

`write(..., complete=None)` resolves the default with
`gemini_completion(NEWS_MODEL)` only when the caller passes the
`writer.DEFAULT` sentinel. Tests pass `None` to mean "no model".

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `python -m pytest tests/test_news_writer.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/news/writer.py tests/test_news_writer.py
git commit -m "feat(news): model writer with per-sentence citation and number validation"
```

---

### Task 3: Filing and earnings items from 8-Ks

**Files:**
- Create: `src/news/filings.py`
- Modify: `src/runtime.py` (runner), `src/scheduler.py` (`JOBS`),
  `src/api/health.py` (`SLA_MINUTES`)
- Test: `tests/test_news_filings.py`, plus additions to
  `tests/test_scheduler.py`

**Interfaces:**
- Consumes: Tasks 1 and 2; the `eightk_events` table; and the cached
  filing documents `eightk_classify` keeps (the same cache
  `refresh_headlines` reads; missing docs are fetched through
  `src.ingest.sec`).
- Produces, in `src/news/filings.py`:
  - `IMPORTANCE_BY_ITEM: dict[str, int]`:
    - 4: "1.03", "4.02"
    - 3: "2.02", "2.01", "2.06", "3.01", "1.05"
    - 2: "1.01", "2.05", "5.02"
    - 1: "8.01", "7.01", "2.03", "3.02"
    - every other item code: 0
  - `importance(items_text: str) -> int`: the maximum over the item
    codes found in the SEC wording; 0 when none are known.
  - `to_item(row: dict) -> Item`
    - `kind`: "earnings" when "2.02" is among the items, else "filing".
    - `id`: `item_id("sec", accession)`.
    - `title`: the SEC item wording.
    - `occurred_at`: `accepted_at`, or `filed` at 00:00 ET.
    - `author`: "sec".
    - `links`: one link, to the filing `url`.
    - `symbols`: every symbol of the CIK.
  - `summarise(item: Item, doc_text: str, complete, ch) -> str`:
    - one sentence of at most 160 characters, via `writer.write`;
    - the facts are a `source_text` excerpt (the first 6,000 characters)
      and a `filing` fact with the SEC wording;
    - returns "" when the writer returns None or [].
  - `run(ch, since: date, complete=writer.DEFAULT) -> int`: writes items
    not yet stored (or stored with an empty summary) and returns the count
    written.
- Job `news:filings`:
  `Schedule(hour=10, every_minutes=10, until_hour=24, weekdays=WEEKDAYS)`,
  plus a daily `news:filings-sweep` at `Schedule(hour=3, minute=0)` that
  covers the last 3 days. SLA: `news:filings-sweep` 36h.

- [ ] **Step 1: Write the failing tests**

```python
def test_importance_takes_the_highest_item():
    assert filings.importance("Results of Operations and Financial Condition · Financial Statements and Exhibits") == 3
    assert filings.importance("Non-Reliance on Previously Issued Financial Statements") == 4
    assert filings.importance("Submission of Matters to a Vote of Security Holders") == 0

def test_results_8k_becomes_an_earnings_item_with_sec_wording():
    it = filings.to_item(_row(items="Results of Operations and Financial Condition", symbols=["MU"]))
    assert (it.kind, it.author, it.title) == ("earnings", "sec", "Results of Operations and Financial Condition")
    assert it.links[0].url.startswith("https://www.sec.gov/")

def test_summary_never_contains_the_press_release_headline():
    # fake model echoes the release's first line -> no_copy rejection -> ""
def test_summary_empty_when_model_unavailable():
def test_run_is_idempotent(ch):   # two runs -> one row per accession
```

The test that `importance` maps the SEC wording to item codes needs the
wording-to-code table. Reuse the one `eightk.py` or `eightk_classify.py`
already holds if one exists; otherwise add `ITEM_CODES: dict[str, str]`
keyed by the SEC titles. Ledger whichever you pick.

In `tests/test_scheduler.py`, assert that `news:filings` and
`news:filings-sweep` are in `JOBS`, have runners, and that the sweep has
an SLA.

- [ ] **Step 2: Run the tests and confirm they fail**

Run: `python -m pytest tests/test_news_filings.py tests/test_scheduler.py -q`
Expected: the news tests fail with ImportError, and the scheduler
assertions fail.

- [ ] **Step 3: Implement `filings.py` and wire the jobs** (runner in `runtime.py` beside `_compute_market_fear_greed`).

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `python -m pytest tests/test_news_filings.py tests/test_scheduler.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/news/filings.py tests/test_news_filings.py tests/test_scheduler.py src/runtime.py src/scheduler.py src/api/health.py
git commit -m "feat(news): filing and earnings items from 8-Ks"
```

---

### Task 4: Macro releases (BLS, BEA, Fed, Treasury)

**Files:**
- Create: `src/news/macro.py`,
  `tests/fixtures/news/macro/` (saved agency responses: BLS JSON, BEA
  JSON, a Fed RSS file, a fiscaldata auctions JSON, and the BLS ICS
  calendar)
- Modify: `runtime.py`, `scheduler.py`, `health.py`, `.env.example`
  (`BLS_API_KEY`, `BEA_API_KEY`; names only)
- Test: `tests/test_news_macro.py`

**Interfaces:**
- Produces, in `src/news/macro.py`:
  - `RELEASES: dict[str, Release]`, keys cpi, payrolls, ppi, jolts, gdp,
    pce, fomc_statement, fomc_minutes and auction.
  - `@dataclass(frozen=True) Release(key: str, source: str, name: str, series: tuple[str, ...])`.
    The series are:
    - cpi: `CUSR0000SA0`, `CUSR0000SA0L1E`
    - payrolls: `CES0000000001`, `LNS14000000`
    - ppi: `WPSFD4`
    - jolts: `JTS000000000000000JOL`
    - gdp: BEA NIPA `T10101` line 1
    - pce: BEA `T20804` lines 1 and 25
  - `calendar(ch, start: date, end: date) -> list[Item]`: scheduled items,
    `meta.status="scheduled"`, with `occurred_at` at the scheduled time
    in UTC.
  - `parse_<key>(payload, scheduled: Item) -> Item | None`: a released
    item, or None when the period isn't out yet. The title comes from a
    template; `author` is "template".
  - `run(ch, now: datetime, fetch=httpx_get) -> int`: for each scheduled
    item due within the last 6 hours that is still scheduled, fetch,
    parse, and write the released item over it (same id).
  - `refresh_calendar(ch, today: date, fetch=httpx_get) -> int`: the next
    45 days, from:
    - the BLS ICS calendar;
    - BEA's release schedule;
    - the FOMC calendar page (statements at 14:00 ET, minutes at 14:00 ET
      three weeks later);
    - fiscaldata `upcoming_auctions`.
- Item ids: `item_id(source, f"{key}:{period}")`, so the scheduled and
  released versions share an id.

**Title templates** (exact; `{Month}` is the full month name; `{Qn YYYY}`
looks like "Q3 2026"):
- cpi: `CPI {mm:+.1f}% m/m, {yy:.1f}% y/y in {Month} (prior {pmm:+.1f}% m/m)`
- payrolls: `Payrolls {d:+,}k in {Month}, unemployment {u:.1f}% (prior {pd:+,}k)`
- ppi: `PPI final demand {mm:+.1f}% m/m in {Month} (prior {pmm:+.1f}%)`
- jolts: `Job openings {o:.2f}M in {Month} (prior {po:.2f}M)`
- gdp: `Real GDP {q:+.1f}% annualized in {Qn YYYY}, {estimate} estimate (prior {p:+.1f}%)`
- pce: `PCE prices {mm:+.1f}% m/m, core {cmm:+.1f}% m/m in {Month}`
- fomc_statement: `FOMC {holds|raises|cuts} target range {to|at} {lo:.2f}–{hi:.2f}%`
  - The range is parsed from "target range for the federal funds rate at
    X to Y percent". If it doesn't parse, the item is "FOMC statement
    released".
- fomc_minutes: `Minutes of the {Mon D} FOMC meeting released`
- auction: `{security_term} {security_type} auction: high yield {y:.3f}%, bid-to-cover {b:.2f}`

`meta.figures` holds every number used in the title.

**Jobs:**
- `news:macro`: `Schedule(hour=12, every_minutes=5, until_hour=21, weekdays=WEEKDAYS)`.
- `news:macro-calendar`: `Schedule(hour=6, minute=0)`, SLA 36h.
- `news:macro` gets no SLA: a day with no releases is normal.

- [ ] **Step 1: Write the failing tests**

Use the saved fixtures, not the network:

```python
def test_cpi_title_from_bls_payload():
    it = macro.parse_cpi(_fixture("bls_cpi.json"), _scheduled("cpi", "2026-09"))
    assert it.title == "CPI +0.3% m/m, 2.9% y/y in September (prior +0.4% m/m)"   # values from the fixture
    assert it.meta["status"] == "released" and it.author == "template" and it.source == "bls"

def test_period_not_out_yet_returns_none():          # fixture whose latest period is August
def test_scheduled_release_that_never_arrives_stays_scheduled(ch):   # Review Focus 3
    # fetch returns the previous period every time: after run(), the item is
    # still status=scheduled with no figures, and run() is retried next tick
def test_fomc_cut_parsed_from_statement_text():
    assert it.title == "FOMC cuts target range to 3.75–4.00%"
def test_fomc_unparseable_statement_falls_back():
def test_auction_title_from_fiscaldata():
def test_calendar_from_bls_ics_is_utc():              # 08:30 ET -> 12:30 UTC in EDT
def test_scheduled_and_released_share_an_id():
def test_bea_items_carry_bea_source():                # credits_for -> BEA notice
```

Fixture values are whatever the saved responses hold. Write the expected
titles from them, and record in the ledger where each fixture came from.

- [ ] **Step 2: Run the tests and confirm they fail**

Run: `python -m pytest tests/test_news_macro.py -q`
Expected: FAIL with ImportError.

- [ ] **Step 3: Implement `macro.py` and wire the jobs.**

Use httpx with the platform User-Agent. BLS API v2 takes `BLS_API_KEY`
when set. BEA needs `BEA_API_KEY`; without it the BEA releases stay
scheduled and log once.

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `python -m pytest tests/test_news_macro.py tests/test_scheduler.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/news/macro.py tests/test_news_macro.py tests/fixtures/news/macro src/runtime.py src/scheduler.py src/api/health.py .env.example
git commit -m "feat(news): macro calendar and releases from BLS, BEA, the Fed and Treasury"
```

---

### Task 5: GDELT geo and coverage items

**Files:**
- Create: `src/news/gdelt.py`, `tests/fixtures/news/gdelt/` (a
  lastupdate.txt, a small export CSV, and a small GKG CSV, trimmed from
  real files)
- Modify: `runtime.py`, `scheduler.py`, `health.py`
- Test: `tests/test_news_gdelt.py`

**Interfaces:**
- Produces, in `src/news/gdelt.py`:
  - `LASTUPDATE = "http://data.gdeltproject.org/gdeltv2/lastupdate.txt"`
  - `slots_due(last_done: datetime | None, now: datetime) -> list[datetime]`:
    the 15-minute slots after `last_done`, at most 8 hours back and none
    newer than `now - 15min`.
  - `geo_clusters(events: list[dict]) -> list[GeoCluster]`
    - Keep root events (`IsRootEvent=1`) with `EventRootCode` in
      {"16", "17", "18", "19", "20"} or `QuadClass=4`.
    - Cluster by (`Actor1CountryCode`, `Actor2CountryCode`,
      `EventRootCode`, UTC day).
    - Score is the sum of `NumArticles`; keep clusters with at least 3
      distinct source domains.
  - `@dataclass GeoCluster(key: str, day: date, countries: tuple[str, str], root_code: str, articles: int, urls: list[str])`
  - `GEO_THEMES = ("SANCTIONS", "ECON_TRADE_DISPUTE", "BLOCKADE", "ARMED_CONFLICT")`.
    GKG clusters by theme and day add to the candidates. Verify the theme
    names against GDELT's GKG theme list and ledger any corrections.
  - `aliases(profiles: list[tuple[str, int, str]]) -> dict[str, int]`
    - Input is (symbol, cik, name); output maps alias to CIK.
    - Lowercase, then strip the suffixes inc, corp, corporation, co, ltd,
      plc, holdings, group, sa, nv, ag, and "class a/b/c".
    - Keep an alias only if it has 2 or more tokens or 6 or more
      characters, isn't in `STOPLIST`, and maps to a single CIK.
  - `coverage(gkg_rows: list[dict], alias_map: dict[str, int], symbols_by_cik: dict[int, list[str]]) -> list[CoverageHit]`
    - Match `V2Organizations` names exactly against the aliases.
    - Keep one hit per (CIK, UTC day), with at least 2 distinct domains.
  - `@dataclass CoverageHit(cik: int, symbols: list[str], day: date, urls: list[str], titles: list[str])`.
    `titles` comes from GKG `Extras` `<PAGE_TITLE>`, as model input only.
  - `geo_item(c: GeoCluster, complete, ch) -> Item | None` and
    `coverage_item(h: CoverageHit, complete, ch) -> Item | None`
    - The model writes one line (≤140 characters) from the facts; titles
      go in as `source_text` facts.
    - At most 3 links, with distinct domains preferred. Each link has its
      domain and the GDELT seen time, and no title.
    - `source` is "gdelt"; `author` is "model".
    - Returns None when the writer rejects or returns nothing. No item is
      stored without our own line.
  - `run(ch, now: datetime, fetch=httpx_get, complete=writer.DEFAULT) -> int`
    - Processes the due slots and records each one in
      `news_gdelt_progress`.
    - Writes the top 3 geo clusters per day (re-ranked on each run, with
      ids `item_id("gdelt", cluster.key)`) and every coverage hit
      (`item_id("gdelt", f"cov:{cik}:{day}")`, rewritten as hits grow).
    - A missing file (404) is skipped and logged, not retried forever.
- Job `news:gdelt`: `Schedule(hour=0, every_minutes=15)`, SLA 3h.

- [ ] **Step 1: Write the failing tests**

```python
def test_slots_due_caps_at_eight_hours_and_skips_unpublished(): ...
def test_geo_keeps_conflict_roots_with_three_domains(): ...         # fixture: two clusters, one with 2 domains dropped
def test_alias_drops_short_names_and_keeps_distinct_ones():
    m = gdelt.aliases([("AAPL", 1, "Apple Inc"), ("APLE", 2, "Apple Hospitality REIT Inc"), ("A", 3, "Agilent Technologies Inc")])
    assert "apple" not in m                      # 1 token, 5 chars
    assert m["apple hospitality reit"] == 2 and m["agilent technologies"] == 3
def test_alias_shared_by_two_ciks_is_dropped():
    assert gdelt.aliases([("X", 1, "Acme Widgets Inc"), ("Y", 2, "Acme Widgets Corp")]) == {}
def test_share_classes_map_to_every_symbol_of_the_cik():          # Review Focus 2
    hits = gdelt.coverage(_gkg(org="alphabet"), {"alphabet": 1652044}, {1652044: ["GOOG", "GOOGL"]})
    assert hits[0].symbols == ["GOOG", "GOOGL"]
def test_coverage_needs_two_domains(): ...
def test_items_never_store_titles():
    it = gdelt.coverage_item(_hit(titles=["Nvidia shares tumble as rules tighten"]), _fake_model("Reports said ..."), None)
    assert "tumble" not in json.dumps(dataclasses.asdict(it))
def test_item_without_our_line_is_not_stored():                    # model unavailable -> None
def test_missing_file_is_skipped(): ...
def test_feed_items_credit_gdelt():                               # credits_for -> GDELT credit
```

- [ ] **Step 2: Run the tests and confirm they fail**

Run: `python -m pytest tests/test_news_gdelt.py -q`
Expected: FAIL with ImportError.

- [ ] **Step 3: Implement `gdelt.py` and wire the job.**

Stream the zip CSVs (tab-separated, no header; column positions from the
GDELT 2.0 codebooks) and keep only the columns used.

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `python -m pytest tests/test_news_gdelt.py tests/test_scheduler.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/news/gdelt.py tests/test_news_gdelt.py tests/fixtures/news/gdelt src/runtime.py src/scheduler.py src/api/health.py
git commit -m "feat(news): GDELT geo events and company coverage, our own lines only"
```

---

### Task 6: The earnings comment

**Files:**
- Create: `src/news/earnings_comment.py`
- Modify: `runtime.py`, `scheduler.py`, `health.py`
- Test: `tests/test_news_earnings_comment.py`,
  `tests/test_news_earnings_comment_chdb.py`

**Interfaces:**
- Consumes: Task 2; `financials_std` (quarterly rows for the fields
  `revenue`, `operating_income`, `net_income` and `eps_diluted`; confirm
  the quarterly `period_type` value and the operating-income field name
  in `src/transform/normalize.py`, and ledger them); and
  `company_guidance` (scope `quarter`, matching `fiscal_year` and
  `fiscal_quarter`).
- Produces, in `src/news/earnings_comment.py`:
  - `STALE_DAYS = 120`
  - `@dataclass QuarterFacts(symbol, period_end: date, filed: date, fy: int, fq: int, values: dict[str, float], year_ago: dict[str, float], prior: dict[str, float], guidance: dict[str, tuple[float, float]])`
  - `latest_quarter(ch, symbol: str) -> QuarterFacts | None`
  - `facts(q: QuarterFacts) -> list[Fact]`:
    - y/y growth for each field, in percent to 1 decimal;
    - operating margin and its change in points;
    - against guidance: "above", "within" or "below" the range, with the
      range itself.
    - Every fact is `kind="earnings_context"`.
  - `lead(q: QuarterFacts, today: date) -> str`, deterministic:
    - `"Quarter ended {Mon D, YYYY} (filed {Mon D, YYYY}): "`;
    - when `(today - period_end).days > 120`, the comment also ends with
      `" These figures are more than 120 days old."`
  - `comment(q, today, complete, ch) -> str | None`: the lead, then 2–3
    model sentences (≤220 characters each), then the stale tail. None when
    the writer returns None or [].
  - `run(ch, today: date, symbols: list[str] | None = None, complete=writer.DEFAULT) -> int`:
    - writes a comment for each symbol whose latest `period_end` has no
      stored row;
    - skips funds (`fund_tickers`);
    - with `symbols=None`, covers every symbol with a quarterly
      `financials_std` row in the last 400 days.
- Job `news:earnings-comment`: `Schedule(hour=11, minute=0)`, SLA 36h. It
  is also called for the symbol from `filings.run` when an earnings item
  lands.

- [ ] **Step 1: Write the failing tests**

```python
def test_lead_names_quarter_and_filing_date():
    assert earnings_comment.lead(_q(period_end=date(2026, 7, 27), filed=date(2026, 8, 26)), date(2026, 10, 22)) \
        == "Quarter ended Jul 27, 2026 (filed Aug 26, 2026): "
def test_old_quarter_says_so():          # period_end 2026-05-31, today 2026-10-22 -> 144 days -> tail present
def test_facts_compute_growth_and_margin():   # revenue 46.7 vs 30.0 -> "+55.7%"; margin points
def test_guidance_position():            # revenue 46.7, range (45.5, 47.5) -> "within"
def test_comment_never_causal():         # fake model says "shares fell because revenue..." -> rejected -> None
def test_funds_skipped(ch):
def test_rerun_writes_nothing_new(ch):
```

- [ ] **Step 2: Run the tests and confirm they fail**

Run: `python -m pytest tests/test_news_earnings_comment*.py -q`
Expected: FAIL with ImportError.

- [ ] **Step 3: Implement the module and wire the job and the hook from `filings.run`.**

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `python -m pytest tests/test_news_earnings_comment*.py tests/test_news_filings.py tests/test_scheduler.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/news/earnings_comment.py tests/test_news_earnings_comment*.py src/news/filings.py src/runtime.py src/scheduler.py src/api/health.py
git commit -m "feat(news): earnings comment on the latest quarter, dated and never causal"
```

---

### Task 7: Moves, why-it-moved, movers and fund lines

**Files:**
- Create: `src/news/moves.py`
- Modify: `runtime.py`, `scheduler.py`, `health.py`
- Test: `tests/test_news_moves.py`, `tests/test_news_moves_chdb.py`

**Interfaces:**
- Consumes: Tasks 1, 2 and 6; `eod_bars` (`adj_close`; `^GSPC` for the
  index); `business_peers` (top 10 by similarity); `market_snapshot`
  (`market_cap`, latest row per symbol, for the 500 largest); and
  `fund_tickers`.
- Produces, in `src/news/moves.py`:
  - `MIN_SESSIONS = 61`, `SIGMA_MULT = 2.0`, `MIN_ABS_RET = 0.03`,
    `MACRO_SPX_MIN = 0.01`, `PRICE_SOURCE = "yahoo"`
  - `@dataclass MoveStats(symbol: str, session: date, ret: float, sigma60: float, spx_ret: float, peer_ret: float | None, peers_n: int)`,
    with property `large`
  - `move_stats(symbol, session, closes: list[float], spx: list[float], peers: dict[str, list[float]]) -> MoveStats | None`
    - None when there are fewer than `MIN_SESSIONS` closes.
    - Returns are simple close-to-close.
    - `sigma60` is the population standard deviation of the 60 returns
      before the session.
    - `peer_ret` is the median over peers that have the session.
  - `market_explains(m: MoveStats) -> bool`: the peer median (or the S&P
    500 when there are no peers) has the same sign as the move and at
    least half its size.
  - `candidates(ch, m: MoveStats, prev_close_at: datetime, until: datetime) -> list[Fact]`:
    - the stock's filing, earnings and coverage items in the window;
    - macro items that day, only when |spx_ret| ≥ `MACRO_SPX_MIN`;
    - one `market` fact giving the move, the S&P 500 and the peer median,
      with figures in percent to 1 decimal.
  - `no_cause_sentence(m: MoveStats) -> str`, exactly:
    `"No filing, release or report in our sources explains {Weekday}'s {abs:.1f}% {rise|drop}."`
  - `why(ch, m: MoveStats, now: datetime, complete, prior: dict | None) -> dict | None`. It is a row for `news_why`, built in this order:
    1. **No candidate items and the market doesn't explain the move:**
       `explained=0`, with the no-cause sentence (no model call).
    2. **No candidate items, but the market does:** the model writes from
       the market fact alone.
    3. **Candidate items:** the model writes 1–2 sentences, ≤220
       characters each.
    4. **The model returns []:** `explained=0` with the no-cause sentence.
    5. **The model returns None (no model, or rejected):** keep `prior`
       when given, else return None, so the why is null.
  - `fund_line(symbol, session, closes, spx) -> str`, exactly:
    `"{SYM} {r:+.1f}% vs S&P 500 {s:+.1f}% on {Mon D}."` (no model).
  - `movers(stats: list[MoveStats], n: int = 5) -> tuple[list[MoveStats], list[MoveStats]]`
    returns the top gainers and the top losers.
  - `run(ch, now: datetime, mode: str, complete=writer.DEFAULT) -> int`,
    where `mode` is "close" or "premarket":
    - **close:** the last completed `^GSPC` session.
      - why for every large mover in the 500;
      - why for each top-5 mover even if not large;
      - a fund line for each fund in `fund_tickers` that has bars.
    - **premarket:** recompute only the symbols with a new item since
      their row was written.
- Jobs:
  - `news:why`: `Schedule(hour=23, minute=15, weekdays=WEEKDAYS)`, after
    `ingest:eod` at 22:30.
  - `news:why-premarket`: `Schedule(hour=12, minute=15, weekdays=WEEKDAYS)` (Mon–Fri mornings, so Monday picks up Friday's session).
  - SLA `news:why`: 96h.
- Fund lines are stored in `news_why` with `explained=0` and the line as
  the single sentence (cites `[]`), and `large=0`. The route tells funds
  apart through `fund_tickers`.

- [ ] **Step 1: Write the failing tests**

```python
def test_large_needs_both_thresholds():
    assert _stats(ret=-0.062, sigma=0.025).large           # 2.48 sigma, 6.2%
    assert not _stats(ret=-0.029, sigma=0.010).large       # 2.9 sigma but < 3%
    assert not _stats(ret=-0.05, sigma=0.03).large         # 5% but 1.67 sigma
def test_too_little_history_returns_none():                  # Review Focus 1: 60 closes -> None
def test_peer_median_explains_sector_move():                 # NVDA -6.2, peers median -5.0 -> True
def test_no_cause_sentence_exact():
    assert moves.no_cause_sentence(_stats(session=date(2026, 10, 20), ret=-0.062)) \
        == "No filing, release or report in our sources explains Tuesday's 6.2% drop."
def test_8k_night_before_is_explained_and_linked():          # fake model cites the filing fact
def test_nothing_found_says_so_without_calling_the_model():  # complete raises if called
def test_model_unavailable_keeps_prior_or_null():            # Review Focus 4
def test_macro_only_offered_when_market_moved():             # spx -0.4% -> no macro facts
def test_fund_line_exact():
    assert moves.fund_line("QQQ", date(2026, 10, 20), _closes(-0.021), _closes(-0.004)) == "QQQ -2.1% vs S&P 500 -0.4% on Oct 20."
def test_movers_top_five_each_way():
def test_rerun_same_session_one_row(ch):                     # Review Focus 5
def test_rows_record_price_source(ch):                       # price_source == "yahoo"
```

- [ ] **Step 2: Run the tests and confirm they fail**

Run: `python -m pytest tests/test_news_moves*.py -q`
Expected: FAIL with ImportError.

- [ ] **Step 3: Implement `moves.py` and wire the jobs.**

Session times come from zoneinfo "America/New_York". `prev_close_at` is
16:00 ET on the session before. `until` is `now`.

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `python -m pytest tests/test_news_moves*.py tests/test_scheduler.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add src/news/moves.py tests/test_news_moves*.py src/runtime.py src/scheduler.py src/api/health.py
git commit -m "feat(news): why-it-moved, movers and fund lines"
```

---

### Task 8: API routes, licensing and docs

**Files:**
- Create: `src/api/routes/news.py`
- Modify: `src/api/main.py` (include the router with prefix `/v1`, tag
  `news`), `src/api/models.py`, `src/api/licensing.py`, `docs/api.md`
- Test: `tests/test_news_route.py`

**Interfaces:**
- Consumes: `items.read_items`, `items.credits_for`, the `news_why` and
  `news_earnings_comment` tables, `fund_tickers`, and
  `licensing.servable_dataset`.
- Produces:
  - **`licensing.NON_REDISTRIBUTABLE["news_prices"]`**, in the existing
    entry shape:
    - license "Vendor EOD terms (Yahoo Finance ToS)";
    - reason "Move sizes, rankings and fund comparisons are computed from
      scraped end-of-day bars";
    - attribution "Derived from delayed vendor EOD data".
  - **Models:**
    - `NewsLink{url, domain, at}`
    - `NewsItem{id, kind, symbols, occurred_at, title, summary, source, links, importance, author}`
      (`meta` is served as `figures` and `status` for macro items only)
    - `WhySentence{text, cites}`
    - `Why{session, ret, spx_ret, peer_ret, large, explained, sentences: list[WhySentence]}`
    - `EarningsComment{period_end, filed, text}`
    - `NewsResponse{symbol, kind: "company" | "fund", why: Why | None, fund_line: str | None, earnings_comment: EarningsComment | None, items: list[NewsItem], credits: list[str], withheld: list[str]}`
    - `Mover{symbol, ret, why: Why | None}`
    - `MarketNewsResponse{session, gainers: list[Mover] | None, losers: list[Mover] | None, macro: list[NewsItem], geo: list[NewsItem], credits, withheld}`
    - `MacroResponse{items: list[NewsItem], credits}`
  - **`GET /v1/news/market`**, declared **before** `/news/{symbol}`:
    - `macro` covers today's and the next session's items;
    - `geo` covers the top 3 from the last 24h.
  - **`GET /v1/news/macro?from=&to=`**: dates, at most 400 days apart,
    else 422.
  - **`GET /v1/news/{symbol}?limit=50`** (`le=200`):
    - **Company:** why, the earnings comment, and items. Macro items for
      that day are merged in only when `why.spx_ret` is at least 1% in
      size.
    - **Fund:** `fund_line`, plus that day's macro and the last 24h of
      geo, with no coverage.
  - **Withholding:** when `servable_dataset(plan, "news_prices")` is
    false, these are null: why, fund_line, gainers and losers. `withheld`
    lists `["why_it_moved", "movers", "fund_line"]` as they apply, and
    the response is a 200, never a 403.
  - **Credits:** every response carries `credits_for` of the items it
    returns, plus `CREDITS["sec"]` whenever an earnings comment is
    present.
  - Responses are cached through `_cached` for 60 seconds.

- [ ] **Step 1: Write the failing tests** (following the style of `test_market_fear_greed_route.py`)

```python
def test_company_news_internal_plan_gets_why(client_internal): ...
def test_company_news_pro_plan_withholds_price_parts(client_pro):
    r = client_pro.get("/v1/news/NVDA").json()
    assert r["why"] is None and "why_it_moved" in r["withheld"]
    assert r["earnings_comment"] and r["items"]
def test_market_route_not_shadowed_by_symbol_route(client_internal):
    assert client_internal.get("/v1/news/market").json().get("session")
def test_fund_page_shape(client_internal):          # QQQ -> kind fund, fund_line, no coverage items
def test_gdelt_item_carries_gdelt_credit(client_pro):
def test_bea_item_carries_bea_notice(client_pro):
def test_no_jev_field_served(client_internal):
    body = client_internal.get("/v1/news/NVDA").text
    for f in ("price_relevance", "event_confidence", "event_probabilities", "has_guidance"):
        assert f not in body
def test_macro_range_capped(client_internal):       # 401 days -> 422
def test_symbol_without_news_is_empty_not_404(client_internal):
```

- [ ] **Step 2: Run the tests and confirm they fail**

Run: `python -m pytest tests/test_news_route.py -q`
Expected: FAIL with 404 on the routes.

- [ ] **Step 3: Implement the router, models and licensing entry, and add a `docs/api.md` section** ("News") with the three endpoints, the withholding rule, and the credits.

- [ ] **Step 4: Run the tests and confirm they pass, then run the full suite**

Run: `python -m pytest tests/test_news_route.py -q && python -m pytest -q > .superpowers/sdd/news-suite.txt 2>&1; tail -3 .superpowers/sdd/news-suite.txt`
Expected: the route tests pass. The full suite is green: 1,567 tests
before this plan, plus the new ones, and no new failures.

- [ ] **Step 5: Commit**

```bash
git add src/api/routes/news.py src/api/main.py src/api/models.py src/api/licensing.py docs/api.md tests/test_news_route.py
git commit -m "feat(api): /v1/news endpoints with price-derived parts withheld from resellable plans"
```

---

### Task 9: Backfill CLI and go-live

**Files:**
- Create: `src/news/__main__.py`
- Test: `tests/test_news_cli.py`

**Interfaces:**
- `python -m src.news backfill filings --days 90`: runs `filings.run`
  from `today - 90` in 10-day chunks, at ≤10 SEC requests per second.
- `python -m src.news backfill macro --months 12`: runs
  `macro.refresh_calendar` and `macro.run` over historical periods
  (BLS and BEA series history; FOMC from the calendar pages; auctions from
  fiscaldata).
- `python -m src.news backfill earnings-comments`: runs
  `earnings_comment.run(symbols=None)`.
- `python -m src.news why --session YYYY-MM-DD`: runs `moves.run` for one
  past session, for checking.
- There is no GDELT backfill.

- [ ] **Step 1: Write the failing test**

Check argument parsing and dispatch with the runners monkeypatched:
`backfill filings --days 90` calls `filings.run` with `since=today-90`,
in 9 chunks.

- [ ] **Step 2: Run the test and confirm it fails**

Run: `python -m pytest tests/test_news_cli.py -q`
Expected: FAIL.

- [ ] **Step 3: Implement `__main__.py`.**

- [ ] **Step 4: Run the test and confirm it passes; then run the full suite**

Expected: green.

- [ ] **Step 5: Commit.**

- [ ] **Step 6: Go-live. STOP and ask the user first.**

Then, with their go-ahead:
1. Merge into main locally (no push).
2. Build images from a clean detached worktree.
3. Run `migrate`.
4. `docker compose up -d --no-build --no-deps api`.
5. Set `BLS_API_KEY` and `BEA_API_KEY` if the user provides them.
6. Run the three backfills inside the api container.
7. Check `/v1/news/NVDA`, `/v1/news/market` and `/v1/news/macro` on an
   internal key and a pro key. Use no credentials beyond what the
   container already holds.
8. Restarting the scheduler, to pick up the new jobs, needs its own
   go-ahead. It also has to wait for e5's guidance backfill.
