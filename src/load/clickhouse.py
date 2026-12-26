"""Load silver Parquet into ClickHouse (disposable serving layer).

Re-loading is safe (ReplacingMergeTree dedups on the ORDER BY key). The load is
schema-aware rather than a raw `insert_arrow`: it aligns silver columns to the
destination table (dropping silver-only columns, letting ClickHouse default
table-only ones) and coerces string dates to date/datetime objects — so a silver
file whose columns don't exactly match the table still loads. `_prepare` is pure
and unit-tested; `load` needs a live client for DESCRIBE + insert.
"""
from __future__ import annotations

import os
from datetime import date, datetime
from pathlib import Path

# silver dataset -> ClickHouse table
DATASET_TABLE = {
    "eod": "eod_bars",
    # IEX's free historical feed, rolled up to daily bars (ingest/iex_hist.py).
    # Its own table: in eod_bars an IEX bar would replace the vendor bar for the
    # same day (see ddl/029_eod_bars_iex.sql).
    "eod_iex": "eod_bars_iex",
    "financials_std": "financials_std",
    # The fails file carries a public-domain closing price and a settlement
    # failure balance. Parsed since the CUSIP map was built; never loaded,
    # because the dataset had no table to land in.
    "ftd": "fails_to_deliver",
    "institutional_holdings": "institutional_holdings",
    # The putCall half of the same INFOTABLE. A separate table, not a column on
    # the one above, because a put is not a holding and that table's sort key
    # cannot separate one manager's shares, puts and calls in a quarter.
    "institutional_option_positions": "institutional_option_positions",
    "insider_transactions": "insider_transactions",
    "activist_positions": "activist_positions",
    "crypto_ohlcv": "crypto_ohlcv",
    "fx": "fx_rates",
    "analyst_placements": "analyst_placements",
    # Vendor hubs and SEC filings are separate silver lineages that serve one
    # table: keeping the partitions apart stops one run overwriting the other,
    # and ReplacingMergeTree collapses a placement both sources carry.
    "analyst_placements_edgar": "analyst_placements",
    "company_profiles": "company_profiles",
    "company_narrative": "company_narrative",
    "adr_ratios": "adr_ratios",
    "class_shares": "class_shares",
    "revenue_breakdown": "revenue_breakdown",
    "officer_photos": "officer_photos",
    "corporate_actions": "corporate_actions",
    "eps_guidance": "eps_guidance",
    # EPS guidance from catch-all 8-Ks Jev flagged; see company_guidance_8k.
    "eps_guidance_8k": "eps_guidance",
    # The week's reporters' EPS outlook, read every morning (runtime._company_guidance).
    "eps_guidance_recent": "eps_guidance",
    "eps_reported": "eps_reported",
    "company_guidance": "company_guidance",
    # Guidance read from catch-all 8-Ks that Jev flagged (transform/eightk_classify):
    # its own lineage, so the daily earnings-release run cannot overwrite it.
    "company_guidance_8k": "company_guidance",
    # A foreign filer's outlook, read from the results releases of its 6-Ks
    # (ingest/sixk_results.guidance).
    "company_guidance_6k": "company_guidance",
    "eightk_classifications": "eightk_classifications",
    "corporate_deals": "corporate_deals",
    "eightk_events": "eightk_events",
    "earnings_releases": "earnings_releases",
    "earnings_projections": "earnings_projections",
    "business_peers": "business_peers",
    "description_terms": "description_terms",
    "named_competitors": "named_competitors",
    "ticker_epochs": "ticker_epochs",
    "listings": "listings",
    "prospectus_financials": "prospectus_financials",
    "segment_financials": "segment_financials",
    "segment_peers": "segment_peers",
    # Pro forma revenue pairs read beside each company's companyfacts (see
    # transform/proforma_revenue.py), for the Growth card's like-for-like line.
    "proforma_revenue": "proforma_revenue",
    "organic_growth_stated": "organic_growth_stated",
    "short_interest": "short_interest",
    "price_marks": "price_marks",
    "etf_holdings": "etf_holdings",
    # The newest N-PORT of private-markets funds, read from EDGAR ahead of the bulk set.
    "fund_holdings_edgar": "etf_holdings",
    "fund_vehicles": "fund_vehicles",
    "fund_filings": "fund_filings",
    "fund_filings_edgar": "fund_filings",
    "fund_nav": "fund_nav",
    "fund_tickers": "fund_tickers",
    "options_sentiment": "options_sentiment",
}


def silver_file(data_dir: str, dataset: str, date: str) -> Path:
    return Path(data_dir) / "silver" / dataset / f"dt={date}" / "data.parquet"


def _coerce(ch_type: str):
    """Return a converter for one ClickHouse column type.

    Besides parsing dates from strings, this fills nulls for NON-nullable
    destination columns: a source can legitimately omit a value (a Form 4 gift or
    vesting has no price), but inserting None into a plain Float64/Int/String
    raises. Nullable(...) columns keep their None.
    """
    nullable = ch_type.startswith("Nullable")
    inner = ch_type[9:-1] if nullable else ch_type

    if inner.startswith("DateTime"):
        def conv(v):
            if v is None or isinstance(v, datetime):
                return v
            if not str(v).strip():
                return None  # a blank field is a missing one, not a bad one
            return datetime.fromisoformat(str(v).replace("Z", "").strip())
    elif inner.startswith("Date"):
        def conv(v):
            if v is None or isinstance(v, date):
                return v
            if not str(v).strip():
                return None
            return date.fromisoformat(str(v)[:10])
    else:
        def conv(v):
            return v

    if nullable:
        return conv

    if inner.startswith(("Float", "Decimal")):
        return lambda v: 0.0 if v is None else conv(v)
    if inner.startswith(("Int", "UInt")):
        return lambda v: 0 if v is None else conv(v)
    if "String" in inner:
        return lambda v: "" if v is None else conv(v)
    return conv


# ClickHouse Date supports 1970-01-01 .. 2149-06-06. At universe scale a few
# filings carry periods outside that (ancient or mis-tagged), and one bad value
# fails the whole insert — so those rows are dropped rather than clamped, which
# would invent a fake period.
_CH_DATE_MIN = date(1970, 1, 1)
_CH_DATE_MAX = date(2149, 6, 6)


def _date_ok(v) -> bool:
    if v is None:
        return True
    if isinstance(v, datetime):
        v = v.date()
    return isinstance(v, date) and _CH_DATE_MIN <= v <= _CH_DATE_MAX


def _prepare(arrow_tbl, dest_schema: list[tuple[str, str]]) -> tuple[list[str], list[list]]:
    """Align an Arrow table to the destination (name, ch_type) schema.

    Keeps destination columns present in the silver file (in destination order),
    drops silver-only columns, and coerces date columns. Returns (column_names,
    row_data) ready for client.insert.
    """
    src = set(arrow_tbl.column_names)
    cols = [(n, t) for n, t in dest_schema if n in src]
    if not cols:
        raise ValueError("no overlapping columns between silver file and destination table")
    names = [n for n, _ in cols]
    convs = [_coerce(t) for _, t in cols]
    date_idx = [i for i, (_, t) in enumerate(cols) if "Date" in t]
    data = arrow_tbl.select(names).to_pydict()
    n = arrow_tbl.num_rows
    rows = []
    for i in range(n):
        row = [convs[c](data[names[c]][i]) for c in range(len(names))]
        if all(_date_ok(row[c]) for c in date_idx):
            rows.append(row)
    return names, rows


def silver_files(data_dir: str, dataset: str, date: str) -> list[Path]:
    """Every Parquet in a silver partition. A universe-scale ingest writes chunked
    `part-NNNN.parquet` files; smaller ones write a single `data.parquet`."""
    part_dir = Path(data_dir) / "silver" / dataset / f"dt={date}"
    return sorted(part_dir.glob("*.parquet"))


def loaded_marker(path: str) -> str:
    """The file beside a silver part that records it was inserted."""
    return f"{path}.loaded"


def mark_loaded(path: str, written_ns: int) -> None:
    """Record that the part, as it stood at `written_ns`, is in ClickHouse.

    The time goes inside the marker as well as on it. Docker Desktop's bind
    mount keeps the time set on a file to the second and the part's own to the
    nanosecond, so by file times alone nearly every loaded part read as newer
    than its marker: load:all put 11.9 million rows back in on 20 November
    2026, superseded 13F rows among them."""
    marker = loaded_marker(path)
    with open(marker, "w") as f:
        f.write(str(written_ns))
    os.utime(marker, ns=(written_ns, written_ns))


def is_loaded(path: str) -> bool:
    """Whether the part as it stands now has been inserted."""
    marker = loaded_marker(path)
    try:
        with open(marker) as f:
            recorded = f.read().strip()
    except FileNotFoundError:
        return False
    written = os.stat(path).st_mtime_ns
    if recorded:
        return int(recorded) == written
    # A marker from before the time was written into it: good to the second.
    return os.stat(marker).st_mtime_ns // 10**9 >= written // 10**9


#: Rows read and inserted at once. One part can be universe-scale: the 16
#: November 2026 13F bulk partition was a single 4.9-million-row file, and
#: read whole into Python rows it took the scheduler past its 4 GB and into a
#: restart loop. About 200k rows of a wide table is a few hundred MB.
LOAD_BATCH_ROWS = 200_000


#: The sort key before ownership joined it. A trade stored under it has
#: ownership '' and accession ''.
_INSIDER_OLD_KEY = "symbol, txn_date, insider_name, code, price, shares"
#: Above this many symbols a supersede scans the whole table instead of
#: listing them.
_SUPERSEDE_SYMBOL_LIMIT = 2000


def _legacy_where(symbols: list[str] | None) -> str:
    """Legacy rows (ownership '' and accession '') whose trade is also stored
    with an ownership. The accession test keeps a row the current code wrote
    for a filing that named no ownership, which is not a legacy row."""
    scope = ""
    if symbols is not None and len(symbols) <= _SUPERSEDE_SYMBOL_LIMIT:
        lit = ", ".join("'" + sym.replace("\\", "\\\\").replace("'", "\\'") + "'"
                        for sym in sorted(set(symbols)))
        scope = f" AND symbol IN ({lit})"
    return (f"ownership = '' AND accession = ''{scope} AND ({_INSIDER_OLD_KEY}) IN "
            f"(SELECT {_INSIDER_OLD_KEY} FROM insider_transactions WHERE ownership != ''{scope})")


def legacy_twins(client, symbols: list[str] | None = None) -> int:
    """How many stored legacy insider rows have a twin carrying an ownership."""
    return int(client.query(
        f"SELECT count() FROM insider_transactions FINAL WHERE {_legacy_where(symbols)}"
    ).result_rows[0][0])


def supersede_insider(client, symbols: list[str] | None = None) -> int:
    """Delete legacy insider rows whose trade is now stored with an ownership.

    Rows written before ownership joined the key sit under (…, '', ''), and the
    same trade arriving later, from a bulk reload, the backfill or a rebuild, is
    a different key, so both stay and every insider metric counts it twice. This
    runs after every load into the table and at the end of a rebuild. A legacy
    row with no twin is kept: its filing may have no bronze to re-derive it from.
    Returns the rows removed. A table without the ownership column (DDL 059 not
    yet applied) is left alone."""
    cols = {r[0] for r in client.query("DESCRIBE TABLE insider_transactions").result_rows}
    if "ownership" not in cols or "accession" not in cols:
        return 0
    n = legacy_twins(client, symbols)
    if n:
        client.command(f"ALTER TABLE insider_transactions DELETE WHERE {_legacy_where(symbols)} "
                       "SETTINGS mutations_sync = 1")
    return n


def load(client, dataset: str, date: str, data_dir: str | None = None,
         newer_than: float | None = None, skip_loaded: bool = False,
         files: list | None = None, batch_rows: int | None = None,
         supersede: bool = True) -> int:
    """Insert a silver partition into its ClickHouse table. Each Parquet part is
    read and inserted `batch_rows` rows at a time (LOAD_BATCH_ROWS), so memory
    stays bounded however large one part is. Returns total row count.

    `newer_than` (a POSIX time) loads only the parts written since then. A
    poller that adds one part to the day's partition must not reload the
    others: besides the cost, a part written before a normalizer change goes
    back in with a fresh `ingested_at`, outranking the corrected rows — on
    23 October 2026 every five-minute poll re-inserted ~230k rows of a part
    from the morning, total equity and restricted cash among them.

    `files` loads just those parts of the partition (`rebuild.rebuild` goes
    part by part, in write order)."""
    data_dir = data_dir or os.environ.get("DATA_DIR", "./data")
    table = DATASET_TABLE[dataset]
    files = files if files is not None else silver_files(data_dir, dataset, date)
    if not files:
        raise FileNotFoundError(silver_file(data_dir, dataset, date))
    if newer_than is not None:
        files = [f for f in files if os.path.getmtime(f) >= newer_than]
    if skip_loaded:
        # A part counts as loaded when its marker records it as it stands.
        # Re-inserting one is not harmless: the serving tables are replacing
        # merge trees versioned on ingested_at, so a part written by older code
        # wins over the corrected row for the same filing.
        files = [f for f in files if not is_loaded(str(f))]
    import pyarrow as pa
    import pyarrow.parquet as pq

    from src.ingest import thirteenf_standing

    dest_schema = [(r[0], r[1]) for r in client.query(f"DESCRIBE TABLE {table}").result_rows]
    # 13F reports since restated stay in silver; loaded, they come back as held.
    standing = thirteenf_standing.read(data_dir) if dataset in thirteenf_standing.DATASETS else {}
    same_day = thirteenf_standing.read_same_day(data_dir) if dataset in thirteenf_standing.DATASETS else {}
    total = 0
    loaded_symbols: set[str] = set()
    for path in files:
        # The marker takes the part's time as read: a part rewritten while it
        # loads is then newer than its marker and loads again next time.
        written = os.stat(path).st_mtime_ns
        for batch in pq.ParquetFile(path).iter_batches(batch_size=batch_rows or LOAD_BATCH_ROWS):
            if batch.num_rows == 0:
                continue
            names, rows = _prepare(pa.Table.from_batches([batch]), dest_schema)
            del batch
            if standing or same_day:
                rows = [r for r in rows
                        if not thirteenf_standing.outdated(standing, names, r, same_day, written)]
                if not rows:
                    continue
            # A full-history load spans >100 monthly partitions in one block; raise the
            # cap (these are controlled bulk loads, not the ad-hoc inserts it guards).
            client.insert(table, rows, column_names=names,
                          settings={"max_partitions_per_insert_block": 100_000})
            total += len(rows)
            if table == "insider_transactions" and "symbol" in names:
                loaded_symbols.update(r[names.index("symbol")] for r in rows)
            del rows
        # Marked only once every batch is in: a part killed half-way loads
        # again in full (the replacing merge trees absorb the repeated rows).
        mark_loaded(str(path), written)
    if table == "insider_transactions" and supersede and loaded_symbols:
        # The rows are in and marked loaded: a failed supersede must not fail
        # the load (the poller would retry rows it already has). The next load
        # into the table supersedes again, and `--supersede-only` repairs by hand.
        try:
            supersede_insider(client, sorted(loaded_symbols))
        except Exception as exc:  # noqa: BLE001 - logged; the load itself succeeded
            print(f"[load] insider_transactions supersede failed: {str(exc)[:200]}", flush=True)
    return total


def replace_older(ch, table: str, started, n: int, symbols: list[str] | None = None) -> None:  # pragma: no cover - db
    """After a load of `n` rows, delete the table's rows from before `started`
    (all, or `symbols`'), so a symbol a rebuild no longer yields does not
    linger: `load` only inserts. An empty load deletes nothing."""
    if n <= 0:
        return
    where = "ingested_at < %(t)s"
    params = {"t": started}
    if symbols is not None:
        if not symbols:
            return
        where += " AND symbol IN %(s)s"
        params["s"] = symbols
    ch.command(f"DELETE FROM {table} WHERE {where}", parameters=params)
