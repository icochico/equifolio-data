"""A table that is not built yet reads as empty; any other ClickHouse failure
is an error, not an empty answer. A timeout under load used to come back as
"no segments" or as peers without their business tier, and the caller had no
way to tell that from a company that has none."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from clickhouse_connect.driver.exceptions import DatabaseError

from src.api.routes import data

UNKNOWN_TABLE = DatabaseError(
    "Code: 60. DB::Exception: Unknown table expression identifier 'listings' in scope. (UNKNOWN_TABLE)")
TIMEOUT = DatabaseError("Code: 159. DB::Exception: Timeout exceeded: elapsed 30.1 seconds. (TIMEOUT_EXCEEDED)")


class _Client:
    """Answers every query empty, except those naming `table`, which raise `exc`."""

    def __init__(self, exc, table=""):
        self.exc, self.table = exc, table

    def query(self, sql, parameters=None):
        if self.table in sql:
            raise self.exc
        return SimpleNamespace(result_rows=[])


def test_the_prospectus_fill_is_empty_before_its_tables_exist():
    assert data._prospectus_rows(_Client(UNKNOWN_TABLE), ["NEWCO"]) == ({}, {})


def test_a_failed_prospectus_read_is_not_served_as_no_prospectus():
    with pytest.raises(DatabaseError):
        data._prospectus_rows(_Client(TIMEOUT), ["NEWCO"])


def test_segments_are_empty_before_their_tables_exist():
    assert data.segments(symbols="NEWCO", plan=None, client=_Client(UNKNOWN_TABLE)) == {"items": []}


def test_a_failed_segments_read_is_not_served_as_no_segments():
    with pytest.raises(DatabaseError):
        data.segments(symbols="NEWCO", plan=None, client=_Client(TIMEOUT))


@pytest.fixture
def tier_sql(monkeypatch):
    """Tag each optional peer tier's query, so a client can fail just that one."""
    for tier in ("business_peers", "named_competitors"):
        monkeypatch.setattr(data.queries, tier, lambda sym, own_cap=None, left_out=None, _t=tier: (f"SELECT '{_t} tier'", {}))


@pytest.mark.parametrize("tier", ["business_peers", "named_competitors"])
def test_peers_skip_a_tier_whose_table_is_not_built(tier, tier_sql):
    out = data.peers(symbol="KO", limit=10, plan=None, client=_Client(UNKNOWN_TABLE, f"{tier} tier"))
    assert out["peers"] == []


@pytest.mark.parametrize("tier", ["business_peers", "named_competitors"])
def test_a_failed_peer_tier_read_fails_the_request(tier, tier_sql):
    with pytest.raises(DatabaseError):
        data.peers(symbol="KO", limit=10, plan=None, client=_Client(TIMEOUT, f"{tier} tier"))


def test_a_failed_prospectus_fill_leaves_the_batch_unfilled_not_failed():
    """The fill is an enrichment of up to 60 companies' statements; failing
    the batch for it would lose every company's filed figures."""
    out = data.fundamentals(symbols="NEWCO,KO", plan=None, client=_Client(TIMEOUT, "FROM listings"))
    assert "items" in out


def test_ratios_answer_before_the_cover_table_exists():
    """/ratios read `class_shares` for an Up-C's minority class unguarded, two
    lines above the guarded multi-class read: it failed before the cover
    parser's first run."""
    plan = SimpleNamespace(history_years=None)
    out = data.ratios(symbol="NEWCO", period="quarterly", plan=plan,
                      client=_Client(UNKNOWN_TABLE, "class_shares"))
    assert out["symbol"] == "NEWCO"


def test_a_failed_minority_class_read_fails_the_ratios():
    plan = SimpleNamespace(history_years=None)
    with pytest.raises(DatabaseError):
        data.ratios(symbol="NEWCO", period="quarterly", plan=plan,
                    client=_Client(TIMEOUT, "class_shares"))
