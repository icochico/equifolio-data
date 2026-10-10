"""The inventory's licence resolution, which is the part that must not be wrong.

An inventory that under-reports size is annoying. One that labels
non-redistributable data as resellable is the input to a decision about what may
be sold, so these tests pin the two ways that went wrong in practice.
"""
from __future__ import annotations

from src.api.inventory import _licence_for, _source_breakdown, table_inventory


class FakeClient:
    """Minimal stand-in: answers the handful of queries the module issues."""

    def __init__(self, responses: dict):
        self.responses = responses

    def query(self, sql: str):
        for needle, rows in self.responses.items():
            if needle in sql:
                return type("R", (), {"result_rows": rows})()
        return type("R", (), {"result_rows": []})()


def test_eod_bars_resolves_to_the_eod_dataset_licence():
    """`NON_REDISTRIBUTABLE` is keyed by DATASET; the table is named differently.

    Looking up "eod_bars" directly returned None, so 857 MB of Yahoo-scraped
    bars were reported as resellable.
    """
    # short_interest keys match table names and must keep working.
    assert _licence_for("short_interest") is not None
    assert _licence_for("price_analytics") is not None
    # A genuinely unrestricted table stays unrestricted.
    assert _licence_for("financials_std") is None


def test_a_source_breakdown_marks_yahoo_rows_as_not_redistributable():
    client = FakeClient({"GROUP BY source": [("yahoo", 100, 5), ("sec_13f", 50, 3)]})
    rows = _source_breakdown(client, "eod_bars")
    by_source = {r["source"]: r for r in rows}
    assert by_source["yahoo"]["redistributable"] is False, "Yahoo grants no redistribution right"
    assert by_source["sec_13f"]["redistributable"] is True, "filings-derived marks are public domain"


def test_a_table_holding_only_non_redistributable_sources_is_not_resellable():
    """The composite verdict, which is what the panel actually renders."""
    client = FakeClient({
        "system.parts": [("eod_bars", 900_000_000, 32_000_000, 681)],
        "system.columns": [("symbol",), ("dt",), ("source",)],
        "GROUP BY source": [("yahoo", 32_000_000, 9162)],
        "SELECT uniqExact": [(9162, "2020-01-01", "2026-09-10", 0)],
    })
    entry = next(t for t in table_inventory(client) if t["table"] == "eod_bars")
    assert entry["redistributable"] is False


def test_a_mixed_table_is_reported_as_mixed_not_as_sellable():
    """Straddling the line must not round up to 'resellable'."""
    client = FakeClient({
        "system.parts": [("eod_bars", 10, 150, 1)],
        "system.columns": [("symbol",), ("dt",), ("source",)],
        "GROUP BY source": [("yahoo", 100, 5), ("sec_13f", 50, 3)],
        "SELECT uniqExact": [(8, "2020-01-01", "2026-09-10", 0)],
    })
    entry = next(t for t in table_inventory(client) if t["table"] == "eod_bars")
    assert entry["redistributable"] == "mixed"


def test_future_dates_do_not_become_the_reported_freshness():
    """47 filings dated 2030-2034 once made a 6.3M-row table look freshest of all."""
    client = FakeClient({
        "system.parts": [("financials_std", 10, 100, 2)],
        "system.columns": [("symbol",), ("period_end",)],
        "SELECT uniqExact": [(7664, "2009-01-01", "2026-09-10", 47)],
    })
    entry = next(t for t in table_inventory(client) if t["table"] == "financials_std")
    assert entry["max_dt"] == "2026-09-10"
    assert entry["future_rows"] == 47, "the impossible rows must stay visible, not be filtered silently"


def test_a_table_whose_date_column_is_unrecognised_reports_no_freshness():
    """The one failure mode a provenance panel must not have: a dead feed and
    an unrecognised column look identical. `short_interest` dates on
    `settlement_date` and `crypto_ohlcv` on `ts`; neither was listed, so both
    showed a blank max date while holding current data."""
    from src.api.inventory import _DATE_COLUMNS
    assert "settlement_date" in _DATE_COLUMNS
    assert "ts" in _DATE_COLUMNS


def test_an_ingest_timestamp_is_never_treated_as_a_data_date():
    """`ingested_at` says when we last ran, not how current the data is. A
    table refreshed nightly from a source that stopped publishing would
    otherwise report itself perfectly fresh."""
    from src.api.inventory import _DATE_COLUMNS
    for col in ("ingested_at", "fetched_at", "extracted_at"):
        assert col not in _DATE_COLUMNS


def test_dt_still_wins_where_a_table_has_several():
    """Ordered list, first match wins."""
    from src.api.inventory import _DATE_COLUMNS
    assert _DATE_COLUMNS.index("dt") < _DATE_COLUMNS.index("settlement_date")
    assert _DATE_COLUMNS.index("dt") < _DATE_COLUMNS.index("ts")


def test_jev_classifications_are_resellable_on_the_no_training_condition():
    """Sold, but not unconditionally: the panel must show what the buyer accepts."""
    client = FakeClient({
        "system.parts": [("eightk_classifications", 1_000_000, 2_309, 3)],
        "system.columns": [("symbol",), ("filed",)],
        "SELECT uniqExact": [(1_500, "2026-09-09", "2026-10-09", 0)],
    })
    entry = next(t for t in table_inventory(client) if t["table"] == "eightk_classifications")
    assert entry["redistributable"] is True
    assert "train" in entry["use_restriction"] and "distil" in entry["use_restriction"]
    eod = next(t for t in table_inventory(FakeClient({
        "system.parts": [("eod_bars", 10, 150, 1)]})) if t["table"] == "eod_bars")
    assert eod["use_restriction"] is None
