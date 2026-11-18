"""Full silver->ClickHouse load against chdb: mismatched columns + string dates
load into a real Date column. Shims the clickhouse-connect client API over chdb.
"""
from __future__ import annotations

import types
from datetime import date, datetime

import pytest

chdb = pytest.importorskip("chdb")
pl = pytest.importorskip("polars")

from src.load import clickhouse  # noqa: E402


class _ChdbClient:
    """Minimal clickhouse-connect-shaped client backed by a chdb session."""

    def __init__(self, sess):
        self.sess = sess

    def query(self, sql):
        out = str(self.sess.query(sql, "TabSeparated")).strip()
        rows = [tuple(line.split("\t")) for line in out.splitlines()] if out else []
        return types.SimpleNamespace(result_rows=rows)

    def insert(self, table, data, column_names, settings=None):
        def fmt(v):
            if v is None:
                return "NULL"
            if isinstance(v, bool):
                return "1" if v else "0"
            if isinstance(v, (int, float)):
                return repr(v)
            if isinstance(v, (date, datetime)):
                return f"'{v.isoformat()}'"
            return "'" + str(v).replace("'", "''") + "'"
        cols = ", ".join(column_names)
        vals = ", ".join("(" + ", ".join(fmt(v) for v in row) + ")" for row in data)
        self.sess.query(f"INSERT INTO {table} ({cols}) VALUES {vals}")


def test_load_aligns_columns_and_dates_into_clickhouse(tmp_path):
    from chdb import session as chs

    sess = chs.Session()
    sess.query(
        "CREATE TABLE financials_std (symbol String, cik UInt64, period_end Date, "
        "period_type String, field String, value Float64, filed Date, "
        "ingested_at DateTime DEFAULT now()) ENGINE=MergeTree "
        "ORDER BY (symbol, period_end, field)")

    # silver: string dates, an extra column (map_version), and missing cols
    # (cik, ingested_at) the table defaults.
    path = tmp_path / "silver" / "financials_std" / "dt=2026-07-22" / "data.parquet"
    path.parent.mkdir(parents=True)
    pl.DataFrame({
        "symbol": ["AAA", "AAA"],
        "period_end": ["2025-12-31", "2025-09-30"],
        "period_type": ["quarterly", "quarterly"],
        "field": ["revenue", "revenue"],
        "value": [1000.0, 900.0],
        "filed": ["2026-02-01", "2025-11-01"],
        "map_version": ["v1", "v1"],          # silver-only -> dropped
    }).write_parquet(path)

    n = clickhouse.load(_ChdbClient(sess), "financials_std", "2026-07-22", data_dir=str(tmp_path))
    assert n == 2

    out = str(sess.query(
        "SELECT symbol, toString(period_end), value, cik FROM financials_std "
        "ORDER BY period_end DESC", "CSV")).strip().splitlines()
    # string date became a real Date; missing cik defaulted to 0
    assert out[0] == '"AAA","2025-12-31",1000,0'
    assert out[1] == '"AAA","2025-09-30",900,0'


def test_a_poll_loads_only_the_parts_it_wrote(tmp_path):
    """The real-time poller adds a part to the day's partition. Reloading the
    morning's parts with it put rows from before a normalizer change back in,
    stamped as new."""
    import os

    from chdb import session as chs

    sess = chs.Session()
    sess.query(
        "CREATE TABLE financials_std (symbol String, cik UInt64, period_end Date, "
        "period_type String, field String, value Float64, filed Date, "
        "ingested_at DateTime DEFAULT now()) ENGINE=MergeTree "
        "ORDER BY (symbol, period_end, field)")
    part = tmp_path / "silver" / "financials_std" / "dt=2026-10-23"
    part.mkdir(parents=True)

    def write(name, symbol):
        pl.DataFrame({"symbol": [symbol], "period_end": ["2026-06-30"],
                      "period_type": ["quarterly"], "field": ["revenue"],
                      "value": [1.0], "filed": ["2026-08-01"]}).write_parquet(part / name)

    write("part-morning-0000.parquet", "OLD")
    os.utime(part / "part-morning-0000.parquet", (1_000, 1_000))
    write("part-poll-0000.parquet", "NEW")
    n = clickhouse.load(_ChdbClient(sess), "financials_std", "2026-10-23",
                        data_dir=str(tmp_path), newer_than=2_000)
    assert n == 1
    assert str(sess.query("SELECT symbol FROM financials_std", "CSV")).strip() == '"NEW"'


def test_load_all_never_reinserts_a_part_it_already_loaded(tmp_path):
    """A replacing merge tree versioned on ingested_at lets a reloaded part
    written by older code replace the corrected rows of the same filings."""
    from chdb import session as chs

    sess = chs.Session()
    sess.query(
        "CREATE TABLE financials_std (symbol String, cik UInt64, period_end Date, "
        "period_type String, field String, value Float64, filed Date, "
        "ingested_at DateTime DEFAULT now()) ENGINE=MergeTree "
        "ORDER BY (symbol, period_end, field)")
    part = tmp_path / "silver" / "financials_std" / "dt=2026-10-20"
    part.mkdir(parents=True)
    pl.DataFrame({"symbol": ["AAA"], "period_end": ["2026-06-30"], "period_type": ["quarterly"],
                  "field": ["revenue"], "value": [1.0], "filed": ["2026-08-01"]}
                 ).write_parquet(part / "part-0000.parquet")
    client = _ChdbClient(sess)
    assert clickhouse.load(client, "financials_std", "2026-10-20", data_dir=str(tmp_path),
                           skip_loaded=True) == 1
    assert clickhouse.load(client, "financials_std", "2026-10-20", data_dir=str(tmp_path),
                           skip_loaded=True) == 0
    # A full replay still loads it.
    assert clickhouse.load(client, "financials_std", "2026-10-20", data_dir=str(tmp_path)) == 1


def test_a_part_rewritten_after_it_was_read_loads_again(tmp_path):
    """The marker carries the part's time as read, not the time the insert
    finished, so a rewrite during the load is not taken for loaded."""
    import os

    from chdb import session as chs

    sess = chs.Session()
    sess.query(
        "CREATE TABLE financials_std (symbol String, cik UInt64, period_end Date, "
        "period_type String, field String, value Float64, filed Date, "
        "ingested_at DateTime DEFAULT now()) ENGINE=MergeTree "
        "ORDER BY (symbol, period_end, field)")
    part = tmp_path / "silver" / "financials_std" / "dt=2026-10-20"
    part.mkdir(parents=True)
    path = part / "part-0000.parquet"
    pl.DataFrame({"symbol": ["AAA"], "period_end": ["2026-06-30"], "period_type": ["quarterly"],
                  "field": ["revenue"], "value": [1.0], "filed": ["2026-08-01"]}).write_parquet(path)
    os.utime(path, (1_000, 1_000))
    client = _ChdbClient(sess)
    assert clickhouse.load(client, "financials_std", "2026-10-20", data_dir=str(tmp_path),
                           skip_loaded=True) == 1
    assert os.path.getmtime(clickhouse.loaded_marker(str(path))) == 1_000
    os.utime(path, (1_001, 1_001))     # rewritten after the read
    assert clickhouse.load(client, "financials_std", "2026-10-20", data_dir=str(tmp_path),
                           skip_loaded=True) == 1


def test_a_large_part_is_inserted_in_bounded_batches(tmp_path):
    """A part is read and inserted a batch of rows at a time. The 16 November
    2026 13F bulk partition is one 4.9-million-row file; read whole and turned
    into Python rows it filled the scheduler's 4 GB, and the container was
    killed mid-load and restarted into the same load, about once a minute."""
    from chdb import session as chs

    sess = chs.Session()
    sess.query(
        "CREATE TABLE financials_std (symbol String, cik UInt64, period_end Date, "
        "period_type String, field String, value Float64, filed Date, "
        "ingested_at DateTime DEFAULT now()) ENGINE=MergeTree "
        "ORDER BY (symbol, period_end, field)")
    part = tmp_path / "silver" / "financials_std" / "dt=2026-11-16"
    part.mkdir(parents=True)
    n = 25
    pl.DataFrame({"symbol": [f"S{i:02d}" for i in range(n)], "period_end": ["2026-06-30"] * n,
                  "period_type": ["quarterly"] * n, "field": ["revenue"] * n,
                  "value": [float(i) for i in range(n)], "filed": ["2026-08-01"] * n}
                 ).write_parquet(part / "data.parquet", row_group_size=n)
    client = _ChdbClient(sess)
    sizes: list[int] = []
    insert = client.insert

    def counting_insert(table, data, column_names, settings=None):
        sizes.append(len(data))
        insert(table, data, column_names, settings)

    client.insert = counting_insert
    assert clickhouse.load(client, "financials_std", "2026-11-16", data_dir=str(tmp_path),
                           skip_loaded=True, batch_rows=10) == n
    assert sizes == [10, 10, 5]
    assert str(sess.query("SELECT count() FROM financials_std", "CSV")).strip() == str(n)
    # Marked loaded once the whole part is in.
    assert clickhouse.load(client, "financials_std", "2026-11-16", data_dir=str(tmp_path),
                           skip_loaded=True, batch_rows=10) == 0
