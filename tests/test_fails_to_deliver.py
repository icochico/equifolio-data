"""SEC fails-to-deliver: a public-domain price and a settlement-failure count."""
from __future__ import annotations

from src.api import queries


def test_the_price_is_the_secs_own_and_so_redistributable():
    """Every other price on the platform is vendor-scraped and may be displayed
    but not resold. This one is published by the SEC, which is why the dataset
    is worth serving at all — so it must not land in a non-redistributable
    table by accident."""
    from src.api.licensing import dataset_is_redistributable
    assert dataset_is_redistributable("ftd")
    assert dataset_is_redistributable("fails_to_deliver")


def test_one_row_per_settlement_date():
    """A ticker can carry more than one CUSIP across a history, and a
    re-ingested file repeats rows until the table merges."""
    sql, _ = queries.fails_to_deliver("AAPL")
    assert "GROUP BY settlement_date" in sql
    assert "argMax(quantity, ingested_at)" in sql
    assert "argMax(price, ingested_at)" in sql


def test_newest_first():
    sql, _ = queries.fails_to_deliver("AAPL")
    assert "ORDER BY settlement_date DESC" in sql


def test_a_plans_history_floor_still_applies():
    sql, params = queries.fails_to_deliver("AAPL", since="2025-01-01")
    assert "AND settlement_date >= {since:Date}" in sql
    assert params["since"] == "2025-01-01"


def test_gaps_are_returned_as_gaps():
    """Coverage is a side effect of trading: a security with no fails on a date
    is absent. A day with no fails and a day outside coverage are the same
    absence here, and neither is a zero — so nothing is filled in."""
    sql, _ = queries.fails_to_deliver("AAPL")
    assert "WITH FILL" not in sql
    assert "ifNull" not in sql


def test_the_one_day_price_shift_is_documented_and_not_tied_to_settlement():
    """The price is the close of the day BEFORE the settlement date: joined on
    the settlement date the median difference against eod_bars is 0.78%,
    shifted back one day it is exactly 0.

    The shift does not track the settlement cycle, which is the tempting
    explanation and the wrong one. US equities moved T+2 -> T+1 in May 2024 and
    the one-day shift is exact on both sides — over 2023 Q1, squarely T+2, a
    two-day shift gives 1.19% where one day gives 0. Pinned so nobody "fixes"
    the shift the next time a settlement convention changes."""
    doc = queries.fails_to_deliver.__doc__
    assert "close of the day BEFORE" in doc
    assert "does not track the settlement cycle" in doc


def test_public_closes_are_dated_by_the_trading_day_not_settlement():
    sql, params = queries.public_closes("aapl")
    assert params["symbol"] == "AAPL"
    # Monday settlements carry Friday's close; other days the day before.
    assert "settlement_date - 3" in sql and "settlement_date - 1" in sql
    assert "price > 0" in sql and "median(price)" in sql


def test_weekly_public_closes_keep_the_day_each_close_was_struck():
    sql, _ = queries.public_closes("AAPL", interval="week")
    assert "argMax(close, dt)" in sql and "max(dt)" in sql
    assert "toStartOfWeek(dt, 1)" in sql


def test_archive_names_from_both_eras_resolve_to_their_first_month():
    from src.ingest.ftd import archive_period
    assert archive_period("cnsfails202608b") == "2026-08"
    assert archive_period("cnsfails201006a_2") == "2010-06"
    assert archive_period("cnsp_sec_fails_2004q3") == "2004-07"
    assert archive_period("readme") is None


def test_backfill_lists_only_archives_before_the_cut_oldest_first():
    from src.ingest.ftd import archive_paths
    page = ('<a href="/files/data/fails-deliver-data/cnsfails201709a.zip">'
            '<a href="/files/data/fails-deliver-data/cnsfails200907b.zip">'
            '<a href="/files/data/frequently-requested-foia-document-fails-deliver-data/cnsp_sec_fails_2004q2.zip">'
            '<a href="/files/data/fails-deliver-data/cnsfails200907b.zip">')
    assert [p.rsplit("/", 1)[1] for p in archive_paths(page, before="2017-09")] == [
        "cnsp_sec_fails_2004q2.zip", "cnsfails200907b.zip"]


def test_archives_outside_the_usual_folder_are_found():
    """The SEC published Feb-Apr 2020 under /files/node/add/data_distribution/
    and May 2026 under /files/data/other/: read from one folder, those four
    months were missing, and with them the March 2020 month-end close."""
    from src.ingest.ftd import archive_paths, paths_for_months

    page = ('<a href="/files/node/add/data_distribution/cnsfails202003a.zip">'
            '<a href="/files/data/other/fails-deliver-data/cnsfails202605b.zip">'
            '<a href="/files/data/fails-deliver-data/cnsfails202604a.zip">')
    names = [p.rsplit("/", 1)[1] for p in archive_paths(page)]
    assert names == ["cnsfails202003a.zip", "cnsfails202604a.zip", "cnsfails202605b.zip"]
    assert paths_for_months(page, ["2020-03", "2026-05"]) == [
        "/files/node/add/data_distribution/cnsfails202003a.zip",
        "/files/data/other/fails-deliver-data/cnsfails202605b.zip"]
