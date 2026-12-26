"""Container wiring: bind scheduler job names to real callables + a job_runs
recorder. Kept separate from `scheduler.py` so the scheduler core stays pure and
free of DB/network imports. The `scheduler` container's entrypoint builds the
clients, calls `default_runners`, and hands both to `scheduler.LaneQueue`.
"""
from __future__ import annotations

import os
import time
from collections.abc import Callable
from datetime import UTC, date, datetime

import pyarrow.parquet as pq

from src.scheduler import FAST_LANE, JOBS, LIVE_LANE, Recorder, Runner


def _today() -> str:
    return datetime.now(UTC).date().isoformat()


def pg_recorder(conn) -> Recorder:
    from src.db import pg

    def record(job: str, run_date: date, status: str,
               rows: int | None, message: str | None) -> None:
        pg.record_job_run(conn, job, run_date, status, rows, message)

    return record


# --- runners (each returns a row count) -------------------------------------

def _ingest_symbols(pg_conn) -> int:
    from src.db import pg
    from src.ingest.symbols import fetch_symbols

    return pg.upsert_symbols(pg_conn, fetch_symbols())


def _fx():
    """EUR-referenced rate table for translating foreign filings into USD.

    Best-effort: a missing table must not stop an ingest. Without it the
    normalizer skips non-USD filers, which is what it did before FX existed.
    """
    try:
        from src.cli import _ch_client
        from src.transform.fx import load_from_clickhouse
        return load_from_clickhouse(_ch_client())
    except Exception as exc:  # noqa: BLE001
        print(f"[ingest] FX rates unavailable, foreign filers will be skipped: "
              f"{str(exc).splitlines()[0][:90]}", flush=True)
        return None


#: Beyond this gap since the last good run, the daily indexes are not worth
#: walking: the full scan is the safer read.
_INCREMENTAL_MAX_DAYS = 14


#: How far back a full scan looks for filings companyfacts has not taken in.
SUPPLEMENT_LOOKBACK_DAYS = 200


def _only_changed_filers(pg_conn, symbols: list[dict], as_of: str) -> tuple[list[dict], dict | None]:
    """Narrow the nightly companyfacts sweep to filers the EDGAR daily index
    shows filing since the last successful run, and return those filings.

    The sweep used to request companyfacts for every symbol (~10,000 requests,
    ~17 GB) and discard the unchanged ones afterwards. Sundays, a first run, a
    long gap, or an unreadable index all fall back to the full list, so a form
    outside `XBRL_FORMS` is still picked up within a week.

    The filings come back too, so the ingest can read any that companyfacts has
    not taken in straight from the filing (see filing_xbrl). A full scan looks
    back SUPPLEMENT_LOOKBACK_DAYS for them.
    """
    from datetime import date, timedelta

    from src.db import pg
    from src.ingest.edgar import periodic_filings

    today = date.fromisoformat(as_of)
    full = (symbols, None)
    last = pg.last_success_map(pg_conn).get("ingest:edgar")
    since = None if last is None else last.date() - timedelta(days=1)  # overlap: the index is cut nightly
    if (today.weekday() == 6 or os.environ.get("EDGAR_FULL_SCAN") == "1" or since is None
            or (today - since).days > _INCREMENTAL_MAX_DAYS):
        print("[edgar] full scan", flush=True)
        filings = periodic_filings(today - timedelta(days=SUPPLEMENT_LOOKBACK_DAYS), today)
        return symbols, filings
    filings = periodic_filings(since, today)
    if filings is None:
        print("[edgar] daily index unreadable; full scan", flush=True)
        return full
    narrowed = [s for s in symbols if str(s["cik"]).zfill(10) in filings]
    print(f"[edgar] incremental since {since}: {len(narrowed):,} of {len(symbols):,} "
          f"symbols filed", flush=True)
    return narrowed, filings


def _ingest_edgar(pg_conn, as_of: str) -> int:
    from src.db import pg
    from src.ingest.edgar import ingest_fundamentals

    symbols = pg.all_symbols(pg_conn)          # ticker + cik
    state = pg.ingest_state_map(pg_conn)       # last-filed watermark per symbol
    narrowed, supplements = _only_changed_filers(pg_conn, symbols, as_of)
    fetch = None
    if len(narrowed) == len(symbols) and os.environ.get("EDGAR_BULK", "1") == "1":
        # A full scan reads the nightly bulk archive: one request, not ~10,000.
        from src.ingest.edgar import bulk_companyfacts
        try:
            fetch = bulk_companyfacts()
        except Exception as exc:  # noqa: BLE001 - fall back to the per-company API
            print(f"[edgar] bulk archive unavailable, per-company fetch: {exc}", flush=True)
    rows, changed, new_state = ingest_fundamentals(narrowed, as_of, state, fx=_fx(), fetch=fetch,
                                                   supplements=supplements)
    pg.set_ingest_state(pg_conn, list(new_state.items()))
    return rows


#: Silver datasets the real-time poller writes for a company's own filings.
FUNDAMENTALS_DATASETS = frozenset({"financials_std", "proforma_revenue"})

#: The ownership datasets the poller loads; each refreshes only the metrics
#: that read it (`compute.ownership_metric_ids`).
OWNERSHIP_DATASETS = ("insider_transactions", "institutional_holdings", "activist_positions")

#: The poller recomputes the 13F family at most this often, in seconds.
#:
#: Its flows join 18M holdings rows to themselves, 50-60 s and up to 4 GiB a
#: metric, and a weekday brings a 13F nearly every poll: on 9 November 2026
#: the family ran ~240 times in a week and the five-minute lane fell 10-20
#: minutes behind itself. A quarter's holdings move little within half an
#: hour; the nightly compute:metrics recomputes everything regardless.
INSTITUTIONAL_REFRESH_S = int(os.environ.get("REALTIME_13F_REFRESH_S", "1800"))

#: When this process last refreshed the 13F family (monotonic), and whether a
#: 13F loaded since still waits for it. In memory: a restart forgets a waiting
#: refresh, and the nightly run is what then covers it.
_institutional = {"at": None, "pending": False}


def _refresh_ownership(ch_client, as_of: str, datasets) -> None:
    """Recompute the ownership metrics a poll's datasets feed: Form 4 the
    insider family, 13D/G the activist one, 13F the institutional one, which
    waits out INSTITUTIONAL_REFRESH_S and then runs, on whichever poll comes
    next, for every 13F loaded meanwhile."""
    from src.load import compute

    touched = {d for d in datasets if d in OWNERSHIP_DATASETS}
    if "institutional_holdings" in touched:
        _institutional["pending"] = True
    touched.discard("institutional_holdings")
    last = _institutional["at"]
    due = last is None or time.monotonic() - last >= INSTITUTIONAL_REFRESH_S
    if _institutional["pending"] and due:
        touched.add("institutional_holdings")
    if not touched:
        return
    ids = compute.ownership_metric_ids(datasets=touched)
    written: set[str] = set()
    try:
        compute.materialize(ch_client, as_of=as_of, metrics=ids, produced=written)
    finally:
        if "institutional_holdings" in touched:
            # Waits a full interval either way; a metric that failed keeps
            # the refresh pending for the next one.
            institutional = set(compute.ownership_metric_ids(datasets=["institutional_holdings"]))
            _institutional["at"] = time.monotonic()
            _institutional["pending"] = not institutional <= written


def _ingest_realtime(pg_conn, as_of: str, ch_client=None) -> int:
    """Poll EDGAR's live feed and ingest anything new since the last poll, then —
    when a ClickHouse client is available — load the fresh partitions and recompute
    metrics for just the affected symbols. That closes the loop: served metrics, not
    only raw filings, update minutes after a filing. Returns filings ingested."""
    from src.db import pg
    from src.ingest import realtime
    from src.ingest.activist import ingest_activist_filings
    from src.ingest.edgar import ingest_fundamentals
    from src.ingest.form4 import ingest_insider_filings
    from src.ingest.thirteenf import drop_superseded, ingest_institutional_filings
    from src.load import clickhouse, compute

    forms = [f.strip() for f in os.environ.get(
        "REALTIME_FORMS", "10-Q,10-K,4,13F-HR,SC 13D,SCHEDULE 13D,SCHEDULE 13G").split(",")
        if f.strip()]
    count = int(os.environ.get("REALTIME_COUNT", "100"))

    # Parts this poll writes are newer than this; only they are loaded below.
    poll_started = time.time()
    seen: set[str] = set()
    filings: list[dict] = []
    for form in forms:
        filings += realtime.fetch_since_seen(form, seen, count,
                                             lookup=lambda accs: pg.seen_among(pg_conn, accs))
    fresh = realtime.new_filings(filings, seen)
    if not fresh:
        if ch_client is not None and _institutional["pending"]:
            _refresh_ownership(ch_client, as_of, [])  # a 13F refresh that came due
        return 0

    buckets = realtime.route(fresh)
    cmap = pg.cusip_map(pg_conn)
    ingested: list[dict] = []
    datasets: list[str] = []          # silver partitions written this poll
    dirty: set[str] = set()           # symbols whose metrics must be recomputed
    restated: list[tuple[int, str]] = []  # 13F quarters a restatement now stands for

    if buckets["fundamentals"]:
        # companyfacts is full-history and keyed by CIK, so re-fetching the filer
        # picks up the just-filed period. Map CIK -> ticker where we know it.
        by_cik = {str(s["cik"]).zfill(10): s["ticker"] for s in pg.all_symbols(pg_conn)}
        syms = [{"cik": f["cik"], "ticker": by_cik.get(f["cik"], "")}
                for f in buckets["fundamentals"] if by_cik.get(f["cik"])]
        latest: dict[str, str] = {}
        if syms:
            _, changed, latest = ingest_fundamentals(syms, as_of, state={}, fx=_fx())  # force refresh
            dirty.update(changed)
            datasets += ["financials_std", "proforma_revenue"]
        # Read only when the companyfacts fetched reaches the filing's date.
        # The feed lists a filing minutes before the SEC adds it to
        # companyfacts: ServiceNow's Q3 10-Q, accepted at 21:12 UTC, was read
        # a minute later without its quarter and marked seen, so the quarter
        # waited for the 03:00 nightly. Retried each poll until it appears;
        # from the next day on it is left to the nightly ingest.
        def read(f: dict) -> bool:
            ticker = by_cik.get(f["cik"])
            return (not ticker or (latest.get(ticker) or "") >= (f.get("filed") or "")
                    or (f.get("filed") or "") < as_of)
        ingested += [f for f in buckets["fundamentals"] if read(f)]

    for dataset, fn in (("insider_transactions", ingest_insider_filings),
                        ("institutional_holdings", ingest_institutional_filings),
                        ("activist_positions", ingest_activist_filings)):
        batch = buckets[dataset]
        if not batch:
            continue
        # Only the filings actually read are marked seen; a failed fetch is
        # retried on the next poll or by the daily window.
        read: list[dict] = []
        if dataset == "insider_transactions":
            fn(batch, as_of=as_of, done=read, aliases=_issuer_tickers(pg_conn))
            batch = read
        elif dataset == "institutional_holdings":
            fn(batch, cusip_map=cmap, as_of=as_of, done=read, restated=restated)
            batch = read
        else:
            fn(batch, cusip_map=cmap, as_of=as_of)
        datasets.append(dataset)
        ingested += batch

    pg.mark_seen(pg_conn, ingested)

    if ch_client is not None and (datasets or _institutional["pending"]):
        # Read before the load: the restated rows land after it.
        since = (ch_client.query("SELECT toString(now())").result_rows[0][0]
                 if restated else None)
        for dataset in datasets:
            try:
                clickhouse.load(ch_client, dataset, as_of, newer_than=poll_started)
            except FileNotFoundError:
                continue
        # A restatement replaces its quarter's earlier report whole: the
        # positions it leaves out are sold, not still held.
        if since:
            drop_superseded(ch_client, restated, since)
        # Ownership metrics are universe-wide as-of snapshots, so they can't be
        # refreshed per-symbol — but they must NOT trigger a full rebuild either:
        # this runs every 5 minutes, and the full path truncates metric_values,
        # leaving the serving table empty for the length of each rebuild. Refresh
        # just the ownership metric ids instead; fundamentals stay per-symbol.
        # Only the family a dataset feeds: any Form 4 used to recompute every
        # 13F flow for every symbol and quarter (`_refresh_ownership`).
        try:
            _refresh_ownership(ch_client, as_of, datasets)
            if dirty:
                compute.materialize(ch_client, as_of=as_of, symbols=sorted(dirty))
        except Exception as exc:
            # The ingest is loaded and its filings marked seen, so failing the
            # run loses nothing; recording it `ok` hid the gap until the
            # nightly compute filled it.
            raise RuntimeError(f"ingested {len(ingested)} filing(s), then compute failed: "
                               f"{str(exc).splitlines()[0][:200]}") from exc

    return len(ingested)


def _archive_bronze() -> list:
    from src.load.bronze_archive import archive_bronze

    return archive_bronze()


def _earnings_flash(ch_client, pg_conn, as_of: str, *, sweep: bool = False) -> int:
    from src.ingest import earnings_flash

    if sweep:
        return earnings_flash.sweep(ch_client, pg_conn, as_of)
    return earnings_flash.poll(ch_client, pg_conn, as_of)


#: The 6-K job's share of the slow lane (`sixk_results.run`).
SIXK_BUDGET_S = 45 * 60


def _sixk_results(ch_client, as_of: str) -> int:
    """Foreign filers' quarters from their 6-Ks (ingest/sixk_results.py)."""
    import os

    from src.ingest import sixk_results
    from src.transform.fx import load_from_clickhouse

    return sixk_results.run(ch_client, load_from_clickhouse(ch_client), as_of, os.environ.get("DATA_DIR", "./data"),
                            budget_s=SIXK_BUDGET_S)


def _ingest_iex_hist(as_of: str) -> int:
    """IEX bars for every recent session not yet in silver, oldest first:
    the previous one on a normal day, more after a day the job did not run
    (ingest/iex_hist.py). A holiday has no file and stays missing, cheaply.

    A day that fails does not stop the days after it; the run then fails
    naming it, and the next run fetches it again. A day written to silver
    whose load failed is loaded again first: written, it is no longer missing."""
    from datetime import date

    from src.ingest import iex_hist

    today = date.fromisoformat(as_of)
    total = 0
    failed: list[str] = []
    try:
        total += iex_hist.load_unloaded(today)
    except Exception as exc:  # noqa: BLE001 - the fetch still runs; load:all retries too
        print(f"[iex-hist] retry of unloaded days: {str(exc)[:160]}", flush=True)
        failed.append("unloaded days")
    for d in iex_hist.missing_sessions(today, iex_hist.ingested()):
        try:
            total += iex_hist.ingest_and_load(d)
        except Exception as exc:  # noqa: BLE001 - the other sessions still run
            print(f"[iex-hist] {d}: {str(exc)[:160]}", flush=True)
            failed.append(d)
    if failed:
        raise RuntimeError(f"{total} rows; sessions failed: {', '.join(failed)}")
    return total


#: Share of the universe a price run must hold to count as done. Below it the
#: job fails, so the scheduler runs it again and it resumes where it stopped.
EOD_MIN_COVERAGE = 0.9


def _by_dollar_volume() -> list[str]:
    """Symbols by recent dollar volume, largest first; empty without ClickHouse."""
    try:
        rows = lazy_ch_client().query(
            "SELECT symbol FROM eod_bars WHERE dt >= today() - 30 "
            "GROUP BY symbol ORDER BY avg(close * volume) DESC").result_rows
    except Exception as exc:  # noqa: BLE001 - only the order is lost
        print(f"[eod] no volumes to order by: {str(exc).splitlines()[0][:90]}", flush=True)
        return []
    return [r[0] for r in rows]


def _ingest_eod(pg_conn) -> int:
    """The latest session's bars. A run cut short keeps what it fetched, then
    fails: on 18 December 2026 one that stopped at IDX was recorded ok with
    3,498 of ~14,500 symbols priced, and NVDA, MSFT and SPY were not among them.
    The most traded symbols go first, so a short run misses the least."""
    from src.ingest import eod

    universe = eod_universe(pg_conn)
    known = set(universe)
    first = [s for s in dict.fromkeys([*MARKET_SERIES, *_by_dollar_volume()]) if s in known]
    ahead = set(first)
    scraper = eod.EodScraper(first + [s for s in universe if s not in ahead])  # EOD_PROVIDER env
    session = eod.session_date(eod._utcnow())
    # A day cut short before its silver was written: what it fetched is parsed.
    # Its other symbols need no fetch, each payload below covering ten days.
    for day in scraper.unfinished(session):
        scraper.write_silver(scraper.parse(scraper.bronze_dir(day)), day)
    silver = scraper.run(session)
    if scraper.missing > len(universe) * (1 - EOD_MIN_COVERAGE):
        raise RuntimeError(f"eod {session}: {len(universe) - scraper.missing} of {len(universe)} "
                           "symbols; the next run resumes")
    return pq.read_metadata(silver).num_rows


_TICKER = __import__("re").compile(r"[A-Z0-9.-]{1,10}")

#: The index series the market Fear & Greed reads (transform/market_fear_greed.py):
#: the S&P 500 and the VIX under Yahoo's own names, and the stock and Treasury
#: ETFs behind its safe-haven signal. None is a registrant, so none is in the
#: symbols master.
MARKET_SERIES = ("^GSPC", "^VIX", "SPY", "IEF")


def eod_universe(pg_conn, ch_client=None) -> list[str]:
    """Tickers the daily EOD ingest prices: the symbols master plus exchange-traded funds.

    The master comes from SEC's company ticker list, which names registrants. An
    ETF that is one series of a multi-fund trust is not a registrant: VOO, VTI,
    IWM, SCHD, SOXQ, VT and ~5,600 others were never priced, so any portfolio
    holding them lost those positions from its risk statistics. SEC's fund list
    (`fund_tickers`) carries them, alongside ~23,000 mutual-fund share classes
    that trade once a day at NAV; those follow the five-letter-ending-in-X
    convention and are left out.

    Both SEC lists trail new listings by weeks, so the exchanges' own symbol
    directories are added too (`symbols.fetch_exchange_listed`).
    """
    from src.db import pg
    from src.ingest import symbols

    tickers = {s["ticker"] for s in pg.all_symbols(pg_conn)}
    try:
        tickers |= set(symbols.fetch_exchange_listed())
    except Exception as exc:  # noqa: BLE001 - SEC's lists alone still price nearly everything
        print(f"[eod] exchange symbol directories unavailable: {exc}", flush=True)
    try:
        ch = ch_client or lazy_ch_client()
        rows = ch.query("SELECT ticker FROM fund_tickers WHERE NOT match(ticker, '^[A-Z]{4,5}X$')").result_rows
        # SEC's fund list carries placeholders ("N/A"); a ticker is letters,
        # digits, dots and dashes, and a slash would become a path on disk.
        tickers |= {r[0] for r in rows if r[0] and _TICKER.fullmatch(r[0])}
    except Exception as exc:  # noqa: BLE001 - the master alone still prices stocks
        print(f"[eod] fund tickers unavailable, pricing the master only: {exc}", flush=True)
    return sorted(tickers | set(MARKET_SERIES))


def _ingest_options_sentiment(as_of: str) -> int:
    """Per-stock put/call and IV, for the universe worth paying CBOE requests for.

    Not scheduled: the source refuses automated requests (see scheduler.JOBS).

    Bounded deliberately. A chain is ~1.5MB and the useful signal is a handful of
    numbers, so this takes the largest names by market cap rather than all 8,000
    symbols — most of which have no listed options at all. `OPTIONS_UNIVERSE`
    raises or lowers it without a code change.
    """
    from src.ingest.options_sentiment import OptionsSentimentScraper

    limit = int(os.environ.get("OPTIONS_UNIVERSE", "500"))
    symbols = _optionable_universe(limit)
    if not symbols:
        raise RuntimeError("no symbols selected for options sentiment")
    silver = OptionsSentimentScraper(symbols).run(as_of)
    return pq.read_metadata(silver).num_rows


def _optionable_universe(limit: int) -> list[str]:
    """Largest companies by the market cap we already compute, best first.

    Market cap comes from our own metric rather than a vendor field, so the
    universe is reproducible from the same filings everything else here uses.
    """
    from src.cli import _ch_client

    ch = _ch_client()
    rows = ch.query(
        "SELECT symbol FROM (SELECT symbol, argMax(value, dt) AS mc FROM metric_values "
        "WHERE metric = 'market_cap' GROUP BY symbol) WHERE mc > 0 "
        "ORDER BY mc DESC LIMIT {lim:UInt32}",
        parameters={"lim": limit},
    ).result_rows
    return [r[0] for r in rows]


def _ingest_crypto(as_of: str) -> int:
    from src.ingest.crypto import DEFAULT_PAIRS, CryptoScraper

    pairs = [p.strip() for p in os.environ.get("CRYPTO_PAIRS", "").split(",") if p.strip()]
    silver = CryptoScraper(pairs or DEFAULT_PAIRS).run(as_of)
    return pq.read_metadata(silver).num_rows


def _company_profiles(pg_conn, ch_client, as_of: str, full: bool = False) -> int:
    """Sector, industry, name and exchange from each company's SEC
    submissions, for the symbols that have none (nightly: a new listing is
    searchable the next day) or for all of them (weekly: a renamed company or
    a changed exchange). Loaded at once, not left to the next load:all."""
    from src.db import pg
    from src.ingest.company_profile import CompanyProfileScraper, to_profile
    from src.load import clickhouse

    have = set() if full else {r[0] for r in ch_client.query(
        "SELECT DISTINCT symbol FROM company_profiles").result_rows}
    todo = to_profile(pg.all_symbols(pg_conn), have, full)
    if not todo:
        return 0
    CompanyProfileScraper(todo).run(as_of)
    return clickhouse.load(ch_client, "company_profiles", as_of, skip_loaded=True)


def _ingest_fx(as_of: str) -> int:
    """ECB reference rates, then the central banks the ECB does not cover
    (ARS, PEN, COP, CLP, KZT). Without the second half those currencies were
    fetched once by hand and then frozen, and filers reporting in them would
    translate at an ever-older rate."""
    from src.ingest import fx_central_banks
    from src.ingest.fx import EcbFxScraper

    silver = EcbFxScraper().run(as_of)
    rows = pq.read_metadata(silver).num_rows
    rows += fx_central_banks.ingest_nightly(as_of, os.environ.get("DATA_DIR", "./data"))
    return rows


# Seed filers used only as a fallback when the EDGAR daily index is empty
# (weekend/holiday) or unreachable.
_DEFAULT_13F_CIKS = ["0001067983", "0001350694", "0001649339", "0001336528"]


def _env_ciks(env_var: str) -> list[str]:
    return [c.strip() for c in os.environ.get(env_var, "").split(",") if c.strip()]


def _ownership_filings(forms: set[str], as_of: str) -> list[dict]:
    """Filings [{cik, company, form, accession, filed}] of `forms` from the EDGAR
    daily index for the run date, each once, capped by OWNERSHIP_MAX_FILERS. Empty when
    the run date isn't parseable or it's a non-filing day (weekend/holiday)."""
    from datetime import date

    from src.ingest.daily_index import filings_for, one_per_filing

    try:
        d = date.fromisoformat(as_of)
    except ValueError:
        return []
    out = []
    for r in one_per_filing(filings_for(d, forms)):
        ymd = r["date"]
        out.append({"cik": r["cik"], "company": r["company"], "form": r["form"],
                    "accession": r["accession"], "filed": f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:8]}"})
    return out


#: Days of the EDGAR daily index each Form 4 run reads. The run date's own
#: index is published that evening, after the job, so reading only that date
#: found a fraction of the day's filings; and a day the scheduler was down
#: was lost for good. Five days back reaches over a weekend and heals a missed
#: run; accessions already ingested are skipped, so the overlap costs no SEC
#: requests.
FORM4_LOOKBACK_DAYS = int(os.environ.get("FORM4_LOOKBACK_DAYS", "5"))

#: The longest a window widens to catch up (see `catch_up_days`).
CATCH_UP_CAP_DAYS = 45


def catch_up_days(default: int, last_ok, today, cap: int = CATCH_UP_CAP_DAYS) -> int:
    """Days a dated window reads back from `today`: its usual `default`, or back
    to the day before the job last succeeded, whichever is longer, up to `cap`.

    Form 4, 13F, activist and load:all each read a fixed few days back. The Mac
    slept from 23 to 27 November 2026, the 2 December runs read from 27
    November, and what was filed or written from 24 to 26 November was read by
    no run (1,031 Form 4s; 1.77M silver rows never loaded)."""
    if last_ok is None:
        return default
    return min(cap, max(default, (today - last_ok.date()).days + 1))


def _days_back(pg_conn, job: str, today, default: int) -> int:
    """`catch_up_days` for `job` from job_runs; the default without Postgres."""
    if pg_conn is None:
        return default
    from src.db import pg

    return catch_up_days(default, pg.last_success_map(pg_conn).get(job), today)
#: Filings fetched per silver part, so a long backfill writes as it goes.
FORM4_CHUNK = 500


def form4_filings_between(start, end) -> list[dict]:
    """Every Form 4 / 4-A in the EDGAR daily indexes for [start, end]."""
    return filings_between(start, end, {"4", "4/A"}, "form4")


def filings_between(start, end, forms: set[str], label: str) -> list[dict]:
    """Every filing of `forms` in the EDGAR daily indexes for [start, end]."""
    from datetime import timedelta

    from src.ingest.daily_index import filings_for

    out: list[dict] = []
    d = start
    while d <= end:
        if d.weekday() < 5:
            try:
                for r in filings_for(d, forms):
                    ymd = r["date"]
                    out.append({"cik": r["cik"], "company": r["company"], "form": r["form"],
                                "accession": r["accession"],
                                "filed": f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:8]}"})
            except Exception as exc:  # noqa: BLE001 - an unpublished index is not an error
                print(f"[{label}] no daily index for {d}: {str(exc)[:80]}", flush=True)
        d += timedelta(days=1)
    return out


def _issuer_tickers(pg_conn) -> dict[str, list[str]]:
    """{unpadded CIK: every listed ticker}, from the symbols master."""
    from src.db import pg

    out: dict[str, list[str]] = {}
    for r in pg.all_symbols(pg_conn):
        if r.get("cik") and r.get("ticker"):
            out.setdefault(str(int(r["cik"])), []).append(r["ticker"].upper())
    return out


def ingest_form4_window(start, end, as_of: str) -> int:
    """Ingest the Form 4s filed in [start, end] not already ingested.

    Used by the daily job (a short lookback) and by a backfill (a long one):
    the same skip-what-we-have rule makes both resumable.
    """
    from src.db import pg
    from src.ingest.form4 import ingest_insider_filings

    filings = form4_filings_between(start, end)
    rows = 0
    with pg.connect() as conn:
        seen = pg.seen_among(conn, [f["accession"] for f in filings])
        todo = [f for f in filings if f["accession"] not in seen]
        aliases = _issuer_tickers(conn)
        print(f"[form4] {start}..{end}: {len(filings)} filings, {len(todo)} new", flush=True)
        for i in range(0, len(todo), FORM4_CHUNK):
            chunk = todo[i:i + FORM4_CHUNK]
            read: list[dict] = []
            rows += ingest_insider_filings(chunk, as_of=as_of, done=read, aliases=aliases)
            pg.mark_seen(conn, read)
            conn.commit()
    return rows


def _ingest_form4(as_of: str, pg_conn=None) -> int:
    from datetime import date, timedelta

    from src.ingest.form4 import ingest_insider

    if override := _env_ciks("FORM4_CIKS"):
        return ingest_insider(override, as_of=as_of)
    end = date.fromisoformat(as_of)
    back = _days_back(pg_conn, "ingest:form4", end, FORM4_LOOKBACK_DAYS)
    return ingest_form4_window(end - timedelta(days=back), end, as_of)


#: Days of the EDGAR daily index each 13F run reads. Reading only the run
#: date's index — published that evening, after a 5am job — found almost
#: nothing: the June 2026 quarter had 380 of ~8,700 managers six weeks after
#: the filing deadline, and the SEC's bulk data set for that window was not
#: yet out. Accessions already ingested are skipped, so the overlap is free.
THIRTEENF_LOOKBACK_DAYS = int(os.environ.get("THIRTEENF_LOOKBACK_DAYS", "5"))
THIRTEENF_CHUNK = 200


def ingest_13f_window(start, end, as_of: str, cusip_map: dict[str, str], ch=None) -> int:
    """Ingest the 13F-HRs filed in [start, end] not already ingested.

    The daily job's short lookback and a quarter's backfill are the same call,
    resumable by the same skip-what-we-have rule as Form 4.

    With `ch`, the parts written are loaded and a restatement's quarter loses
    the rows it replaced (`drop_superseded`), as the realtime poller does:
    left to the next `load:all`, a restatement the window read never dropped
    the earlier report, and its sold positions stayed held.
    """
    from src.db import pg
    from src.ingest import thirteenf

    started = time.time()
    filings = filings_between(start, end, {"13F-HR", "13F-HR/A"}, "13f")
    rows = 0
    restated: list[tuple[int, str]] = []
    with pg.connect() as conn:
        seen = pg.seen_among(conn, [f["accession"] for f in filings])
        todo = [f for f in filings if f["accession"] not in seen]
        print(f"[13f] {start}..{end}: {len(filings)} filings, {len(todo)} new", flush=True)
        for i in range(0, len(todo), THIRTEENF_CHUNK):
            chunk = todo[i:i + THIRTEENF_CHUNK]
            read: list[dict] = []
            rows += thirteenf.ingest_institutional_filings(chunk, cusip_map=cusip_map, as_of=as_of,
                                                           done=read, restated=restated)
            pg.mark_seen(conn, read)
            print(f"[13f] {i + len(chunk)}/{len(todo)} filings, {rows:,} rows", flush=True)
    if ch is not None and rows:
        from src.load import clickhouse

        # Read before the load: the restated rows land after it.
        since = ch.query("SELECT toString(now())").result_rows[0][0] if restated else None
        try:
            clickhouse.load(ch, "institutional_holdings", as_of, newer_than=started)
        except FileNotFoundError:
            return rows
        if since:
            thirteenf.drop_superseded(ch, restated, since)
    return rows


def _ingest_13f(pg_conn, as_of: str, ch_client=None) -> int:
    from datetime import date, timedelta

    from src.db import pg
    from src.ingest.thirteenf import ingest_institutional

    cmap = pg.cusip_map(pg_conn)
    if override := _env_ciks("THIRTEENF_CIKS"):
        return ingest_institutional(override, cusip_map=cmap, as_of=as_of)
    try:
        end = date.fromisoformat(as_of)
    except ValueError:
        return ingest_institutional(_DEFAULT_13F_CIKS, cusip_map=cmap, as_of=as_of)
    back = _days_back(pg_conn, "ingest:13f", end, THIRTEENF_LOOKBACK_DAYS)
    return ingest_13f_window(end - timedelta(days=back), end, as_of, cmap, ch=ch_client)


#: Days of the EDGAR daily index each activist run reads. The run date's own
#: index is published that evening, after the job; reading the last few days
#: instead means a missed run heals on the next one (rows are keyed, so a
#: re-read filing replaces itself).
ACTIVIST_LOOKBACK_DAYS = int(os.environ.get("ACTIVIST_LOOKBACK_DAYS", "3"))


def _ingest_activist(pg_conn, as_of: str) -> int:
    from datetime import date, timedelta

    from src.db import pg
    from src.ingest.activist import (SCHEDULE_FORMS, ingest_activist,
                                     ingest_activist_filings)
    from src.ingest.reparse import cik_ticker_map

    cmap = pg.cusip_map(pg_conn)
    cik_tickers = cik_ticker_map(pg_conn)
    if override := _env_ciks("ACTIVIST_CIKS"):
        return ingest_activist(override, cusip_map=cmap, as_of=as_of, cik_tickers=cik_tickers)
    day = date.fromisoformat(as_of)
    filings: list[dict] = []
    for back in range(1, _days_back(pg_conn, "ingest:activist", day, ACTIVIST_LOOKBACK_DAYS) + 1):
        filings += _ownership_filings(set(SCHEDULE_FORMS), (day - timedelta(days=back)).isoformat())
    return ingest_activist_filings(filings, cusip_map=cmap, as_of=as_of, cik_tickers=cik_tickers)


def _check_health(pg_conn) -> int:
    """Evaluate pipeline health and alert on state changes. Returns alerts sent."""
    from src.api import alerts
    from src.api.health import evaluate
    from src.db import pg
    from src.scheduler import JOBS

    report = evaluate(pg.job_status(pg_conn), pg.last_success_map(pg_conn),
                      expected=list(JOBS))
    return len(alerts.dispatch(report))


def _compute_price_analytics(ch_client) -> int:
    """Rebuild `price_analytics`. Returns the number of metrics produced.

    A run that produced nothing is an error, not a quiet zero: the rebuild
    deletes the family before recomputing it, so an empty result means the
    table is now empty and the dashboard gauges read nothing."""
    from src.load import compute

    out = compute.materialize_price_analytics(ch_client)
    if out["failed"]:
        print(f"[price-analytics] {len(out['failed'])} metric group(s) failed: {out['failed'][:3]}", flush=True)
    if not out["produced"]:
        raise RuntimeError(f"price analytics produced no metrics: {out['failed'][:3]}")
    return len(out["produced"])


#: How far before the last successful metrics run's finish the next one looks
#: back: rows loaded while that run was computing were not in its read.
METRICS_RUN_OVERLAP_HOURS = 6


def _metrics_since(pg_conn) -> str:
    """The ClickHouse expression the incremental metrics run reads changes
    from: the last successful run (less METRICS_RUN_OVERLAP_HOURS), and never
    less than 25 hours back. A fixed 25 hours lost every change older than
    that whenever a night's run failed or did not run."""
    window = "now() - INTERVAL 25 HOUR"
    last = None
    if pg_conn is not None:
        from src.db import pg

        try:
            last = pg.last_success_map(pg_conn).get("compute:metrics")
        except Exception as exc:  # noqa: BLE001 - the 25-hour window still stands
            print(f"[compute] last success unread: {str(exc)[:160]}", flush=True)
    if last is None:
        return window
    if last.tzinfo is not None:
        last = last.astimezone(UTC)
    return (f"least({window}, toDateTime('{last:%Y-%m-%d %H:%M:%S}', 'UTC') "
            f"- INTERVAL {METRICS_RUN_OVERLAP_HOURS} HOUR)")


#: Past this many changed symbols the nightly run rebuilds every symbol.
FULL_RUN_DIRTY_SYMBOLS = 5000


def _compute_metrics(ch_client, pg_conn=None) -> int:
    from src.load import compute

    def _scalar(sql):
        r = ch_client.query(sql).result_rows
        return r[0][0] if r else 0

    # A fiscal fourth quarter's EPS as its release printed it, over the 10-K's
    # arithmetic; the copies it writes make their symbols dirty below.
    from src.ingest.flash_results import release_fourth_quarters

    try:
        release_fourth_quarters(ch_client)
    except Exception as exc:  # noqa: BLE001 - the metrics still run
        print(f"[compute] release fourth quarters: {str(exc)[:160]}", flush=True)

    compute.merge_facts(ch_client)

    # first run (nothing materialized) -> full rebuild; otherwise recompute only
    # the symbols loaded since the last successful run (nightly incremental),
    # and those whose splits moved: per-share history is restated by them.
    if not _scalar("SELECT count() FROM metric_values"):
        return compute.materialize(ch_client)
    since = _metrics_since(pg_conn)
    dirty = sorted({r[0] for r in ch_client.query(
        f"SELECT DISTINCT symbol FROM financials_std WHERE ingested_at >= {since} AND symbol != '' "
        "UNION DISTINCT "
        f"SELECT DISTINCT symbol FROM corporate_actions WHERE ingested_at >= {since} "
        "AND symbol != ''").result_rows})
    # A re-normalisation dirties most of the universe; listed symbol by symbol
    # it is a statement near ClickHouse's 256 KiB max_query_size, and the
    # staged full build does the same work.
    if len(dirty) > FULL_RUN_DIRTY_SYMBOLS:
        n = compute.materialize(ch_client)
    else:
        n = compute.materialize(ch_client, symbols=dirty) if dirty else 0
    # Then the valuation family for every symbol. A symbol-scoped run values
    # only its own symbols, so one with no new filing would hold the market
    # cap of the afternoon's market snapshot, and if that job failed, an older
    # one each day. Metric-scoped, the refresh writes the new rows before it
    # deletes the old: no point is ever absent or doubled.
    #
    # A short refresh fails the run, after the dirty symbols' work is kept:
    # the failed metrics keep yesterday's rows, and only a recorded failure
    # reaches job_runs and the accuracy audit.
    ids = compute.valuation_metrics()
    written: set[str] = set()
    done = compute.materialize(ch_client, metrics=ids, produced=written)
    missing = sorted(set(ids) - written)
    if missing:
        raise RuntimeError(f"{n} metrics for {len(dirty)} symbols, then the valuation "
                           f"refresh produced {len(ids) - len(missing)} of {len(ids)}; "
                           f"missing: {', '.join(missing)}")
    return n + done


#: How many days back `load:all` looks for silver partitions it has not loaded.
#:
#: One day is not enough, and the reason is the clock rather than any failure:
#: `ingest:eod` runs after the US close, writing a partition dated THAT evening,
#: while `load:all` runs at 07:00 the next morning and asked only for `as_of()`
#: — the new day, whose partition does not exist yet. The evening's file was
#: never loaded by anyone. `eod_bars` sat five days behind with 2026-09-14
#: waiting on disk, and `price_analytics` with it, so the Fear & Greed gauge was
#: scoring week-old prices.
#:
#: Only parts not yet loaded are inserted (`skip_loaded`). Re-loading was thought
#: harmless because the serving tables are replacing merge trees, but they are
#: versioned on ingested_at: a reloaded part written by older code replaced the
#: corrected rows of the same filings, so every normalizer fix was undone by the
#: next morning's load (found 23 October 2026). A part a missed run never
#: loaded has no marker and is still picked up.
LOAD_LOOKBACK_DAYS = 7


def _load_all(ch_client, as_of: str, pg_conn=None) -> int:
    """Load every silver partition from the last few days, not just today's."""
    from datetime import date, timedelta

    from src.load import clickhouse, migrate

    migrate.apply(ch_client)
    anchor = date.fromisoformat(as_of)
    back = _days_back(pg_conn, "load:all", anchor, LOAD_LOOKBACK_DAYS)
    dates = [(anchor - timedelta(days=n)).isoformat() for n in range(back)]

    total = 0
    failed: dict[str, list[str]] = {}
    why: dict[str, str] = {}
    for dataset in clickhouse.DATASET_TABLE:
        for dt in dates:
            try:
                total += clickhouse.load(ch_client, dataset, dt, skip_loaded=True)
            except FileNotFoundError:
                continue  # nothing produced for this dataset/date
            except Exception as exc:  # noqa: BLE001 - one dataset-day is not the run
                why[dataset] = (str(exc).splitlines() or [type(exc).__name__])[0][:100]
                failed.setdefault(dataset, []).append(dt)
                print(f"[load] {dataset} {dt}: {why[dataset]}", flush=True)
    # Once the rest is in, the run fails: a success would move the window on
    # (`catch_up_days`), and what did not load would fall out of it untried.
    if failed:
        raise RuntimeError(f"{total} rows loaded; not loaded: " + "; ".join(
            f"{d} ({', '.join(days)}): {why[d]}" for d, days in failed.items()))
    return total


def _bootstrap_cusip(pg_conn, ch_client, data_dir: str | None = None) -> int:
    """Build the CUSIP→ticker map from the issuer names 13F filings carry.

    Sourced from silver, not ClickHouse. The serving table is keyed on
    `(symbol, period_end, holder_cik)`, so while symbols are still blank it has
    collapsed each filer-quarter to one row and holds a small fraction of the
    distinct CUSIPs — bootstrapping from it would see only what its own gap left
    behind. ClickHouse stays the fallback for a deployment whose silver is not
    mounted.
    """
    from src.db import pg
    from src.transform.cusip import bootstrap
    from src.transform.remap import distinct_issuers

    data_dir = data_dir or os.environ.get("DATA_DIR", "./data")

    # 1. SEC fails-to-deliver: the authoritative pairing, published by the SEC
    #    itself. Written first so a name guess can never overwrite it.
    from src.ingest.ftd import align_tickers

    master = {s["ticker"] for s in pg.all_symbols(pg_conn)}
    n = pg.upsert_cusip_map(pg_conn, align_tickers(_ftd_map_rows(data_dir), master))

    # 2. Name matching for what FTD has not listed. A security with no
    #    settlement fails in any ingested period simply is not in those files.
    holdings = distinct_issuers(data_dir, "institutional_holdings")
    if not holdings and ch_client is not None:
        res = ch_client.query(
            "SELECT DISTINCT cusip, issuer FROM institutional_holdings WHERE issuer != ''")
        holdings = [{"cusip": c, "issuer": i} for c, i in res.result_rows]
    known = set(pg.cusip_map(pg_conn))
    guessed = [m for m in bootstrap(holdings, pg.all_symbols(pg_conn))[0]
               if m["cusip"] not in known]
    return n + pg.upsert_cusip_map(pg_conn, guessed)


def _ftd_map_rows(data_dir: str) -> list[dict]:
    """CUSIP→ticker rows from every FTD partition in silver."""
    import glob

    from src.ingest.ftd import map_rows

    rows: list[dict] = []
    files = sorted(glob.glob(os.path.join(data_dir, "silver", "ftd", "dt=*", "*.parquet")))
    if not files:
        return rows
    import polars as pl

    # Each CUSIP's newest row only: every partition as Python dicts took more
    # than the scheduler's 4 GB. A file at a time keeps the reduction small too.
    newest = None
    for f in files:
        part = pl.read_parquet(f, columns=["cusip", "symbol", "settlement_date", "description"])
        part = part if newest is None else pl.concat([newest, part.select(newest.columns)])
        newest = (part.sort("settlement_date", maintain_order=True)
                  .unique("cusip", keep="last", maintain_order=True))
    return map_rows(newest.to_dicts())


def _ingest_ftd(as_of: str, data_dir: str | None = None) -> int:
    from src.ingest.ftd import ingest_ftd

    return ingest_ftd(as_of=as_of, data_dir=data_dir)


def _ingest_eightk(as_of: str, data_dir: str | None = None) -> int:
    """Material events from Form 8-K, over a rolling window of recent days."""
    from src.ingest.eightk import ingest_eightk

    # Ten weekdays, not five: the job runs before the prior day's index is
    # published, so each run relies on the next one's window, and five days
    # lost everything filed while the scheduler was down longer than that
    # (15-22 July, 4 and 18 September).
    return ingest_eightk(days=10, as_of=as_of, data_dir=data_dir)


def _ingest_earnings(ch_client, as_of: str, *, bulk: bool) -> int:
    """Earnings release dates and projections from SEC filings."""
    from src.ingest import earnings_dates

    if bulk:
        return earnings_dates.ingest_bulk(as_of, ch=ch_client)
    return earnings_dates.ingest_due(as_of, ch=ch_client)


def _business_peers(ch_client, as_of: str) -> int:
    """Companies in the same business, from their filed descriptions."""
    from src.transform import business_peers

    return business_peers.build(ch_client, as_of)


def _named_competitors(ch_client, as_of: str) -> int:
    """The competitors each company names in its newest 10-K."""
    from src.transform import named_competitors

    return named_competitors.build(ch_client, as_of)


def _policy(ch_client) -> int:
    """Laws, rules and presidential actions, and where each stands."""
    from src.transform import policy_job

    return policy_job.run(ch_client)


def _investors(ch_client) -> int:
    """Top Investors: the newest 13F portfolios, what every manager returned,
    and the portfolios officials' disclosures add up to."""
    from src.investors import officials, positions, returns

    positions.sync(ch_client)
    n = returns.compute(ch_client)
    officials.compute(ch_client)
    return n


def _officials(ch_client) -> int:
    """Trade and holdings reports officials have filed since the last run."""
    from src.investors import officials

    return officials.collect(ch_client)


def _investor_people(ch_client) -> int:
    from src.investors import people

    return people.run(ch_client)


def _ticker_epochs(ch_client, as_of: str) -> int:
    """Reused tickers, from the CUSIPs in the fails-to-deliver file."""
    from src.transform import ticker_epochs

    return ticker_epochs.build(ch_client, as_of)


def _listings(ch_client, as_of: str, pg_conn=None) -> int:
    """Companies that listed by IPO, from the bulk submissions archive, and
    the symbol table's registrants that have listed before filing a report."""
    from src.transform import listings

    universe = None
    if pg_conn is not None:
        from src.db import pg

        universe = pg.all_symbols(pg_conn)
    return listings.build(ch_client, as_of, universe=universe)


def _prospectus_financials(ch_client, as_of: str) -> int:
    """The statements in the prospectuses of the past year's IPOs."""
    from src.transform import prospectus_financials

    return prospectus_financials.build(ch_client, as_of)


def _segment_financials(ch_client, as_of: str) -> int:
    """The past year's IPOs' reportable segments and each segment's peers."""
    from src.transform import segment_financials

    return segment_financials.build(ch_client, as_of)


def _ingest_narrative(as_of: str, data_dir: str | None = None) -> int:
    """Business description and headcount from each company's latest 10-K.

    The heaviest ingest per row in the pipeline — one annual report fetched per
    company — so it runs weekly rather than nightly, and bronze makes a re-run
    resume rather than refetch.
    """
    from src.ingest.company_narrative import ingest_narrative

    return ingest_narrative(as_of=as_of, data_dir=data_dir)


def _ingest_guidance(as_of: str, data_dir: str | None = None) -> int:
    """EPS guidance from each company's own earnings releases.

    The resellable half of "what was expected": consensus belongs to the vendor
    that compiles it, a company's outlook is filed under Item 2.02.
    """
    from pathlib import Path

    from src.ingest.eps_guidance import ingest_guidance

    # Through the bronze text cache the revenue-guidance sweep keeps: a filing
    # never changes. Uncached, eight releases per company took about 25 hours
    # (11 December 2026) and held the lane's Monday prices, load and compute.
    root = Path(data_dir or os.environ.get("DATA_DIR", "./data"))
    return ingest_guidance(as_of=as_of, data_dir=data_dir,
                           cache_dir=root / "bronze" / "release_text")


def _company_guidance(ch_client, as_of: str, *, recent_days: int | None) -> int:
    """Revenue, EBITDA, free-cash-flow and gross-margin guidance from earnings releases.

    Daily for the companies that reported in the last few days (the 8-K feed
    says which), weekly for everyone. Loaded straight away: a revised outlook
    is the one input to a valuation that is news on the day it is filed.
    """
    from src.ingest import company_guidance
    from src.load.clickhouse import load

    symbols = company_guidance.recent_reporters(ch_client, recent_days) if recent_days else None
    if symbols == {}:
        return 0
    n = company_guidance.ingest(symbols, ch=ch_client, as_of=as_of)
    load(ch_client, "company_guidance", as_of, skip_loaded=True)
    if symbols:
        # The week's reporters' EPS outlook too, from the release text just
        # cached. Only the Sunday sweep read it: Fabrinet guided $3.81-$3.96
        # a share on 2 November, and findata showed its revenue range alone
        # until the following Sunday.
        from pathlib import Path

        from src.ingest import eps_guidance

        eps_guidance.ingest_guidance(
            symbols, as_of=as_of, releases=2, dataset="eps_guidance_recent", reported=False,
            cache_dir=Path(os.environ.get("DATA_DIR", "./data")) / "bronze" / "release_text")
        load(ch_client, "eps_guidance_recent", as_of, skip_loaded=True)
    return n


def _organic_growth(ch_client, as_of: str, *, recent_days: int | None) -> int:
    """Organic growth as companies state it in their earnings releases: daily
    for the week's reporters, weekly for everyone. Runs after the guidance job,
    which has already cached the same releases' text."""
    from src.ingest import company_guidance, organic_growth
    from src.load.clickhouse import load

    symbols = company_guidance.recent_reporters(ch_client, recent_days) if recent_days else None
    if symbols == {}:
        return 0
    n = organic_growth.ingest(symbols, ch=ch_client, as_of=as_of)
    load(ch_client, "organic_growth_stated", as_of)
    return n


def _compute_ratings(ch_client) -> int:
    """The Overview ratings for every symbol, from today's inputs and the
    fitted models in metrics/config/ratings.yaml (transform/ratings/run.py)."""
    from datetime import date

    from src.transform.ratings.run import compute

    return compute(ch_client, date.today())


def _audit_accuracy(ch_client) -> int:
    """The weekly accuracy audit (src/audit/accuracy.py): every finding stored
    in audit_findings, and any check that grew since last week posted to the
    alert webhook. Returns the number of findings."""
    from src.api.alerts import post_webhook
    from src.audit import accuracy
    from src.ingest.edgar import bulk_companyfacts

    bulk_companyfacts()  # refreshes the archive when it is over a day old
    data_dir = os.environ.get("DATA_DIR", "./data")
    result = accuracy.run(ch_client, os.path.join(data_dir, "bulk", "companyfacts.zip"))
    report = accuracy.format_report(result)
    print(f"[audit] {report}", flush=True)
    if result["regressions"]:
        post_webhook(report)
    return result["findings"]


def _compute_market_snapshot(ch_client) -> int:
    """The day's resellable close and the valuation at it, for every symbol
    (transform/market_snapshot.py), then the valuation metrics struck on that
    close: `metric_values` reads the snapshot's IEX close as each symbol's
    newest price (`compute._LATEST_IEX_CLOSE_SQL`), and refreshing the family
    here makes market cap current to the previous session from this afternoon,
    not from the next morning's compute."""
    from datetime import date

    from src.load import compute
    from src.transform.market_snapshot import build

    n = build(ch_client, date.today())
    ids = compute.valuation_metrics()
    done = compute.materialize(ch_client, metrics=ids)
    if done < len(ids):
        # The failed ones keep yesterday's rows; say so rather than succeed.
        raise RuntimeError(f"valuation refresh produced {done} of {len(ids)} metrics")
    return n


def _compute_market_fear_greed(ch_client) -> int:
    """The market Fear & Greed for the last two weeks of sessions, rewritten
    (transform/market_fear_greed.py). Writing nothing, or nothing for the
    newest session in `eod_bars`, is an error: no reading for the day."""
    from datetime import date

    from src.transform import market_fear_greed

    n = market_fear_greed.build(ch_client, date.today())
    if not n:
        raise RuntimeError("market fear & greed wrote no rows: are ^GSPC bars loaded?")
    # Rewriting two weeks can succeed while the newest session is missing.
    session = market_fear_greed.latest_session(ch_client)
    stored = market_fear_greed.latest_stored(ch_client)
    if session and (stored is None or stored < session):
        raise RuntimeError(f"market fear & greed has no reading for the latest session {session} "
                           f"(newest stored: {stored})")
    return n


def _news_filings_live(ch_client) -> int:
    """Items for the new 8-Ks on EDGAR's current feed, minutes after they are filed (news/filings.py)."""
    from datetime import datetime, timezone

    from src.news import filings

    return filings.poll(ch_client, datetime.now(timezone.utc).replace(tzinfo=None))


def _news_filings(ch_client, days: int) -> int:
    """Items for the 8-Ks in eightk_events filed in the last `days` days (news/filings.py)."""
    from datetime import date, timedelta

    from src.news import filings

    return filings.run(ch_client, date.today() - timedelta(days=days))


def _news_macro(ch_client) -> int:
    """Release the macro items that came due (news/macro.py)."""
    from datetime import datetime, timezone

    from src.news import macro

    return macro.run(ch_client, datetime.now(timezone.utc))


def _macro(job: str, ch_client) -> int:
    """A macro series job (src/ingest/macro_series.py): run_<job>(ch, today)."""
    from datetime import datetime, timezone

    from src.ingest import macro_series
    return getattr(macro_series, f"run_{job}")(ch_client, datetime.now(timezone.utc).date())


def _news_macro_calendar(ch_client) -> int:
    """Schedule the next 45 days of BLS, BEA, Fed and Treasury releases (news/macro.py)."""
    from datetime import datetime, timezone

    from src.news import macro

    return macro.refresh_calendar(ch_client, datetime.now(timezone.utc).date())


def _news_gdelt(ch_client) -> int:
    """Ingest the due GDELT slots and write geo and coverage items (news/gdelt.py)."""
    from datetime import datetime, timezone

    from src.news import gdelt

    return gdelt.run(ch_client, datetime.now(timezone.utc))


def _news_why(ch_client, mode: str) -> int:
    """Why it moved for the last completed session (news/moves.py); mode "close" or "premarket"."""
    from datetime import datetime, timezone

    from src.news import moves

    return moves.run(ch_client, datetime.now(timezone.utc).replace(tzinfo=None), mode)


def _repair_13f_units(ch_client) -> int:
    """Correct 13F rows filed with value and shares transposed or value in
    thousands, over the last four quarters (transform/thirteenf_units.py)."""
    from datetime import date, timedelta

    from src.transform import thirteenf_class
    from src.transform.thirteenf_units import repair

    since = (date.today() - timedelta(days=400)).isoformat()
    # Units first: a class is told by its price, which a unit error distorts.
    return (sum(repair(ch_client, since).values())
            + sum(thirteenf_class.repair(ch_client, since).values()))


def _deals(ch_client, as_of: str) -> int:
    """Acquisitions and disposals from the last ten days of deal 8-Ks.

    Ten days, like the 8-K feed it reads, so a scheduler down for a week loses
    nothing. Loaded straight away: a deal is news the day it is filed.
    """
    from datetime import date, timedelta

    from src.ingest import deals
    from src.load.clickhouse import load

    since = (date.fromisoformat(as_of) - timedelta(days=10)).isoformat()
    n = deals.ingest(ch_client, since=since, as_of=as_of)
    load(ch_client, "corporate_deals", as_of, skip_loaded=True)
    return n


def _split_symbols(pg_conn) -> dict[str, int] | None:
    """Ticker -> CIK of the symbols master with SEC's own file over it, or None
    (the file alone, `ingest_splits`' default) without a database."""
    if pg_conn is None:
        return None
    from src.db import pg
    from src.ingest.symbols import fetch_symbols

    known = {s["ticker"].upper(): int(s["cik"]) for s in pg.all_symbols(pg_conn) if s.get("ticker") and s.get("cik")}
    return known | {s["ticker"].upper(): int(s["cik"]) for s in fetch_symbols() if s.get("ticker") and s.get("cik")}


def _ingest_splits(as_of: str, data_dir: str | None = None, ch=None, pg_conn=None) -> int:
    """Stock splits, so per-share history stays on one basis.

    Weekly, off the bulk companyfacts archive the fundamentals ingest already
    downloads — one pass for every filer rather than a request each.

    The run is the whole truth about splits, so it replaces the table's older
    rows: `corporate_actions` is keyed (symbol, dt, kind) and a load only
    inserts, so a split re-dated from a period end to its effective day stayed
    at both dates and every reader applied it twice. Not when the run found
    under half the rows already stored — a failed archive read must not wipe
    the table.

    Read for the symbols master as well as SEC's ticker file: that file drops a
    company when it delists or changes ticker, and its splits went with it while
    its prices stayed (~800 tickers, 101 splits, on 26 December 2026).
    """
    from datetime import UTC, datetime

    from src.ingest.splits import ingest_splits
    from src.load import clickhouse

    started = datetime.now(UTC).replace(tzinfo=None, microsecond=0)
    n = ingest_splits(symbols=_split_symbols(pg_conn), as_of=as_of, data_dir=data_dir)
    if ch is None:
        return n
    before = ch.query("SELECT count() FROM corporate_actions FINAL WHERE kind = 'split'").result_rows
    loaded = clickhouse.load(ch, "corporate_actions", as_of, data_dir=data_dir, skip_loaded=True)
    if loaded >= 0.5 * (before[0][0] if before else 0):
        clickhouse.replace_older(ch, "corporate_actions", started, loaded)
    else:
        print(f"[splits] {loaded} rows against {before[0][0]} stored: older rows kept", flush=True)
    return n


#: Days back the class-share and revenue-breakdown jobs read, at least: longer
#: after a gap (`catch_up_days`). A re-read report only rewrites the same rows.
REPORTS_LOOKBACK_DAYS = 4


def _ingest_class_shares(pg_conn, as_of: str, data_dir: str | None = None) -> int:
    """Shares outstanding per listed class, from the cover sheets of the 10-Qs
    and 10-Ks filed since the last run (REPORTS_LOOKBACK_DAYS at least)."""
    from datetime import date, timedelta

    from src.db import pg
    from src.ingest.class_shares import ingest_class_shares, reports_filed

    end = date.fromisoformat(as_of)
    master = {s["ticker"] for s in pg.all_symbols(pg_conn)}
    back = _days_back(pg_conn, "ingest:class-shares", end, REPORTS_LOOKBACK_DAYS)
    return ingest_class_shares(reports_filed(end - timedelta(days=back), end), as_of,
                               data_dir=data_dir, master=master)


def _ingest_revenue_breakdown(as_of: str, data_dir: str | None = None, pg_conn=None) -> int:
    """Revenue by segment, product, region and customer, from the XBRL of the
    periodic reports filed since the last run, as class shares."""
    from datetime import date, timedelta

    from src.ingest import revenue_breakdown

    end = date.fromisoformat(as_of)
    back = _days_back(pg_conn, "ingest:revenue-breakdown", end, REPORTS_LOOKBACK_DAYS)
    return revenue_breakdown.ingest(revenue_breakdown.recent(end - timedelta(days=back), end),
                                    as_of, data_dir=data_dir)


def _ingest_officer_photos(as_of: str, data_dir: str | None = None) -> int:
    """Freely licensed photos of companies' officers, from Wikimedia. Weekly."""
    from src.ingest import officer_photos

    return officer_photos.ingest(as_of, data_dir=data_dir)


def _ingest_adr_ratios(as_of: str, data_dir: str | None = None) -> int:
    """Ordinary shares per ADS, from each foreign filer's latest 20-F / 40-F.

    Weekly: a ratio changes only when a depositary restructures its programme,
    and the new ratio is on the next annual report's cover.
    """
    from src.ingest.adr_ratio import ingest_adr_ratios

    return ingest_adr_ratios(as_of=as_of, data_dir=data_dir)


def _ingest_form4_bulk(as_of: str, data_dir: str | None = None) -> int:
    """Whole-universe insider transactions from the quarterly Form 3/4/5 sets.

    Separate from `ingest:form4`, which crawls the daily index to stay current
    between quarters. This is what makes the dataset a universe: the crawl had
    reached 90 symbols.
    """
    from src.ingest.form4_bulk import ingest_bulk_form4

    return ingest_bulk_form4(as_of=as_of, data_dir=data_dir)


def _ingest_nport(pg_conn, as_of: str, data_dir: str | None = None) -> int:
    """Fund holdings from SEC Form N-PORT.

    Takes the CUSIP map because N-PORT populates `IDENTIFIER_TICKER` on only a
    minority of rows while `ISSUER_CUSIP` is on all of them.
    """
    from src.db import pg
    from src.ingest.nport import ingest_nport

    return ingest_nport(cusip_map=pg.cusip_map(pg_conn), as_of=as_of,
                        data_dir=data_dir)


def _private_funds(pg_conn, ch_client, as_of: str) -> int:
    """The newest holdings of listed venture funds, the companies behind their
    holding vehicles, and the NAV per share they report.

    The quarterly N-PORT set runs a quarter behind; these funds' portfolios
    change faster than that, so their filings are read from EDGAR as soon as
    they are filed. Loaded straight away, because the vehicle resolver reads
    the positions it has just written.
    """
    from src.db import pg
    from src.ingest import fund_nav, fund_vehicles, nport_edgar
    from src.load.clickhouse import load

    n = nport_edgar.ingest(ch_client, as_of, cusip_map=pg.cusip_map(pg_conn))
    load(ch_client, nport_edgar.DATASET, as_of)
    try:
        load(ch_client, nport_edgar.FILINGS_DATASET, as_of)
    except FileNotFoundError:
        pass  # no newer filings today
    n += fund_vehicles.ingest(ch_client, as_of)
    load(ch_client, fund_vehicles.DATASET, as_of)
    n += fund_nav.ingest(ch_client, as_of)
    load(ch_client, fund_nav.DATASET, as_of)
    return n


def _build_price_marks(as_of: str, data_dir: str | None = None) -> int:
    """Derive quarter-end price marks from the 13F silver.

    Runs after `ingest:13f-bulk`, since it reads what that writes.
    """
    from src.transform.price_marks import build

    return build(data_dir=data_dir, as_of=as_of)


def _ingest_short_interest(as_of: str, data_dir: str | None = None) -> int:
    from src.ingest.short_interest import ingest_short_interest

    return ingest_short_interest(as_of=as_of, data_dir=data_dir)


def _ingest_13f_bulk(pg_conn, as_of: str, data_dir: str | None = None) -> int:
    """Whole-universe 13F from the SEC's quarterly bulk windows.

    Separate from `ingest:13f`, which crawls the daily index to stay current
    between windows. This is the one that makes the dataset a universe rather
    than a sample — the crawl had reached 342 of ~9,200 filers, without
    Vanguard, BlackRock or State Street.
    """
    from src.db import pg
    from src.ingest.thirteenf_bulk import ingest_bulk_13f

    return ingest_bulk_13f(cusip_map=pg.cusip_map(pg_conn), as_of=as_of,
                           data_dir=data_dir)


def _remap_ownership_symbols(pg_conn, ch_client, data_dir: str | None = None) -> int:
    """Fill blank symbols on already-ingested ownership silver, then reload.

    The CUSIP map is bootstrapped from the holdings themselves, so the first
    ingest of any filing always ran against an incomplete map and wrote
    `symbol = ""`. Without this job those rows stay blank forever — and because
    the serving table's sort key starts with `symbol`, blank rows collapse into
    each other and the data is not merely unlabelled, it is gone.

    Rebuilding the map first means a newly-listed issuer gets picked up on the
    same pass. Returns the number of rows filled.
    """
    from src.db import pg
    from src.load import clickhouse
    from src.transform import remap

    data_dir = data_dir or os.environ.get("DATA_DIR", "./data")
    _bootstrap_cusip(pg_conn, ch_client, data_dir)
    cmap = pg.cusip_map(pg_conn)
    if not cmap:
        return 0

    filled = 0
    for dataset in remap.REMAPPABLE:
        try:
            filled += sum(remap.remap_dataset(data_dir, dataset, cmap).values())
        finally:
            # Whatever was rewritten is reloaded, this run's and any an earlier
            # run left pending, even when the remap stopped partway.
            changes = remap.pending(data_dir, dataset)
            if changes and ch_client is not None and dataset in clickhouse.DATASET_TABLE:
                _reload_remapped(ch_client, dataset, changes)
    return filled


#: Columns of each remapped table that, beside a blank symbol, identify the
#: rows a remap replaced (the table's sort key without `symbol`, plus the
#: CUSIP where the table keeps one).
_REMAP_BLANK_KEY = {
    "institutional_holdings": ("holder_cik", "period_end", "cusip"),
    "activist_positions": ("filed", "filer_name"),
}


def _sql_literal(v) -> str:
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, (int, float)):
        return repr(v)
    return "'" + str(v).replace("\\", "\\\\").replace("'", "\\'") + "'"


def _reload_remapped(ch_client, dataset: str, changes: list, chunk: int = 2000) -> int:
    """Load what a remap changed, and only that. Returns rows inserted.

    The blank-symbol rows are not replaced by the corrected ones — they sort to
    a different key — so the ones the remap filled are deleted rather than left
    to double-count a holder's position: after the corrected rows are in, so a
    reload that fails leaves the blank row rather than nothing, and the change
    stays pending (`remap.pending`) until every step has run. Blank rows the map still cannot fill
    stay. Only the filled (and summed) rows are inserted: the rest of each part
    is already in ClickHouse, and reloaded with a fresh `ingested_at` it would
    outrank the repairs made there since (`thirteenf_units.repair`,
    `thirteenf_class.repair`, `thirteenf.drop_superseded`) — a weekly reload of
    every partition did exactly that, ~25M rows at a time. A part that had
    never been loaded loads whole, as any load would.
    """
    import tempfile
    from pathlib import Path

    from src.load import clickhouse
    from src.transform import remap

    table = clickhouse.DATASET_TABLE[dataset]
    key = _REMAP_BLANK_KEY[dataset]
    total = 0
    for change in changes:
        dt = Path(change.path).parent.name.split("=", 1)[-1]
        if not change.was_loaded:
            total += clickhouse.load(ch_client, dataset, dt, files=[change.path])
        elif change.rows.height:
            with tempfile.TemporaryDirectory() as tmp:
                sub = os.path.join(tmp, "changed.parquet")
                change.rows.write_parquet(sub)
                total += clickhouse.load(ch_client, dataset, dt, files=[sub])
    gone = sorted({tuple(r[c] for c in key) for change in changes
                   for r in change.rows.select(list(key)).iter_rows(named=True)})
    for i in range(0, len(gone), chunk):
        keys = ", ".join("(" + ", ".join(_sql_literal(v) for v in k) + ")"
                         for k in gone[i:i + chunk])
        ch_client.command(f"ALTER TABLE {table} DELETE WHERE symbol = '' "
                          f"AND ({', '.join(key)}) IN ({keys})")
    for change in changes:
        # The part is in ClickHouse again, whole: mark it so, at its own time.
        clickhouse.mark_loaded(change.path, os.stat(change.path).st_mtime_ns)
        remap.clear_pending(change)
    return total


class LazyClickHouse:
    """A ClickHouse client that connects on first use, not at import.

    The scheduler and ClickHouse start together. Connecting once at boot means
    that whenever ClickHouse is the slower of the two, the single attempt fails
    and `load:all` / `compute:metrics` are absent from the runner map for the
    entire life of the process — the pipeline then ingests into silver for days
    with nothing reaching the serving layer. That is exactly what happened: a
    boot-time `ClickHouse unavailable` left load and compute disabled from 26
    August, and nine days of partitions piled up unloaded.

    Resolving per call turns a startup race into a retry, and a genuine outage
    into a recorded job failure rather than a silent absence.
    """

    def __init__(self, factory: Callable[[], object]) -> None:
        self._factory = factory
        self._client: object | None = None

    def _resolve(self):
        if self._client is None:
            client = self._factory()
            client.query("SELECT 1")
            self._client = client
        return self._client

    def __getattr__(self, name: str):
        return getattr(self._resolve(), name)


def lazy_ch_client() -> LazyClickHouse:
    """ClickHouse client for the job runners, connected on first use."""
    from src.cli import _ch_client

    return LazyClickHouse(_ch_client)


def default_runners(*, pg_conn=None, ch_client=None,
                    as_of: Callable[[], str] = _today) -> dict[str, Runner]:
    """Wire the jobs whose pipeline exists. crypto/fx need nothing; symbol/edgar/eod
    need Postgres; load/cusip need ClickHouse. Runners are included only when their
    dependency is supplied — so the pg-less (crypto/fx) subset works in CI/serverless."""
    runners: dict[str, Runner] = {
        "ingest:crypto": lambda: _ingest_crypto(as_of()),
        "ingest:fx": lambda: _ingest_fx(as_of()),
        "ingest:form4": lambda: _ingest_form4(as_of()),
        "ingest:ftd": lambda: _ingest_ftd(as_of()),
        "ingest:short-interest": lambda: _ingest_short_interest(as_of()),
        "derive:price-marks": lambda: _build_price_marks(as_of()),
        "ingest:form4-bulk": lambda: _ingest_form4_bulk(as_of()),
        "ingest:narrative": lambda: _ingest_narrative(as_of()),
        "ingest:adr-ratios": lambda: _ingest_adr_ratios(as_of()),
        "ingest:officer-photos": lambda: _ingest_officer_photos(as_of()),
        "ingest:class-shares": lambda: _ingest_class_shares(pg_conn, as_of()),
        "ingest:revenue-breakdown": lambda: _ingest_revenue_breakdown(as_of(), pg_conn=pg_conn),
        "ingest:splits": lambda: _ingest_splits(as_of(), ch=ch_client, pg_conn=pg_conn),
        "ingest:guidance": lambda: _ingest_guidance(as_of()),
        "ingest:8k": lambda: _ingest_eightk(as_of()),
        # Old bronze partitions packed into one .tar.zst each; see load/bronze_archive.
        "ops:archive-bronze": lambda: len(_archive_bronze()),
        "ingest:iex-hist": lambda: _ingest_iex_hist(as_of()),
    }
    if pg_conn is not None:
        runners["ingest:symbols"] = lambda: _ingest_symbols(pg_conn)
        runners["ingest:edgar"] = lambda: _ingest_edgar(pg_conn, as_of())
        runners["ingest:eod"] = lambda: _ingest_eod(pg_conn)
        runners["ingest:eod-settle"] = lambda: _ingest_eod(pg_conn)
        # ch_client may be None (ingest-only); when present the poller also loads +
        # recomputes the affected symbols, so metrics update minutes after a filing.
        runners["ingest:realtime"] = lambda: _ingest_realtime(pg_conn, as_of(), ch_client)
        runners["ops:health"] = lambda: _check_health(pg_conn)
        runners["ingest:13f"] = lambda: _ingest_13f(pg_conn, as_of(), ch_client)
        runners["ingest:form4"] = lambda: _ingest_form4(as_of(), pg_conn)
        if ch_client is not None:
            # Earnings releases, minutes after they are filed; and a morning
            # sweep for any the poll missed. See ingest/earnings_flash.py.
            runners["ingest:earnings-flash"] = lambda: _earnings_flash(ch_client, pg_conn, as_of())
            runners["ingest:earnings-sweep"] = lambda: _earnings_flash(
                ch_client, pg_conn, as_of(), sweep=True)
            runners["ingest:private-funds"] = lambda: _private_funds(pg_conn, ch_client, as_of())
            runners["ingest:sixk-results"] = lambda: _sixk_results(ch_client, as_of())
        runners["ingest:13f-bulk"] = lambda: _ingest_13f_bulk(pg_conn, as_of())
        runners["ingest:nport"] = lambda: _ingest_nport(pg_conn, as_of())
        runners["ingest:activist"] = lambda: _ingest_activist(pg_conn, as_of())
    if ch_client is not None:
        runners["derive:business-peers"] = lambda: _business_peers(ch_client, as_of())
        runners["derive:named-competitors"] = lambda: _named_competitors(ch_client, as_of())
        runners["ingest:policy"] = lambda: _policy(ch_client)
        runners["ingest:officials"] = lambda: _officials(ch_client)
        runners["ingest:investor-people"] = lambda: _investor_people(ch_client)
        runners["compute:investors"] = lambda: _investors(ch_client)
        runners["derive:ticker-epochs"] = lambda: _ticker_epochs(ch_client, as_of())
        runners["derive:listings"] = lambda: _listings(ch_client, as_of(), pg_conn)
        if pg_conn is not None:
            runners["ingest:profiles"] = lambda: _company_profiles(pg_conn, ch_client, as_of())
            runners["ingest:profiles-all"] = lambda: _company_profiles(pg_conn, ch_client, as_of(), full=True)
        runners["derive:prospectus-financials"] = lambda: _prospectus_financials(ch_client, as_of())
        runners["derive:segment-financials"] = lambda: _segment_financials(ch_client, as_of())
        runners["repair:13f-units"] = lambda: _repair_13f_units(ch_client)
        runners["ingest:deals"] = lambda: _deals(ch_client, as_of())
        runners["ingest:company-guidance"] = lambda: _company_guidance(ch_client, as_of(), recent_days=4)
        runners["ingest:company-guidance-all"] = lambda: _company_guidance(ch_client, as_of(), recent_days=None)
        runners["ingest:organic-growth"] = lambda: _organic_growth(ch_client, as_of(), recent_days=4)
        runners["ingest:organic-growth-all"] = lambda: _organic_growth(ch_client, as_of(), recent_days=None)
        runners["ingest:earnings-due"] = lambda: _ingest_earnings(ch_client, as_of(), bulk=False)
        runners["ingest:earnings-bulk"] = lambda: _ingest_earnings(ch_client, as_of(), bulk=True)
        runners["load:all"] = lambda: _load_all(ch_client, as_of(), pg_conn)
        runners["compute:metrics"] = lambda: _compute_metrics(ch_client, pg_conn)
        runners["compute:price-analytics"] = lambda: _compute_price_analytics(ch_client)
        runners["compute:ratings"] = lambda: _compute_ratings(ch_client)
        runners["audit:accuracy"] = lambda: _audit_accuracy(ch_client)
        runners["compute:market-snapshot"] = lambda: _compute_market_snapshot(ch_client)
        runners["compute:market-fear-greed"] = lambda: _compute_market_fear_greed(ch_client)
        runners["news:filings"] = lambda: _news_filings_live(ch_client)
        # Two weeks: a Mac asleep longer than the window lost what was filed in it (18-27 November 2026,
        # 1,200 filings). Those already stored are skipped, so a wide window costs one query.
        runners["news:filings-sweep"] = lambda: _news_filings(ch_client, 14)
        runners["news:macro"] = lambda: _news_macro(ch_client)
        runners["news:macro-calendar"] = lambda: _news_macro_calendar(ch_client)
        runners["ingest:treasury-curve"] = lambda: _macro("treasury", ch_client)
        runners["ingest:h15"] = lambda: _macro("h15", ch_client)
        runners["ingest:census"] = lambda: _macro("census", ch_client)
        runners["ingest:claims"] = lambda: _macro("claims", ch_client)
        runners["ingest:macro-catchup"] = lambda: _macro("catchup", ch_client)
        runners["news:gdelt"] = lambda: _news_gdelt(ch_client)
        runners["news:why"] = lambda: _news_why(ch_client, "close")
        runners["news:why-premarket"] = lambda: _news_why(ch_client, "premarket")
        runners["bootstrap:cusip"] = lambda: _bootstrap_cusip(pg_conn, ch_client)
        runners["backfill:ownership-symbols"] = lambda: _remap_ownership_symbols(
            pg_conn, ch_client)
    return runners


def unwired_jobs(runners: dict[str, Runner], jobs: dict = JOBS) -> list[str]:
    """Scheduled jobs with no runner (sources not yet built) — logged at startup
    so the gap is visible rather than a silent no-op."""
    return sorted(set(jobs) - set(runners))


def isolated_jobs() -> list[str]:
    """Jobs the scheduler runs in a process of their own: all but the polls.

    The scheduler is one long-lived process, and CPython rarely hands memory
    back to the OS: on 9 November 2026 it sat at 5.7 GiB resident in an
    11.7 GiB Docker VM, and ClickHouse, left ~4.5 GiB, failed 831 queries for
    memory. A child's memory goes back to the OS when it exits.

    And a job killed for memory in the scheduler's own process takes the
    scheduler with it, unrecorded: the container restarts, and the catch-up
    goes straight back into the job. derive:price-marks did that 75 times on
    11 November 2026, backfill:ownership-symbols on 22 December. Naming the
    heavy jobs one by one found each only after it had done so; the polls are
    small, run every few minutes, and are not caught up on.

    `SCHEDULER_ISOLATED_JOBS` (comma-separated, empty for none) replaces the
    list."""
    raw = os.environ.get("SCHEDULER_ISOLATED_JOBS")
    if raw is None:
        return [n for n in JOBS if n not in FAST_LANE and n not in LIVE_LANE]
    return [j.strip() for j in raw.split(",") if j.strip()]


def isolate(runners: dict[str, Runner], names=None) -> dict[str, Runner]:
    """The runner map with each named job run in a child (`run_isolated`)."""
    import functools

    names = isolated_jobs() if names is None else names
    return {name: functools.partial(run_isolated, name) if name in names else run
            for name, run in runners.items()}


def run_isolated(name: str, target: Callable | None = None) -> int:
    """Run one job in a fresh process and return its row count, or raise
    with its error's text, as the job would have in this one: `run_jobs`
    records the outcome to job_runs unchanged.

    Spawned, not forked: a fork would share the very heap this exists to
    give back, and the fast lane's threads and connections with it. The
    child builds its own clients, and prints to the same stdout."""
    import multiprocessing

    ctx = multiprocessing.get_context("spawn")
    recv, send = ctx.Pipe(duplex=False)
    proc = ctx.Process(target=target or _isolated_job, args=(name, send), name=f"job {name}")
    proc.start()
    send.close()  # the child's end: EOF here once it exits
    try:
        outcome = recv.recv()
    except EOFError:
        outcome = None
    finally:
        recv.close()
        proc.join()
    if outcome is None:
        # SIGKILL is the container's memory limit (or the kernel's) at work.
        why = ", killed: out of memory?" if proc.exitcode == -9 else ""
        raise RuntimeError(f"{name}: its process exited with code {proc.exitcode} "
                           f"and no result{why}")
    status, value = outcome
    if status == "error":
        raise RuntimeError(value)
    return value


def volunteer_for_oom_kill(path: str = "/proc/self/oom_score_adj") -> None:
    """Have the kernel kill this process first when the container is out of
    memory. It takes the highest score, by size: with a job in each of several
    lanes that could otherwise be the scheduler, and its death ends them all."""
    try:
        with open(path, "w") as f:
            f.write("1000")
    except OSError:
        pass  # not Linux


def _isolated_job(name: str, send) -> None:  # pragma: no cover - runs in a child process
    """The child's side of `run_isolated`: one job, own connections."""
    from src.observability import configure_logging, init_sentry

    volunteer_for_oom_kill()
    configure_logging()
    init_sentry("scheduler")
    conn = None
    try:
        if os.environ.get("DATABASE_URL"):
            from src.db import pg

            conn = pg.connect()
        run = default_runners(pg_conn=conn, ch_client=lazy_ch_client()).get(name)
        if run is None:
            raise RuntimeError(f"{name}: not runnable in a child process")
        send.send(("ok", run()))
    except Exception as exc:  # noqa: BLE001 - reported to the parent, which records it
        send.send(("error", str(exc)))
    finally:
        send.close()
        if conn is not None:
            conn.close()
