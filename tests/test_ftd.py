"""SEC fails-to-deliver files as the CUSIP↔ticker map."""
from __future__ import annotations

import datetime

from src.ingest.ftd import cusip_symbol_map, file_names, map_rows, parse_pipe_file, recent_months
from src.ingest.thirteenf import consolidate_positions

_FILE = """SETTLEMENT DATE|CUSIP|SYMBOL|QUANTITY (FAILS)|DESCRIPTION|PRICE
20260803|037833100|AAPL|8960|APPLE INC|210.42
20260803|464287200|IVV|1200|ISHARES CORE S&P 500 ETF|612.10
20260804|464287655|IWM|55|ISHARES RUSSELL 2000 ETF|.
"""


def test_pipe_records_become_canonical_rows():
    rows = parse_pipe_file(_FILE)
    assert len(rows) == 3
    assert rows[0] == {"settlement_date": "2026-08-03", "cusip": "037833100",
                       "symbol": "AAPL", "quantity": 8960,
                       "description": "APPLE INC", "price": 210.42}


def test_an_unavailable_price_is_absent_not_zero():
    """The files write '.' for no price; 0.00 would be a claim about the market."""
    assert parse_pipe_file(_FILE)[2]["price"] is None


def test_the_header_and_malformed_lines_are_skipped():
    """An operational file's ragged tail must not cost the good rows above it."""
    rows = parse_pipe_file(_FILE + "garbage\n|||\n20260805|SHORT|X|1|Y|1.0\n")
    assert len(rows) == 3, "only well-formed 9-char-CUSIP records survive"


def test_the_map_resolves_the_cases_name_matching_got_wrong():
    """464287200 is IVV. Name-matching called it Suncor, because iShares files
    339 distinct products under one issuer name."""
    m = cusip_symbol_map(parse_pipe_file(_FILE))
    assert m == {"037833100": "AAPL", "464287200": "IVV", "464287655": "IWM"}


def test_a_reticker_resolves_to_the_most_recent_symbol():
    """Tickers get reassigned; a holding should display what it trades as now."""
    rows = parse_pipe_file(
        "20240101|111111111|OLD|1|CO|1.0\n20260803|111111111|NEW|1|CO|1.0\n")
    assert cusip_symbol_map(rows) == {"111111111": "NEW"}

    # order of arrival must not decide it
    rows.reverse()
    assert cusip_symbol_map(rows) == {"111111111": "NEW"}


def test_map_rows_are_shaped_for_the_cusip_map_table():
    row = next(r for r in map_rows(parse_pipe_file(_FILE)) if r["cusip"] == "037833100")
    assert row["ticker"] == "AAPL"
    assert row["source"] == "sec_ftd"
    assert row["confidence"] > 0.9, "an SEC pairing is not a name guess"


def test_both_half_month_files_are_requested():
    assert file_names("2026-08") == ["cnsfails202608a", "cnsfails202608b"]


def test_recent_months_walks_back_across_a_year_boundary():
    assert recent_months(3, datetime.date(2026, 1, 15)) == ["2026-01", "2025-12", "2025-11"]


# --- 13F line consolidation ------------------------------------------------

def test_repeated_lines_for_one_security_are_summed():
    """A filer splits one position across lines by investment discretion; the
    position is their sum, and the serving table would keep only one of them."""
    entries = [
        {"cusip": "882508104", "issuer": "TEXAS INSTRUMENTS", "shares": 100.0, "value": 1000.0},
        {"cusip": "882508104", "issuer": "TEXAS INSTRUMENTS", "shares": 250.0, "value": 2500.0},
        {"cusip": "037833100", "issuer": "APPLE INC", "shares": 10.0, "value": 100.0},
    ]
    out = consolidate_positions(entries)
    assert len(out) == 2
    txn = next(r for r in out if r["cusip"] == "882508104")
    assert txn["shares"] == 350.0 and txn["value"] == 3500.0


def test_an_absent_value_stays_absent_through_consolidation():
    entries = [{"cusip": "X", "issuer": "A", "shares": 1.0, "value": None},
               {"cusip": "X", "issuer": "A", "shares": 2.0, "value": None}]
    out = consolidate_positions(entries)
    assert out[0]["shares"] == 3.0 and out[0]["value"] is None


def test_a_single_line_position_is_unchanged():
    entries = [{"cusip": "X", "issuer": "A", "shares": 5.0, "value": 50.0}]
    assert consolidate_positions(entries) == entries


# --- holders query ---------------------------------------------------------

def test_holders_are_aggregated_per_filer_not_selected_raw():
    """Raw rows expose two wrong answers: unmerged ReplacingMergeTree duplicates,
    and a 13F/A sitting next to the filing it amends."""
    from src.api import queries

    sql, params = queries.holders("aapl", limit=5)
    assert "GROUP BY holder_cik" in sql
    assert "argMax(shares, (filed, ingested_at))" in sql, "the newest filing must win"
    assert "argMax(holder_name, (filed, ingested_at))" in sql, "one filer, however it spells itself"
    assert params == {"symbol": "AAPL", "lim": 5}


def test_holders_ignores_a_quarter_that_is_still_filling_up():
    """13F filings arrive over 45+ days, so the newest quarter present is a thin
    slice of early filers — 244 against the previous quarter's 6,013 for Apple.
    Serving it would present small managers as the largest holders."""
    from src.api import queries

    sql, _ = queries.holders("AAPL")
    assert "count(DISTINCT holder_cik) AS filers" in sql
    assert "filers >= (SELECT max(filers) FROM q) / 2" in sql
    assert "period_end = (SELECT * FROM reported)" in sql
    assert "period_end = (SELECT max(period_end)" not in sql


# --- holder changes ---------------------------------------------------------

def test_holder_changes_use_the_holders_quarter_and_the_newest_filing():
    from src.api import queries

    sql, params = queries.holder_changes("flnc", "up", 3)
    assert params == {"symbol": "FLNC", "lim": 3}
    assert "filers >= (SELECT max(filers) FROM q) / 2" in sql, "the same settled quarter as holders"
    assert "argMax(shares, (filed, ingested_at))" in sql, "a 13F/A replaces what it amends"
    assert "ORDER BY shares_now - shares_prior DESC" in sql
    assert "ORDER BY shares_now - shares_prior ASC" in queries.holder_changes("FLNC", "down")[0]


def test_holder_changes_compare_only_filers_that_reported_both_quarters():
    """Norges Bank files for June and December only: against March its 190M
    Apple shares read as a new position, and in March they would read as a
    sale. A filer whose newest report has not arrived would read as an exit."""
    from src.api import queries

    sql, _ = queries.holder_changes("AAPL")
    assert "HAVING uniqExact(period_end) = 2" in sql
    assert "holder_cik IN (SELECT holder_cik FROM filed_both)" in sql
