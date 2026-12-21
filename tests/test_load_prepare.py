"""Schema-aware load: column alignment + date coercion (pure)."""
from __future__ import annotations

from datetime import date, datetime

import pytest

pa = pytest.importorskip("pyarrow")

from src.load.clickhouse import _coerce, _prepare  # noqa: E402


def test_coerce_dates_and_passthrough():
    assert _coerce("Date")("2025-12-31") == date(2025, 12, 31)
    assert _coerce("Date")(None) is None
    assert _coerce("Date")(date(2025, 1, 1)) == date(2025, 1, 1)   # idempotent
    assert _coerce("DateTime")("2025-12-31 10:00:00") == datetime(2025, 12, 31, 10, 0, 0)
    assert _coerce("Float64")(1.5) == 1.5
    assert _coerce("LowCardinality(String)")("x") == "x"


def test_prepare_aligns_to_dest_order_drops_extras_coerces_dates():
    tbl = pa.table({
        "symbol": ["AAA", "BBB"],
        "period_end": ["2025-12-31", "2025-09-30"],   # string -> Date
        "value": [1.0, 2.0],
        "extra_silver_col": ["x", "y"],               # not in dest -> dropped
    })
    dest = [("symbol", "LowCardinality(String)"),
            ("cik", "UInt64"),                        # table-only -> skipped (CH defaults it)
            ("period_end", "Date"),
            ("value", "Float64"),
            ("ingested_at", "DateTime")]              # table-only -> skipped
    names, rows = _prepare(tbl, dest)

    assert names == ["symbol", "period_end", "value"]   # destination order, intersection only
    assert rows[0] == ["AAA", date(2025, 12, 31), 1.0]
    assert rows[1] == ["BBB", date(2025, 9, 30), 2.0]


def test_coerce_fills_nulls_for_non_nullable_columns():
    # a Form 4 gift/vesting has no price -> None into a plain Float64 would raise
    assert _coerce("Float64")(None) == 0.0
    assert _coerce("UInt64")(None) == 0
    assert _coerce("LowCardinality(String)")(None) == ""
    assert _coerce("Date")(None) is None            # dates stay None (no sane default)
    # Nullable columns keep their None
    assert _coerce("Nullable(Float64)")(None) is None
    assert _coerce("Nullable(String)")(None) is None
    # real values still pass through / parse
    assert _coerce("Float64")(1.5) == 1.5
    assert _coerce("Nullable(Date)")("2025-12-31") == date(2025, 12, 31)


def test_prepare_drops_rows_with_out_of_range_dates():
    """ClickHouse Date is 1970..2149; one bad value fails the whole insert, so at
    universe scale those rows are dropped rather than sinking the batch."""
    tbl = pa.table({
        "symbol": ["OK", "ANCIENT", "FUTURE"],
        "period_end": ["2025-12-31", "1830-06-30", "2200-01-01"],
        "value": [1.0, 2.0, 3.0],
    })
    dest = [("symbol", "String"), ("period_end", "Date"), ("value", "Float64")]
    names, rows = _prepare(tbl, dest)
    assert names == ["symbol", "period_end", "value"]
    assert [r[0] for r in rows] == ["OK"]      # both out-of-range rows dropped


def test_prepare_errors_when_no_columns_overlap():
    with pytest.raises(ValueError):
        _prepare(pa.table({"foo": [1]}), [("bar", "Float64")])


def test_a_marker_on_a_whole_second_filesystem_still_counts_as_loaded(tmp_path):
    """Docker Desktop's bind mount keeps a marker's time to the second and the
    part's to the nanosecond, so every marker read as older than its part and
    load:all put 11.9 million rows back in on 20 November 2026."""
    import os

    from src.load import clickhouse

    part = tmp_path / "part-0000.parquet"
    part.write_bytes(b"x")
    ns = 1_794_327_092_949_384_153
    os.utime(part, ns=(ns, ns))
    assert not clickhouse.is_loaded(str(part))
    clickhouse.mark_loaded(str(part), os.stat(part).st_mtime_ns)
    marker = clickhouse.loaded_marker(str(part))
    whole = ns // 10**9 * 10**9
    os.utime(marker, ns=(whole, whole))
    assert clickhouse.is_loaded(str(part))
    later = ns + 1_000                         # rewritten within the same second
    os.utime(part, ns=(later, later))
    assert not clickhouse.is_loaded(str(part))


def test_a_marker_written_before_it_carried_the_time_is_read_to_the_second(tmp_path):
    import os

    from src.load import clickhouse

    part = tmp_path / "p.parquet"
    part.write_bytes(b"x")
    os.utime(part, ns=(5_900_000_000, 5_900_000_000))
    marker = clickhouse.loaded_marker(str(part))
    open(marker, "w").close()
    os.utime(marker, (5, 5))
    assert clickhouse.is_loaded(str(part))
    os.utime(part, (6, 6))
    assert not clickhouse.is_loaded(str(part))
