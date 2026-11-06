"""The evening earnings refresh asks only about filers still due."""
from __future__ import annotations

from datetime import date

import pytest

chdb = pytest.importorskip("chdb")

from src.ingest import earnings_dates as ed  # noqa: E402

_DDL = "\n".join(line.split("--")[0] for line in
                 open("src/db/clickhouse/ddl/021_earnings_dates.sql").read().splitlines())


def test_a_period_already_reported_or_reprojected_is_not_due():
    from chdb import session

    s = session.Session()
    s.query("DROP DATABASE IF EXISTS due")
    s.query("CREATE DATABASE due ENGINE = Atomic")
    s.query("USE due")
    for stmt in (x for x in _DDL.split(";") if "CREATE TABLE" in x):
        s.query(stmt)
    proj = ("INSERT INTO earnings_projections (symbol, cik, period_end, fiscal_period, "
            "expected_date, session, method, basis_period_end, basis_released, computed_at) VALUES ")
    s.query(proj + ", ".join([
        # Due, nothing released for it yet.
        "('DUE', 1, '2026-09-30', 'Q', '2026-11-04', 'amc', 'same_quarter', '2025-09-30', '2025-11-04', '2026-11-01 00:00:00')",
        # Projected, then reported: the stale projection stays on file.
        "('DONE', 2, '2026-09-30', 'Q', '2026-11-03', 'amc', 'same_quarter', '2025-09-30', '2025-11-03', '2026-10-20 00:00:00')",
        # An older run projected a date in the window; the newest run moved it out.
        "('MOVED', 3, '2026-09-30', 'Q', '2026-11-02', 'amc', 'same_quarter', '2025-09-30', '2025-11-02', '2026-10-01 00:00:00')",
        "('MOVED', 3, '2026-12-31', 'Q', '2027-02-10', 'amc', 'same_quarter', '2025-12-31', '2026-02-10', '2026-11-01 00:00:00')",
    ]))
    s.query("INSERT INTO earnings_releases (symbol, cik, period_end, fiscal_period, released_at, "
            "release_date, session, form, accession, inferred_period, computed_at) VALUES "
            "('DONE', 2, '2026-09-30', 'Q', '2026-11-03 16:05:00', '2026-11-03', 'amc', '8-K', "
            "'a', 0, '2026-11-04 00:00:00'),"
            "('MOVED', 3, '2026-09-30', 'Q', '2026-11-02 16:05:00', '2026-11-02', 'amc', '8-K', "
            "'b', 0, '2026-11-04 00:00:00')")

    class Ch:
        def query(self, sql, parameters=None):
            for k, v in (parameters or {}).items():
                sql = sql.replace(f"{{{k}:Date}}", f"toDate('{v}')")
            out = str(s.query(sql, "TabSeparated")).strip()
            return type("R", (), {"result_rows": [tuple(x.split("\t")) for x in out.splitlines()]})()

    try:
        assert ed.due_ciks(Ch(), date(2026, 11, 6)) == [1]
    finally:
        s.query("DROP DATABASE IF EXISTS due")
