"""Statement queries serve statements, not stray facts."""
from __future__ import annotations

from src.api import queries


def test_a_statement_serves_only_periods_carrying_its_own_lines():
    """Realty Income's January-only buyback total was served as a quarter."""
    sql, params = queries.statements("O", "cashflow", "quarterly")
    assert "field IN {anchors:Array(String)}" in sql
    assert "operating_cash_flow" in params["anchors"]
