"""The ownership remap reloads only the rows it filled, so ClickHouse-only
repairs of the rows it did not touch keep winning."""
from __future__ import annotations

import os
import types
from datetime import date, datetime

import pytest

chdb = pytest.importorskip("chdb")
pl = pytest.importorskip("polars")

from src import runtime  # noqa: E402
from src.load import clickhouse  # noqa: E402

_HOLD = ("CREATE TABLE institutional_holdings (holder_cik UInt64, holder_name String, "
         "symbol String, cusip FixedString(9), issuer String, period_end Date, "
         "shares Float64, value Float64, filed Date, ingested_at DateTime DEFAULT now()) "
         "ENGINE = ReplacingMergeTree(ingested_at) ORDER BY (symbol, period_end, holder_cik)")
_ACT = ("CREATE TABLE activist_positions (symbol String, filer_name String, "
        "filing_type String, pct_of_class Float64, shares Float64, event_date Date, "
        "filed Date, ingested_at DateTime DEFAULT now()) "
        "ENGINE = ReplacingMergeTree(ingested_at) ORDER BY (symbol, filed, filer_name)")


class _Client:
    def __init__(self, sess):
        self.sess = sess

    def query(self, sql, parameters=None):
        out = str(self.sess.query(sql, "TabSeparated")).strip()
        rows = [tuple(line.split("\t")) for line in out.splitlines()] if out else []
        return types.SimpleNamespace(result_rows=rows)

    def command(self, sql, parameters=None):
        self.sess.query(sql)

    def insert(self, table, data, column_names, settings=None):
        def fmt(v):
            if v is None:
                return "NULL"
            if isinstance(v, (int, float)):
                return repr(v)
            if isinstance(v, (date, datetime)):
                return f"'{v.isoformat()}'"
            return "'" + str(v).replace("'", "''") + "'"
        vals = ", ".join("(" + ", ".join(fmt(v) for v in row) + ")" for row in data)
        self.sess.query(f"INSERT INTO {table} ({', '.join(column_names)}) VALUES {vals}")


def _hold(sym, cusip, cik, shares, pe="2026-06-30"):
    return {"holder_cik": cik, "holder_name": f"H{cik}", "symbol": sym, "cusip": cusip,
            "issuer": "X", "period_end": pe, "shares": shares, "value": shares * 10,
            "filed": "2026-08-10"}


@pytest.fixture
def lake(tmp_path, monkeypatch):
    from chdb import session

    sess = session.Session()
    sess.query("DROP DATABASE IF EXISTS remapreload")
    sess.query("CREATE DATABASE remapreload ENGINE = Atomic")
    sess.query("USE remapreload")
    sess.query(_HOLD)
    sess.query(_ACT)
    ch = _Client(sess)

    # Silver: one partition with a now-mappable blank row beside an already
    # stamped one, and a partition nothing in this pass changes.
    for dt, rows in {"2026-08-10": [_hold("", "037833100", 1, 100.0),
                                    _hold("MSFT", "594918104", 2, 200.0),
                                    _hold("", "999999999", 3, 300.0)],
                     "2026-08-11": [_hold("NVDA", "67066G104", 4, 400.0)]}.items():
        part = tmp_path / "silver" / "institutional_holdings" / f"dt={dt}" / "part-1.parquet"
        part.parent.mkdir(parents=True)
        pl.DataFrame(rows).write_parquet(part)
        open(clickhouse.loaded_marker(str(part)), "w").close()
        # As loaded weeks ago: inserted with that ingest's time.
        sess.query("INSERT INTO institutional_holdings VALUES " + ", ".join(
            f"({r['holder_cik']},'{r['holder_name']}','{r['symbol']}','{r['cusip']}','X',"
            f"'{r['period_end']}',{r['shares']},{r['value']},'{r['filed']}','2026-01-01 00:00:00')"
            for r in rows))
    # A ClickHouse-only repair of MSFT and NVDA (thirteenf_units.repair).
    sess.query("INSERT INTO institutional_holdings VALUES "
               "(2,'H2','MSFT','594918104','X','2026-06-30',2.0,20.0,'2026-08-10',"
               "'2026-02-01 00:00:00'),"
               "(4,'H4','NVDA','67066G104','X','2026-06-30',4.0,40.0,'2026-08-10',"
               "'2026-02-01 00:00:00')")

    monkeypatch.setattr(runtime, "_bootstrap_cusip", lambda *a, **k: 0)
    from src.db import pg
    monkeypatch.setattr(pg, "cusip_map", lambda conn: {"037833100": "AAPL"})
    yield tmp_path, ch, sess
    sess.query("DROP DATABASE IF EXISTS remapreload")


def _final(sess):
    out = str(sess.query("SELECT symbol, holder_cik, shares FROM institutional_holdings FINAL "
                         "ORDER BY holder_cik", "CSV")).strip().splitlines()
    return [tuple(line.replace('"', "").split(",")) for line in out]


def test_a_repair_of_a_row_the_remap_did_not_fill_keeps_winning(lake):
    tmp_path, ch, sess = lake
    assert runtime._remap_ownership_symbols(None, ch, str(tmp_path)) == 1
    assert _final(sess) == [("AAPL", "1", "100"), ("MSFT", "2", "2"),
                            ("", "3", "300"), ("NVDA", "4", "4")]


def test_the_remap_leaves_the_silver_part_marked_loaded(lake):
    """Its other rows are already in ClickHouse: a later load that skips loaded
    parts must not re-insert them with a fresh ingested_at."""
    tmp_path, ch, sess = lake
    runtime._remap_ownership_symbols(None, ch, str(tmp_path))
    part = tmp_path / "silver" / "institutional_holdings" / "dt=2026-08-10" / "part-1.parquet"
    marker = clickhouse.loaded_marker(str(part))
    assert os.path.exists(marker) and os.path.getmtime(marker) >= os.path.getmtime(part)


class _FailingInsert(_Client):
    """A client whose inserts fail: ClickHouse went away mid-reload."""

    def insert(self, *a, **kw):
        raise OSError("connection reset")


def test_a_reload_that_fails_is_finished_by_the_next_run(lake):
    """The silver was rewritten, so the next run found nothing to fill and the
    corrected rows never reached ClickHouse; the blank row was already gone."""
    tmp_path, ch, sess = lake
    with pytest.raises(OSError):
        runtime._remap_ownership_symbols(None, _FailingInsert(sess), str(tmp_path))
    assert ("", "1", "100") in _final(sess), "the blank row stays until its fix is in"
    runtime._remap_ownership_symbols(None, ch, str(tmp_path))
    assert _final(sess) == [("AAPL", "1", "100"), ("MSFT", "2", "2"),
                            ("", "3", "300"), ("NVDA", "4", "4")]


def test_a_remap_that_fails_partway_is_reloaded_by_the_next_run(lake, monkeypatch):
    """A part rewritten before a later part raised lost its loaded marker and
    its blanks, and no later remap reloaded it."""
    tmp_path, ch, sess = lake
    bad = tmp_path / "silver" / "institutional_holdings" / "dt=2026-08-12" / "part-1.parquet"
    bad.parent.mkdir(parents=True)
    bad.write_text("not parquet")
    with pytest.raises(pl.exceptions.PolarsError):
        runtime._remap_ownership_symbols(None, ch, str(tmp_path))
    bad.unlink()
    runtime._remap_ownership_symbols(None, ch, str(tmp_path))
    assert ("AAPL", "1", "100") in _final(sess)
    assert ("", "1", "100") not in _final(sess)
