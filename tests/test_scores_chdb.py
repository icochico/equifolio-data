"""The composite scores' SQL, run."""
from __future__ import annotations

import pytest

chdb = pytest.importorskip("chdb")

import scores as S  # noqa: E402


def _scores(rows: list[tuple]) -> dict:
    from chdb import session

    s = session.Session()
    s.query("CREATE DATABASE IF NOT EXISTS t ENGINE = Atomic")
    s.query("USE t")
    s.query("CREATE TABLE metric_values (symbol String, metric String, dt Date, period_type String, value Float64) "
            "ENGINE = MergeTree ORDER BY symbol")
    s.query("INSERT INTO metric_values VALUES " + ", ".join(
        f"('{a}', '{m}', '{d}', '{p}', {v})" for a, m, d, p, v in rows))
    out = s.query(f"SELECT symbol, toString(dt), moat_score FROM ({S.render_score('moat_score')})", "CSV").data()
    s.close()
    return {tuple(x.strip('"') for x in line.split(",")[:2]): float(line.split(",")[2]) for line in out.splitlines()}


def test_grids_count_once_and_a_release_keeps_the_last_return_on_capital():
    rows = []
    for sym, roic, margin in (("A", 90, 10), ("B", 10, 90)):
        rows += [(sym, "roic", "2026-06-30", "quarterly", roic)]
        for dt in ("2026-06-30", "2026-09-30"):
            rows += [(sym, "gross_margin", dt, p, margin) for p in ("quarterly", "ttm", "annual")]
    got = _scores(rows)
    # Return on capital weighs 0.30 and gross margin 0.20, however many grids it is kept on.
    assert got[("A", "2026-06-30")] == 60.0 and got[("B", "2026-06-30")] == 40.0
    # September has an earnings release alone: no return on capital yet, so June's stands in.
    assert got[("A", "2026-09-30")] == 60.0


def test_nothing_stands_in_for_a_figure_known_to_mean_nothing():
    rows = [(s, "roic", "2026-06-30", "quarterly", v) for s, v in (("A", 90), ("B", 10))]
    rows += [(s, "roic", "2026-09-30", "quarterly", "nan") for s in "AB"]
    rows += [(s, "gross_margin", d, "ttm", v) for s, v in (("A", 10), ("B", 90)) for d in ("2026-06-30", "2026-09-30")]
    assert _scores(rows)[("A", "2026-09-30")] == 0.0
