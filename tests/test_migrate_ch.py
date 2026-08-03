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
        declared |= set(re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", open(path).read()))
        for stmt in migrate.statements(path):
            emitted |= set(re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", stmt))
    # the tables that were silently dropped by the old splitter
    assert {"financials_std", "metric_values", "eod_bars",
            "institutional_holdings"} <= emitted
    assert declared == emitted