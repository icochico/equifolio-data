"""API-key auth, migration discovery, and parameterized query builders."""
from __future__ import annotations

from src.api import auth, queries
from src.load import migrate


def test_mint_verify_roundtrip() -> None:
    key, h = auth.mint_key()
    assert key.startswith("ak_")
    assert auth.verify(key, h)
    assert not auth.verify(key + "x", h)
    assert auth.hash_key(key) == h  # deterministic


def test_plan_defaults_to_free() -> None:
    assert auth.plan_for("pro").daily_requests == 10_000
    assert auth.plan_for("nope").name == "free"
    assert auth.plan_for("pro").history_years is None


def test_migrations_discovered_in_order() -> None:
    got = migrate.discover()
    nums = [n for n, _ in got]
    assert nums == sorted(nums)
    assert 1 in nums and 2 in nums and 3 in nums  # core + gold + ownership DDL
    assert migrate.statements(got[0][1])  # at least one statement parsed


def test_queries_are_parameterized_and_uppercase_symbol() -> None:
    sql, params = queries.metric_series("aapl", "roic")
    assert "{symbol:String}" in sql and "{metric:String}" in sql
    assert params == {"symbol": "AAPL", "metric": "roic"}

    sql, params = queries.holders("msft", 10)
    assert "{lim:UInt32}" in sql and params["symbol"] == "MSFT" and params["lim"] == 10

    sql, params = queries.eod("nvda", "2024-01-01", "2024-12-31")
    assert "{frm:Date}" in sql and "{to:Date}" in sql
