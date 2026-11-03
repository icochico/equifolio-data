"""ClickHouse migration splitter: every CREATE TABLE survives (incl. the first in
each file, which sits right after the header comment)."""
from __future__ import annotations

import glob
import os
import re

from src.load import migrate


def test_comment_containing_a_semicolon_does_not_split_mid_comment(tmp_path):
    # a ';' inside a -- comment must not cut the file into a bogus statement
    f = tmp_path / "004_x.sql"
    f.write_text("-- captures it; this persists it.\n"
                 "ALTER TABLE t ADD COLUMN IF NOT EXISTS tag String;\n")
    stmts = migrate.statements(str(f))
    assert stmts == ["ALTER TABLE t ADD COLUMN IF NOT EXISTS tag String"]


def test_statements_keeps_comment_prefixed_statements(tmp_path):
    f = tmp_path / "001_x.sql"
    f.write_text(
        "-- header comment\n-- second line\n"
        "CREATE TABLE a (x Int64) ENGINE=Memory;\n\n"
        "-- another comment\nCREATE TABLE b (y Int64) ENGINE=Memory;\n")
    stmts = migrate.statements(str(f))
    assert len(stmts) == 2
    assert stmts[0].startswith("CREATE TABLE a") and stmts[1].startswith("CREATE TABLE b")


def test_every_real_ddl_table_is_emitted():
    ddl_dir = os.path.join(os.path.dirname(migrate.__file__), "..", "db", "clickhouse", "ddl")
    declared, emitted = set(), set()
    for path in glob.glob(os.path.join(ddl_dir, "*.sql")):
        # Strip comments before scanning: a DDL comment that quotes the phrase
        # ("CREATE TABLE IF NOT EXISTS cannot widen an existing table") would
        # otherwise register as a table named "cannot".
        declared |= set(re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)",
                                   migrate.strip_comments(open(path).read())))
        for stmt in migrate.statements(path):
            emitted |= set(re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", stmt))
    # the tables that were silently dropped by the old splitter
    assert {"financials_std", "metric_values", "eod_bars",
            "institutional_holdings"} <= emitted
    assert declared == emitted

def test_a_trailing_comment_cannot_split_a_statement(tmp_path):
    """`col Type, -- note; more` used to split there, delivering a CREATE TABLE
    with unmatched parentheses."""
    from src.load.migrate import statements

    f = tmp_path / "001_x.sql"
    f.write_text(
        "CREATE TABLE t (\n"
        "    a String,   -- resolved from CUSIP; \"\" when unmapped\n"
        "    b Float64\n"
        ") ENGINE = MergeTree ORDER BY a;\n"
    )
    stmts = statements(str(f))
    assert len(stmts) == 1
    assert stmts[0].count("(") == stmts[0].count(")")
    assert "resolved from CUSIP" not in stmts[0]


def test_a_semicolon_inside_a_string_literal_is_not_a_comment(tmp_path):
    from src.load.migrate import strip_comments

    kept = strip_comments("SELECT 'a--b' AS x, 1 -- trailing\n")
    assert "'a--b'" in kept
    assert "trailing" not in kept


def test_the_snapshot_refreshes_are_spread_off_the_scheduler_minutes():
    """Five refreshable views firing together at :00/:15/:30/:45 would land on
    load:all (07:00) and compute:metrics (07:30), which already runs near the
    server's memory ceiling. Each view refreshes at its own offset, jittered,
    and no window reaches a quarter-hour mark."""
    ddl_dir = os.path.join(os.path.dirname(migrate.__file__), "..", "db", "clickhouse", "ddl")
    windows = {}
    for path in glob.glob(os.path.join(ddl_dir, "*.sql")):
        for stmt in migrate.statements(path):
            m = re.search(r"MATERIALIZED VIEW IF NOT EXISTS (\w+)\s+REFRESH EVERY 15 MINUTE"
                          r"\s+OFFSET (\d+) MINUTE\s+RANDOMIZE FOR (\d+) MINUTE", stmt)
            if "REFRESH" in stmt:
                assert m, stmt[:120]
                off, jitter = int(m.group(2)), int(m.group(3))
                windows[m.group(1)] = (off - jitter / 2, off + jitter / 2)
    assert len(windows) == 5
    assert all(0 < lo and hi < 15 for lo, hi in windows.values()), windows
    assert len({lo for lo, _ in windows.values()}) == 5, "each view at its own minute"
