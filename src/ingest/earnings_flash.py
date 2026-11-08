"""A company's new quarter, in findata minutes after it reports.

An earnings release is an 8-K under Item 2.02, accepted on EDGAR within minutes
of the announcement — 45% of after-close releases since January 2025 arrived
between 4:00 and 4:15pm ET. The live 8-K feed names each filing's items, so a
release is recognised without opening it. For each one:

1. the quarter is read from the press release and checked against what the
   company already filed (`flash_results`);
2. its release date is recorded and the next quarter projected from it
   (`earnings_dates`);
3. the guidance it states is read (`company_guidance`);
4. its stored metrics are recomputed in the morning sweep (the served ratios
   are computed on read, so they are current as soon as the rows load).

`poll` reads the live feed (every two minutes through the trading day);
`sweep` reads the last days' 8-K events, so a release missed while the
scheduler was down — or the machine asleep — is picked up the next morning.
"""

from __future__ import annotations

import os
from datetime import date, timedelta

RESULTS_ITEM = "2.02"


def _symbols_by_cik(ch) -> dict[int, list[str]]:  # pragma: no cover - needs ClickHouse
    out: dict[int, list[str]] = {}
    for sym, cik in ch.query(
        "SELECT symbol, any(cik) FROM company_profiles FINAL WHERE cik > 0 GROUP BY symbol"
    ).result_rows:
        out.setdefault(int(cik), []).append(sym)
    return out


def releases_in(filings: list[dict]) -> list[dict]:
    """The earnings releases among feed entries."""
    return [
        f
        for f in filings
        if f.get("form", "").upper().startswith("8-K") and RESULTS_ITEM in (f.get("items") or [])
    ]


def process(
    ch, filings: list[dict], as_of: str, data_dir: str | None = None
) -> tuple[list[dict], set[str]]:  # pragma: no cover
    """Ingest each release; returns (the filings handled, the symbols touched).

    A filing whose exhibit could not be fetched is not returned, so it is not
    marked seen and the next poll tries it again. One that was read but yielded
    nothing (no filed history to check against) is returned: trying again would
    give the same answer.
    """
    from src.ingest import company_guidance, earnings_dates, flash_results
    from src.load.clickhouse import load

    data_dir = data_dir or os.environ.get("DATA_DIR", "./data")
    by_cik = _symbols_by_cik(ch)
    done, dirty = [], set()
    for f in filings:
        cik = int(f["cik"])
        symbols = by_cik.get(cik)
        if not symbols:
            done.append(f)  # not a company we cover
            continue
        filed = date.fromisoformat(f["filed"])
        try:
            res = flash_results.ingest(ch, cik, f["accession"], filed, symbols, data_dir, as_of)
        except Exception as exc:  # noqa: BLE001 - one filer must not stop the poll
            print(f"[flash] {symbols[0]} {f['accession']}: {str(exc)[:120]}", flush=True)
            continue
        if res is not None:
            print(
                f"[flash] {symbols[0]} {res.period_end} Q{res.fiscal_quarter}: "
                f"{len(res.quarter)} fields, {len(res.rejected)} skipped",
                flush=True,
            )
        try:
            rel, proj = earnings_dates.build(
                {cik: earnings_dates.fetch_one(cik)[1]},
                earnings_dates._cik_symbols(),
                date.fromisoformat(as_of),
            )
            part = f"{as_of}-flash-{cik}"
            earnings_dates._write(rel, proj, part, data_dir)
            earnings_dates._load(ch, part)
        except Exception as exc:  # noqa: BLE001 - the quarter is in; the dates retry tonight
            print(f"[flash] {symbols[0]} dates: {str(exc)[:120]}", flush=True)
        try:
            company_guidance.ingest({s: cik for s in symbols}, ch=ch, as_of=as_of)
            # Only this run's part: the day's earlier ones are already in.
            load(ch, "company_guidance", as_of, skip_loaded=True)
        except Exception as exc:  # noqa: BLE001
            print(f"[flash] {symbols[0]} guidance: {str(exc)[:120]}", flush=True)
        done.append(f)
        dirty.update(symbols)
    return done, dirty


def _finish(pg_conn, done: list[dict], dirty: set[str]) -> int:  # pragma: no cover
    from src.db import pg

    pg.mark_seen(pg_conn, [{**f, "form": f.get("form") or "8-K"} for f in done])
    return len(dirty)


def _recompute_recent(ch, as_of: str, days: int) -> int:  # pragma: no cover - needs ClickHouse
    """Recompute the stored metrics of every company read from a release lately.

    Not done in the poll: it takes about two minutes a company, and a 4pm ET
    poll can hold thirty releases. Nothing waits on it — ratios, the trailing
    twelve months and valuation are computed from the statements when read, so
    a company's new quarter is served the moment its rows load. The stored
    metric grid this refreshes is the slower, filler layer.
    """
    from src.load import compute

    since = date.fromisoformat(as_of) - timedelta(days=days)
    syms = [
        r[0]
        for r in ch.query(
            "SELECT DISTINCT symbol FROM financials_std WHERE startsWith(tag, '8-K:') "
            "AND filed >= {since:Date}",
            parameters={"since": since},
        ).result_rows
    ]
    if syms:
        compute.materialize(ch, as_of=as_of, symbols=sorted(syms))
    return len(syms)


def poll(ch, pg_conn, as_of: str, count: int = 100) -> int:  # pragma: no cover - network
    """New earnings releases on the live 8-K feed."""
    from src.db import pg
    from src.ingest import realtime

    found = releases_in(realtime.fetch_current("8-K", count))
    fresh = realtime.new_filings(found, pg.seen_among(pg_conn, [f["accession"] for f in found]))
    if not fresh:
        return 0
    done, dirty = process(ch, fresh, as_of)
    return _finish(pg_conn, done, dirty)


def sweep(ch, pg_conn, as_of: str, days: int = 5) -> int:  # pragma: no cover - needs services
    """Earnings releases of the last `days` the live poll did not handle."""
    from src.db import pg

    since = date.fromisoformat(as_of) - timedelta(days=days)
    rows = ch.query(
        "SELECT e.accession, toString(e.filed), p.cik FROM eightk_events AS e FINAL "
        "INNER JOIN (SELECT symbol, any(cik) AS cik FROM company_profiles FINAL "
        "            GROUP BY symbol) AS p "
        "  ON p.symbol = e.symbol "
        "WHERE e.filed >= {since:Date} "
        "  AND positionCaseInsensitive(e.items, 'Results of Operations') > 0",
        parameters={"since": since},
    ).result_rows
    seen = pg.seen_among(pg_conn, [r[0] for r in rows])
    todo, batch = [], set()
    for acc, filed, cik in rows:
        if acc in seen or acc in batch:
            continue
        batch.add(acc)
        todo.append({"accession": acc, "filed": filed, "cik": str(cik), "form": "8-K"})
    n = 0
    if todo:
        done, dirty = process(ch, todo, as_of)
        n = _finish(pg_conn, done, dirty)
    from src.ingest import flash_results
    from src.load import compute

    retired = flash_results.retire_misdated(ch)
    if retired:
        print(f"[flash] {len(retired)} misdated release quarter(s) dropped: {retired[:10]}")
        compute.materialize(ch, as_of=as_of, symbols=retired)
    _recompute_recent(ch, as_of, days=2)
    return n
