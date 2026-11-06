"""findata CLI (typer). Thin entrypoints; each command is idempotent.

    findata ingest edgar --cik 320193 --date 2026-07-15
    findata backfill-ownership --start 2026-01-01 --end 2026-07-15
    findata load eod --date 2026-07-15
    findata create-api-key --plan pro --email you@example.com
"""
from __future__ import annotations

import typer

app = typer.Typer(add_completion=False, help="findata pipeline CLI")


def _ch_client():
    """ClickHouse client from env (user/password/database included)."""
    import os

    import clickhouse_connect

    return clickhouse_connect.get_client(
        host=os.environ.get("CLICKHOUSE_HOST", "localhost"),
        port=int(os.environ.get("CLICKHOUSE_PORT", "8123")),
        username=os.environ.get("CLICKHOUSE_USER", "default"),
        password=os.environ.get("CLICKHOUSE_PASSWORD", ""),
        database=os.environ.get("CLICKHOUSE_DB", "findata"),
        # The pipeline's work is background work: capped, it leaves cores for
        # the API's queries. Uncapped, the metrics compute took all ten and
        # the app's pages waited 30s+ behind it.
        settings={"max_threads": int(os.environ.get("CLICKHOUSE_BACKGROUND_MAX_THREADS", "6"))},
    )


@app.command()
def ingest(
    source: str = typer.Argument(..., help="edgar | symbols"),
    cik: str = typer.Option(None, help="edgar: single CIK (batch-all runs via the scheduler)"),
    date: str = typer.Option(None, help="YYYY-MM-DD run/partition date"),
) -> None:
    """Run a source's fetch -> bronze -> parse -> silver."""
    from datetime import UTC, datetime

    as_of = date or datetime.now(UTC).date().isoformat()
    if source == "edgar":
        from src.ingest.edgar import EdgarFundamentalsScraper

        if not cik:
            raise typer.BadParameter("edgar needs --cik (batch-all runs via the scheduler)")
        silver = EdgarFundamentalsScraper(cik).run(as_of)
        typer.echo(f"edgar CIK={cik} -> {silver}")
    elif source == "symbols":
        from src.ingest.symbols import fetch_symbols

        typer.echo(f"symbols fetched: {len(fetch_symbols())} (persisted via the scheduler)")
    else:
        raise typer.BadParameter(f"unknown source: {source}")


@app.command()
def load(dataset: str = typer.Argument(...), date: str = typer.Option(...)) -> None:
    """Load silver Parquet for a dataset/date into ClickHouse."""
    from src.load import clickhouse

    client = _ch_client()
    n = clickhouse.load(client, dataset, date)
    typer.echo(f"loaded {n} rows into {clickhouse.DATASET_TABLE[dataset]}")


@app.command("create-api-key")
def create_api_key(plan: str = typer.Option("free"), email: str = typer.Option(...)) -> None:
    """Mint an API key (shown once); sha256 stored with its plan.

    `--plan internal` mints a first-party key: it is exempt from the price-feed
    licence gate, so it must only ever be issued to our own services, never to a
    customer. See `api/licensing.py`.
    """
    from src.api import auth, keys

    if plan not in auth.PLANS:
        # An unknown name used to fall through to `free` at lookup time, so a
        # typo minted a working key on the wrong plan and nothing said so.
        raise typer.BadParameter(
            f"unknown plan {plan!r}; have {sorted(auth.PLANS)}", param_hint="--plan")

    key, key_hash = auth.mint_key()
    keys.store(key_hash, plan, email)
    typer.echo(f"plan={plan} email={email}")
    if auth.plan_for(plan).internal:
        typer.echo("NOTE: internal key — exempt from the redistribution gate. "
                   "Do not issue to customers.")
    typer.echo(f"API key (shown once): {key}")


@app.command("rebuild-clickhouse")
def rebuild_clickhouse() -> None:
    """Drop + reload ClickHouse entirely from silver (disposable serving layer)."""
    from src.load import rebuild

    client = _ch_client()
    n = rebuild.rebuild(client)
    typer.echo(f"rebuilt ClickHouse from silver: {n} rows loaded")


@app.command("compute-metrics")
def compute_metrics(
    batch_size: int = typer.Option(400, help="symbols per batch (bounds memory)"),
    symbols: str = typer.Option(None, help="comma-separated: incremental refresh of just these"),
) -> None:
    """Materialize the metric registry into metric_values (run after a load/rebuild).
    Full rebuild by default; --symbols does an incremental refresh."""
    from src.load import compute

    syms = [s.strip().upper() for s in symbols.split(",") if s.strip()] if symbols else None
    n = compute.materialize(_ch_client(), symbols=syms, batch_size=batch_size)
    scope = f"{len(syms)} symbol(s)" if syms else "full universe"
    typer.echo(f"materialized {n} distinct metrics ({scope})")


@app.command("backfill-ownership")
def backfill_ownership_cmd(
    start: str = typer.Option(..., help="start date YYYY-MM-DD (inclusive)"),
    end: str = typer.Option(..., help="end date YYYY-MM-DD (inclusive)"),
    datasets: str = typer.Option(
        None, help="comma-separated subset: insider_transactions,institutional_holdings,"
        "activist_positions (default: all)"),
) -> None:
    """Backfill ownership (Form 4 / 13F / 13D-G) over a date range by iterating the
    EDGAR daily index; loads each date into ClickHouse. Needs DATABASE_URL + SEC_USER_AGENT."""
    from src.backfill import backfill_ownership
    from src.db import pg

    ds = [d.strip() for d in datasets.split(",") if d.strip()] if datasets else None
    results = backfill_ownership(pg.connect(), _ch_client(), start, end, datasets=ds)
    total = {k: 0 for k in next(iter(results.values()), {})}
    for day in results.values():
        for k, v in day.items():
            total[k] += v
    typer.echo(f"backfilled {len(results)} day(s); rows: {total}")


@app.command("backfill-crypto")
def backfill_crypto_cmd(
    pairs: str = typer.Option(None, help="comma-separated, e.g. BTC/USD,ETH/USD (default set)"),
) -> None:
    """Backfill full crypto price history -> ClickHouse (populates 52w/1y/volatility)."""
    from src.backfill import backfill_crypto

    ps = [p.strip().upper() for p in pairs.split(",") if p.strip()] if pairs else None
    n = backfill_crypto(_ch_client(), pairs=ps)
    typer.echo(f"backfilled {n} crypto bars")


@app.command("seed-demo")
def seed_demo() -> None:
    """Populate a few well-known companies end-to-end for local testing:
    EDGAR fundamentals -> ClickHouse -> materialized metric_values. Needs
    SEC_USER_AGENT set and ClickHouse reachable."""
    from datetime import UTC, datetime

    from src.ingest.edgar import EdgarFundamentalsScraper
    from src.load import clickhouse, compute

    ciks = {"AAPL": "320193", "MSFT": "789019", "NVDA": "1045810",
            "GOOGL": "1652044", "JPM": "19617", "KO": "21344"}
    as_of = datetime.now(UTC).date().isoformat()
    client = _ch_client()
    total = 0
    for tkr, cik in ciks.items():
        EdgarFundamentalsScraper(cik, symbol=tkr).run(as_of)  # -> silver (overwrites partition)
        n = clickhouse.load(client, "financials_std", as_of)  # load this company
        total += n
        typer.echo(f"  {tkr}: loaded {n} rows")
    typer.echo(f"loaded {total} financials rows; materializing metrics...")
    passes = compute.materialize(client, as_of=as_of)
    typer.echo(f"done: {passes} metric passes. Try /v1/rank?metric=roe and "
               "/v1/screen?filter=roe:gte:15")


if __name__ == "__main__":
    app()
