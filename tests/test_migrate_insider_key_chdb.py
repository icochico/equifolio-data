"""The insider_transactions key swap and the table it produces, on a real engine (chdb)."""
from __future__ import annotations

import importlib.util
import types
from datetime import date
from pathlib import Path

import pytest

chdb = pytest.importorskip("chdb")

ROOT = Path(__file__).parent.parent
spec = importlib.util.spec_from_file_location("migrate_ik", ROOT / "scripts/migrate_insider_key.py")
mig = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mig)

from src.load import migrate  # noqa: E402

OLD_DDL = """CREATE TABLE insider_transactions (
    symbol LowCardinality(String), insider_name String,
    insider_role LowCardinality(String), txn_date Date, code LowCardinality(String),
    shares Float64, price Float64, value Float64, filed Date,
    ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, txn_date, insider_name, code, price, shares)"""


class Client:
    """clickhouse-connect-shaped client over a chdb session."""

    def __init__(self, sess):
        self.sess = sess

    def command(self, sql):
        self.sess.query(sql)

    def query(self, sql):
        out = str(self.sess.query(sql, "TabSeparated")).strip()
        if sql.startswith("SHOW CREATE"):
            return types.SimpleNamespace(result_rows=[(out.replace("\\n", "\n"),)])
        rows = [tuple(line.split("\t")) for line in out.splitlines()] if out else []
        return types.SimpleNamespace(result_rows=rows)


def _session(name):
    from chdb import session
    s = session.Session()
    s.query(f"DROP DATABASE IF EXISTS {name}")
    s.query(f"CREATE DATABASE {name} ENGINE = Atomic")
    s.query(f"USE {name}")
    return s


def _new_table_ddl(name="insider_transactions"):
    sql = migrate.statements(str(ROOT / "src/db/clickhouse/ddl/057_insider_transactions_v2.sql"))[0]
    return sql.replace("IF NOT EXISTS ", "").replace("insider_transactions_v2", name)


ROWS = ("('ANT','Liddell Christopher','Director','2026-11-20','P',18072,83,1499976,'2026-11-23')")


def test_a_direct_and_an_indirect_purchase_of_one_size_stay_two_rows():
    s = _session("ik_new")
    s.query(_new_table_ddl())
    acc = "0001221820-26-000005"
    base = "'ANT','Liddell Christopher','Director','2026-11-20','P'"
    s.query("INSERT INTO insider_transactions (symbol, insider_name, insider_role, txn_date, "
            "code, shares, price, value, filed, ownership, accession) VALUES "
            f"({base},18072,83,1499976,'2026-11-23','D','{acc}'),"
            f"({base},18072,83,1499976,'2026-11-23','I','{acc}'),"
            f"({base},24096,83,1999968,'2026-11-23','I','{acc}')")
    n = int(str(s.query("SELECT count() FROM insider_transactions FINAL", "TabSeparated")).strip())
    assert n == 3
    bought = str(s.query("SELECT sum(shares) FROM insider_transactions FINAL WHERE code = 'P'",
                         "TabSeparated")).strip()
    assert float(bought) == 18072 * 2 + 24096


def test_the_old_key_merged_them():
    """What the table did before: the reason for the change."""
    s = _session("ik_old")
    s.query(OLD_DDL)
    s.query("INSERT INTO insider_transactions (symbol, insider_name, insider_role, txn_date, "
            "code, shares, price, value, filed) VALUES " + ",".join([ROWS, ROWS]))
    n = str(s.query("SELECT count() FROM insider_transactions FINAL", "TabSeparated")).strip()
    assert int(n) == 1


def test_the_swap_copies_checks_and_keeps_the_old_table():
    s = _session("ik_swap")
    s.query(OLD_DDL)
    s.query("INSERT INTO insider_transactions (symbol, insider_name, insider_role, txn_date, code, "
            "shares, price, value, filed) VALUES " + ROWS +
            ",('ANT','Other','CFO','2026-11-21','S',100,90,9000,'2026-11-23')")
    s.query(_new_table_ddl("insider_transactions_v2"))
    ch, lines = Client(s), []
    assert mig.migrate(ch, dry_run=True, out=lines.append) == "dry-run"
    assert ch.query("SELECT count() FROM insider_transactions_v2").result_rows[0][0] == "0"
    assert mig.migrate(ch, today=date(2026, 12, 4), out=lines.append) == "swapped"

    def one(sql):
        return ch.query(sql).result_rows[0][0]

    assert one("SELECT count() FROM insider_transactions FINAL") == "2"
    assert one("SELECT count() FROM insider_transactions__old_20261204") == "2"
    assert mig.NEW_KEY in one("SHOW CREATE TABLE insider_transactions")
    # Rerun: nothing to do.
    assert mig.migrate(ch, out=lines.append) == "already"


def test_a_swap_without_the_staging_table_is_refused():
    s = _session("ik_nostage")
    s.query(OLD_DDL)
    with pytest.raises(Exception):  # noqa: B017 - the engine says the table is unknown
        mig.migrate(Client(s), out=lambda *_: None)


def test_the_ddl_file_is_only_a_create_if_not_exists():
    """The migrate service applies this on every start; nothing destructive may be in it."""
    stmts = migrate.statements(str(ROOT / "src/db/clickhouse/ddl/057_insider_transactions_v2.sql"))
    assert len(stmts) == 1
    assert stmts[0].startswith("CREATE TABLE IF NOT EXISTS insider_transactions_v2")
    assert "DROP" not in stmts[0].upper() and "RENAME" not in stmts[0].upper()
