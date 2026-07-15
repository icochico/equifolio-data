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
    source: str = typer.Argument(..., help="e.g. stooq_eod, edgar, ccxt_crypto, fx"),
    date: str = typer.Option(None, help="YYYY-MM-DD single date"),
    backfill: tuple[str, str] = typer.Option((None, None), help="FROM TO (inclusive)"),
) -> None:
    """Run a source's fetch -> bronze -> parse -> silver for a date or range."""
    typer.echo(f"[stub] ingest source={source} date={date} backfill={backfill}")


@app.command()
def load(dataset: str = typer.Argument(...), date: str = typer.Option(None)) -> None:
    """Load silver Parquet for a dataset/date into ClickHouse."""
    typer.echo(f"[stub] load dataset={dataset} date={date}")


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
    typer.echo("[stub] rebuild-clickhouse from silver")


if __name__ == "__main__":
    app()
