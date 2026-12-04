"""insider_transactions' key (ddl/003, 059) and the standing supersede, on chdb."""
from __future__ import annotations

import types
from pathlib import Path

import pytest

chdb = pytest.importorskip("chdb")
pl = pytest.importorskip("polars")

from src.load import clickhouse, migrate  # noqa: E402

DDL = Path(__file__).parent.parent / "src/db/clickhouse/ddl"
OLD_SHAPE = """CREATE TABLE insider_transactions (
    symbol LowCardinality(String), insider_name String,
    insider_role LowCardinality(String), txn_date Date, code LowCardinality(String),
    shares Float64, price Float64, value Float64, filed Date,
    ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, txn_date, insider_name, code, price, shares)"""
KEY = "ORDER BY (symbol, txn_date, insider_name, code, price, shares, ownership)"
ACC = "0001221820-26-000005"
BASE = "'ANT','Liddell Christopher','Director','2026-11-20','P'"
COLS = ("(symbol, insider_name, insider_role, txn_date, code, shares, price, value, filed, "
        "ownership, accession)")


class Client:
    """clickhouse-connect-shaped client over a chdb session."""

    def __init__(self, sess):
        self.sess = sess

    def command(self, sql, parameters=None):
        self.sess.query(sql)

    def query(self, sql):
        out = str(self.sess.query(sql, "TabSeparated")).rstrip("\n")
        if sql.startswith("SHOW CREATE"):
            return types.SimpleNamespace(result_rows=[(out.replace("\\n", "\n"),)])
        rows = [tuple(line.split("\t")) for line in out.splitlines()] if out else []
        return types.SimpleNamespace(result_rows=rows)

    def insert(self, table, data, column_names, settings=None):
        def fmt(v):
            if v is None:
                return "NULL"
            if isinstance(v, (int, float)):
                return repr(v)
            return "'" + str(v).replace("'", "''") + "'"
        vals = ", ".join("(" + ", ".join(fmt(v) for v in row) + ")" for row in data)
        self.sess.query(f"INSERT INTO {table} ({', '.join(column_names)}) VALUES {vals}")


def _session(name):
    from chdb import session
    s = session.Session()
    s.query(f"DROP DATABASE IF EXISTS {name}")
    s.query(f"CREATE DATABASE {name} ENGINE = Atomic")
    s.query(f"USE {name}")
    return Client(s)


def _stmts(name):
    return migrate.statements(str(DDL / name))


def _table_003(ch):
    ch.command([s for s in _stmts("003_ownership.sql")
                if s.startswith("CREATE TABLE IF NOT EXISTS insider_transactions")][0])


def _alter(ch):
    for s in _stmts("059_insider_ownership_key.sql"):
        ch.command(s)


def _n(ch, where="1"):
    return int(ch.query(f"SELECT count() FROM insider_transactions FINAL WHERE {where}")
               .result_rows[0][0])


def _put(ch, shares, ownership, accession, *, symbol="ANT"):
    ch.command(f"INSERT INTO insider_transactions {COLS} VALUES "
               f"({BASE.replace('ANT', symbol)},{shares},83,{shares * 83},'2026-11-23',"
               f"'{ownership}','{accession}')")


def test_the_ddl_is_one_alter_with_no_default_and_nothing_destructive():
    stmts = _stmts("059_insider_ownership_key.sql")
    assert len(stmts) == 1 and stmts[0].startswith("ALTER TABLE insider_transactions")
    assert "DEFAULT" not in stmts[0].upper()
    assert "DROP" not in stmts[0].upper().replace("MODIFY", "")


def test_the_alter_migrates_an_old_shape_table_and_rerunning_changes_nothing():
    ch = _session("ik_old")
    ch.command(OLD_SHAPE)
    ch.command("INSERT INTO insider_transactions (symbol, insider_name, insider_role, txn_date, "
               "code, shares, price, value, filed) VALUES "
               f"({BASE},18072,83,1499976,'2026-11-23')")
    _alter(ch)
    create = ch.query("SHOW CREATE TABLE insider_transactions").result_rows[0][0]
    assert KEY in create
    rows = ch.query("SELECT ownership, accession FROM insider_transactions").result_rows
    assert rows == [("", "")]
    _alter(ch)
    _alter(ch)
    assert ch.query("SHOW CREATE TABLE insider_transactions").result_rows[0][0] == create


def test_the_alter_is_a_no_op_on_a_table_created_by_003():
    ch = _session("ik_new")
    _table_003(ch)
    before = ch.query("SHOW CREATE TABLE insider_transactions").result_rows[0][0]
    assert KEY in before
    _alter(ch)
    assert ch.query("SHOW CREATE TABLE insider_transactions").result_rows[0][0] == before


def test_003_and_the_migration_give_the_same_key():
    a, b = _session("ik_a"), _session("ik_b")
    _table_003(a)
    b.command(OLD_SHAPE)
    _alter(b)
    def key(ch):
        create = ch.query("SHOW CREATE TABLE insider_transactions").result_rows[0][0]
        return [ln for ln in create.splitlines() if ln.startswith("ORDER BY")]

    assert key(a) == key(b)


def test_a_direct_and_an_indirect_purchase_of_one_size_stay_two_rows():
    """Liddell: 18,072 D, 18,072 I and 24,096 I, all P at $83 on 2026-11-20."""
    ch = _session("ik_liddell")
    ch.command(OLD_SHAPE)
    _alter(ch)
    _put(ch, 18072, "D", ACC)
    _put(ch, 18072, "I", ACC)
    _put(ch, 24096, "I", ACC)
    assert _n(ch) == 3
    assert float(ch.query("SELECT sum(shares) FROM insider_transactions FINAL")
                 .result_rows[0][0]) == 18072 * 2 + 24096


def test_an_amendment_merges_with_the_form_4_it_restates():
    """The accession is not in the key: a 4/A restates the same trades."""
    ch = _session("ik_amend")
    _table_003(ch)
    _put(ch, 18072, "D", ACC)
    _put(ch, 18072, "D", "0001221820-26-000009")
    assert _n(ch) == 1


def test_the_old_key_merged_them():
    ch = _session("ik_was")
    ch.command(OLD_SHAPE)
    row = f"({BASE},18072,83,1499976,'2026-11-23')"
    ch.command("INSERT INTO insider_transactions (symbol, insider_name, insider_role, txn_date, "
               f"code, shares, price, value, filed) VALUES {row},{row}")
    assert _n(ch) == 1


# --- the standing supersede -------------------------------------------------

def test_supersede_deletes_only_legacy_rows_that_have_an_ownership_twin():
    ch = _session("ik_sup")
    _table_003(ch)
    _put(ch, 18072, "", "")                  # legacy, twinned: goes
    _put(ch, 18072, "D", ACC)
    _put(ch, 18072, "I", ACC)
    _put(ch, 500, "", "")                    # legacy, no twin (no bronze): stays
    _put(ch, 700, "", "0001-26-000001")      # new code, filing named no ownership: stays
    _put(ch, 700, "D", "0001-26-000002")     # its amendment, with an ownership
    clickhouse.supersede_insider(ch)
    left = ch.query("SELECT ownership, accession, shares FROM insider_transactions FINAL "
                    "ORDER BY shares, ownership").result_rows
    assert left == [("", "", "500"), ("", "0001-26-000001", "700"), ("D", "0001-26-000002", "700"),
                    ("D", ACC, "18072"), ("I", ACC, "18072")]


def test_supersede_can_be_limited_to_symbols():
    ch = _session("ik_sym")
    _table_003(ch)
    for sym in ("ANT", "NVDA"):
        _put(ch, 100, "", "", symbol=sym)
        _put(ch, 100, "D", ACC, symbol=sym)
    clickhouse.supersede_insider(ch, symbols=["ANT"])
    assert _n(ch, "symbol = 'ANT'") == 1
    assert _n(ch, "symbol = 'NVDA'") == 2
    assert clickhouse.legacy_twins(ch) == 1


def test_supersede_is_a_no_op_before_the_columns_exist():
    ch = _session("ik_pre")
    ch.command(OLD_SHAPE)
    clickhouse.supersede_insider(ch)  # must not raise


def test_every_load_into_the_table_supersedes_its_twins(tmp_path):
    """A bulk reload after the deploy brings D/I rows for trades stored as
    legacy; the load removes the legacy rows itself."""
    ch = _session("ik_load")
    _table_003(ch)
    _put(ch, 18072, "", "")
    part = tmp_path / "silver/insider_transactions/dt=2026-12-06"
    part.mkdir(parents=True)
    pl.DataFrame([{
        "symbol": "ANT", "insider_name": "Liddell Christopher", "insider_role": "Director",
        "txn_date": "2026-11-20", "code": "P", "shares": 18072.0, "price": 83.0,
        "value": 1499976.0, "filed": "2026-11-23", "ownership": "D", "accession": ACC,
    }]).write_parquet(part / "data.parquet")
    assert clickhouse.load(ch, "insider_transactions", "2026-12-06", str(tmp_path)) == 1
    assert ch.query("SELECT ownership FROM insider_transactions FINAL").result_rows == [("D",)]


def test_a_failed_supersede_does_not_fail_the_load(tmp_path, monkeypatch, capsys):
    """The rows are in and marked loaded before the supersede runs; a mutation
    that fails (a busy server, a timeout) must not fail the poller's load and
    have it retried. The next load into the table supersedes again."""
    ch = _session("ik_fail")
    _table_003(ch)
    part = tmp_path / "silver/insider_transactions/dt=2026-12-06"
    part.mkdir(parents=True)
    pl.DataFrame([{
        "symbol": "ANT", "insider_name": "Liddell Christopher", "insider_role": "Director",
        "txn_date": "2026-11-20", "code": "P", "shares": 18072.0, "price": 83.0,
        "value": 1499976.0, "filed": "2026-11-23", "ownership": "D", "accession": ACC,
    }]).write_parquet(part / "data.parquet")

    def boom(*a, **k):
        raise RuntimeError("mutation timed out")

    monkeypatch.setattr(clickhouse, "supersede_insider", boom)
    assert clickhouse.load(ch, "insider_transactions", "2026-12-06", str(tmp_path)) == 1
    assert "supersede" in capsys.readouterr().out
