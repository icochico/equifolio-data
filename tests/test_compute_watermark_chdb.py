"""The nightly metrics run recomputes what changed since its last success,
not merely in the last 25 hours."""
from __future__ import annotations

import types
from datetime import UTC, datetime, timedelta

import pytest

chdb = pytest.importorskip("chdb")

from src import runtime  # noqa: E402


class _Client:
    def __init__(self, sess):
        self.sess = sess

    def query(self, sql, parameters=None):
        out = str(self.sess.query(sql, "TabSeparated")).strip()
        return types.SimpleNamespace(result_rows=[tuple(x.split("\t")) for x in out.splitlines()]
                                     if out else [])

    def command(self, sql):
        self.sess.query(sql)


@pytest.fixture
def ch():
    from chdb import session

    s = session.Session()
    s.query("DROP DATABASE IF EXISTS watermark")
    s.query("CREATE DATABASE watermark ENGINE = Atomic")
    s.query("USE watermark")
    s.query("CREATE TABLE financials_std (symbol String, ingested_at DateTime) "
            "ENGINE = ReplacingMergeTree(ingested_at) ORDER BY symbol")
    s.query("CREATE TABLE corporate_actions (symbol String, dt Date, kind String, "
            "amount Float64, ingested_at DateTime) ENGINE = ReplacingMergeTree(ingested_at) "
            "ORDER BY (symbol, dt, kind)")
    s.query("CREATE TABLE metric_values (symbol String) ENGINE = MergeTree ORDER BY symbol")
    s.query("INSERT INTO metric_values VALUES ('X')")
    s.query("INSERT INTO financials_std VALUES "
            "('OLD', now() - INTERVAL 10 DAY), ('GAP', now() - INTERVAL 50 HOUR), "
            "('NEW', now() - INTERVAL 1 HOUR)")
    s.query("INSERT INTO corporate_actions VALUES ('SPLIT', '2026-10-01', 'split', 4, "
            "now() - INTERVAL 2 HOUR)")
    yield _Client(s)
    s.query("DROP DATABASE IF EXISTS watermark")


def _dirty(monkeypatch, ch, last_ok):
    seen = {}
    def fake(client, symbols=None, metrics=None, produced=None, **kw):
        if metrics is None:
            seen.setdefault("s", symbols)
        elif produced is not None:
            produced.update(metrics)  # the nightly valuation pass
        return 1

    monkeypatch.setattr("src.load.compute.materialize", fake)
    monkeypatch.setattr("src.ingest.flash_results.release_fourth_quarters", lambda ch: 0)
    monkeypatch.setattr("src.db.pg.last_success_map", lambda conn: last_ok)
    runtime._compute_metrics(ch, pg_conn=object())
    return sorted(seen.get("s") or [])


def test_a_missed_night_is_recomputed_from_the_last_success(monkeypatch, ch):
    """A failed or skipped run left 25 hours of a 49-hour gap unrecomputed."""
    three_days = datetime.now(UTC) - timedelta(days=3)
    assert _dirty(monkeypatch, ch, {"compute:metrics": three_days}) == ["GAP", "NEW", "SPLIT"]


def test_without_a_success_on_record_the_window_is_25_hours(monkeypatch, ch):
    assert _dirty(monkeypatch, ch, {}) == ["NEW", "SPLIT"]


def test_a_split_loaded_since_makes_its_symbol_dirty(monkeypatch, ch):
    """Per-share history moves with a split; the fundamentals did not."""
    assert "SPLIT" in _dirty(monkeypatch, ch, {"compute:metrics": datetime.now(UTC)})
