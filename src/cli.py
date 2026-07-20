"""findata CLI (typer). Thin entrypoints; each command is idempotent.

    findata ingest stooq_eod --date 2026-07-15
    findata ingest stooq_eod --backfill 2026-01-01 2026-07-15
    findata load eod --date 2026-07-15
    findata create-api-key --plan pro --email you@example.com
"""
from __future__ import annotations

import typer

app = typer.Typer(add_completion=False, help="findata pipeline CLI")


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
    import os

    import clickhouse_connect

    from src.load import clickhouse

    client = clickhouse_connect.get_client(
        host=os.environ.get("CLICKHOUSE_HOST", "localhost"),
        port=int(os.environ.get("CLICKHOUSE_PORT", "8123")),
    )
    n = clickhouse.load(client, dataset, date)
    typer.echo(f"loaded {n} rows into {clickhouse.DATASET_TABLE[dataset]}")


@app.command("create-api-key")
def create_api_key(plan: str = typer.Option("free"), email: str = typer.Option(...)) -> None:
    """Mint an API key (shown once); sha256 stored with its plan."""
    from src.api import auth, keys

    key, key_hash = auth.mint_key()
    keys.store(key_hash, plan, email)
    typer.echo(f"plan={plan} email={email}")
    typer.echo(f"API key (shown once): {key}")


@app.command("rebuild-clickhouse")
def rebuild_clickhouse() -> None:
    """Drop + reload ClickHouse entirely from silver (disposable serving layer)."""
    import os

    import clickhouse_connect

    from src.load import rebuild

    client = clickhouse_connect.get_client(
        host=os.environ.get("CLICKHOUSE_HOST", "localhost"),
        port=int(os.environ.get("CLICKHOUSE_PORT", "8123")),
        username=os.environ.get("CLICKHOUSE_USER", "default"),
        password=os.environ.get("CLICKHOUSE_PASSWORD", ""),
    )
    n = rebuild.rebuild(client)
    typer.echo(f"rebuilt ClickHouse from silver: {n} rows loaded")


@app.command("compute-metrics")
def compute_metrics() -> None:
    """Materialize the metric registry into metric_values (run after a load/rebuild)."""
    import os

    import clickhouse_connect

    from src.load import compute

    client = clickhouse_connect.get_client(
        host=os.environ.get("CLICKHOUSE_HOST", "localhost"),
        port=int(os.environ.get("CLICKHOUSE_PORT", "8123")),
        username=os.environ.get("CLICKHOUSE_USER", "default"),
        password=os.environ.get("CLICKHOUSE_PASSWORD", ""),
    )
    passes = compute.materialize(client)
    typer.echo(f"materialized {passes} metric/score passes into metric_values")


@app.command("seed-demo")
def seed_demo() -> None:
    """Populate a few well-known companies end-to-end for local testing:
    EDGAR fundamentals -> ClickHouse -> materialized metric_values. Needs
    SEC_USER_AGENT set and ClickHouse reachable."""
    import os
    from datetime import UTC, datetime

    import clickhouse_connect

    from src.ingest.edgar import EdgarFundamentalsScraper
    from src.load import clickhouse, compute

    ciks = {"AAPL": "320193", "MSFT": "789019", "NVDA": "1045810",
            "GOOGL": "1652044", "JPM": "19617", "KO": "21344"}
    as_of = datetime.now(UTC).date().isoformat()
    client = clickhouse_connect.get_client(
        host=os.environ.get("CLICKHOUSE_HOST", "localhost"),
        port=int(os.environ.get("CLICKHOUSE_PORT", "8123")),
        username=os.environ.get("CLICKHOUSE_USER", "default"),
        password=os.environ.get("CLICKHOUSE_PASSWORD", ""),
        database=os.environ.get("CLICKHOUSE_DB", "findata"),
    )
    total = 0
    for tkr, cik in ciks.items():
        EdgarFundamentalsScraper(cik).run(as_of)  # -> silver (overwrites the partition)
        n = clickhouse.load(client, "financials_std", as_of)  # load this company
        total += n
        typer.echo(f"  {tkr}: loaded {n} rows")
    typer.echo(f"loaded {total} financials rows; materializing metrics...")
    passes = compute.materialize(client, as_of=as_of)
    typer.echo(f"done: {passes} metric passes. Try /v1/rank?metric=roe and "
               "/v1/screen?filter=roe:gte:15")


if __name__ == "__main__":
    app()
