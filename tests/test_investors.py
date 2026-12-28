"""Top Investors: positions, prices, returns, changes, and the roster."""
from __future__ import annotations

from datetime import date

import numpy as np
import polars as pl
import pytest

from src.api import investors as api
from src.investors import changes, positions, returns
from src.investors.roster import roster


def _rows(**over):
    base = {"holder_cik": 1, "period_end": "2022-12-31", "filed": "2023-02-14", "cusip": "A", "value": 100.0, "shares": 1.0}
    return base | over


def test_values_filed_in_thousands_after_the_change_are_put_right():
    rows = [_rows(holder_cik=h, value=1000.0 * n, shares=10.0 * n) for h, n in ((1, 1), (2, 2), (3, 3))]
    df = positions.in_dollars(pl.DataFrame([*rows, _rows(holder_cik=4, value=5.0, shares=50.0)]))
    assert sorted((df["value"] / df["shares"]).round(6).to_list()) == [100.0] * 4


def test_before_2023_values_are_thousands_whoever_files_them():
    rows = [_rows(holder_cik=h, period_end="2022-09-30", filed="2022-11-14", value=1.0, shares=10.0) for h in (1, 2, 3)]
    dollars = _rows(holder_cik=4, period_end="2022-09-30", filed="2022-11-14", value=1000.0, shares=10.0)
    assert positions.in_dollars(pl.DataFrame([*rows, dollars]))["value"].to_list() == [1000.0] * 4


@pytest.mark.parametrize("code,want", [("XOMXXXX", "XOM"), ("HONZZZZ", "HON"), ("LRCXXXXX", "LRCX"), ("BRKB", "BRK-B"), ("GONE", "GONE"), ("", "")])
def test_placeholder_tickers_become_the_live_one(code, want):
    assert positions.live_ticker(code, {"XOM", "HON", "LRCX", "BRK-B"}) == want


def test_quarter_ends():
    assert positions.quarter_ends(date(2021, 9, 30), date(2022, 4, 1)) == [date(2021, 9, 30), date(2021, 12, 31), date(2022, 3, 31)]


def _move(px0, px1, held=1.0, c0=np.nan, c1=np.nan, filers=100):
    s, m, b = returns.moves([px0], [px1], [held], [c0], [c1], [filers])
    return round(float(s[0]), 4), round(float(m[0]), 4), str(b[0])


def test_a_move_the_market_agrees_with():
    assert _move(100, 110, 1.0, 50, 55) == (1.0, 1.1, "market")


def test_a_split_is_not_a_fall():
    # NVIDIA, ten for one in June 2024: the bars are already adjusted.
    assert _move(903.6, 123.5, 10.0, 90.4, 123.5) == (10.0, 1.3668, "market")


def test_a_split_nobody_quotes_is_read_from_the_shares_held():
    assert _move(100, 52, 2.0) == (2.0, 1.04, "filings")


def test_a_spin_off_uses_the_market_which_counts_what_was_handed_out():
    assert _move(175.5, 159, 1.0, 140.1, 159)[2] == "market"


def test_a_wrong_quote_gives_way_to_the_filings():
    # Corteva, September 2026: a bad bar at 11.7.
    assert _move(84.7, 77.7, 1.0, 84.7, 11.7)[1:] == (0.9174, "filings")


def test_what_cannot_be_priced_is_left_out():
    assert _move(10, np.nan)[2] == "gone"
    assert _move(0.06, 72.0, filers=5)[2] == "gone"          # a unit, not a rise
    assert _move(10, 11, filers=2)[2] == "gone"              # two filers' word


def test_an_unadjusted_reverse_split_is_caught():
    split, move, basis = _move(0.16, 11.85, 0.02, 0.16, 11.85)
    assert (split, basis) == (0.02, "filings") and 1.2 < move < 1.6


def test_a_position_priced_unlike_everyone_elses_is_not_believed():
    assert returns.believable(np.array([100.0, 100_000.0]), np.array([1.0, 1.0]), np.array([101.0, 101.0])).tolist() == [True, False]


def test_portfolio_growth_is_over_what_is_known():
    g, cov = returns.portfolio_growth(np.array([0, 0, 1]), np.array([0, 1, 1]), np.array([75.0, 25.0, 10.0]),
                                      np.array([[1.0, 1.2], [1.0, 9.0]]), np.array([True, False, False]), 2)
    assert g[0].tolist() == [1.0, 1.2] and cov.tolist() == [0.75, 0.0]


def test_quarters_chain_and_a_gap_starts_again():
    d = [date(2025, 3, 31), date(2025, 6, 30), date(2025, 9, 30), date(2025, 12, 31)]
    legs = [(d[i], d[i + 1], np.array([[1.0, 1.1], [1.0, 1.1]]), np.array([True, i != 1])) for i in range(3)]
    curve = returns.chain(legs, d, 2)
    assert curve[0].round(2).tolist() == [100.0, 110.0, 121.0, 133.1]
    assert np.isnan(curve[1][:2]).all() and curve[1][2:].round(2).tolist() == [100.0, 110.0]


def test_the_grid_has_the_anchors_and_the_deadlines():
    g = returns.grid(date(2021, 9, 30), date(2026, 12, 24))
    assert {date(2025, 12, 24), date(2023, 12, 24), date(2021, 12, 24), date(2021, 11, 14), date(2025, 12, 31)} <= set(g)


def test_half_a_year_back_is_a_real_day():
    assert returns.half_year_back(date(2026, 12, 24)) == date(2026, 6, 24)
    assert returns.half_year_back(date(2027, 1, 31)) == date(2026, 7, 31)
    assert returns.half_year_back(date(2026, 8, 31)) == date(2026, 2, 28)
    assert returns.half_year_back(date(2026, 6, 30)) == date(2025, 12, 30)
    assert date(2026, 6, 24) in returns.grid(date(2021, 9, 30), date(2026, 12, 24))


def test_drawdown():
    assert returns.drawdown(np.array([[100.0, 120.0, 90.0, 130.0]])).round(1).tolist() == [-25.0]


def test_the_larger_of_two_reports_counts():
    df = pl.DataFrame({"filer": [1, 2, 2], "holder_cik": [9, 9, 9], "value": [5.0, 4.0, 4.0]})
    assert returns.larger_report(df)["filer"].to_list() == [2, 2]


def _frame(rows):
    return pl.DataFrame([{"holder_cik": 1, "symbol": s, "cusip": c, "issuer": s, "shares": float(n), "value": float(v)} for s, c, n, v in rows],
                        schema={"holder_cik": pl.Int64, "symbol": pl.Utf8, "cusip": pl.Utf8, "issuer": pl.Utf8, "shares": pl.Float64, "value": pl.Float64})


def test_changes_between_two_filings():
    prev = _frame([("SPLT", "1", 10, 1000), ("SOLD", "2", 5, 50), ("GONE", "3", 5, 50), ("MOVED", "4", 10, 100), ("KEPT", "6", 10, 100)])
    cur = _frame([("SPLT", "1", 100, 1100), ("MOVED", "5", 12, 144), ("KEPT", "6", 10, 90), ("NEW", "7", 1, 10)])
    before = pl.DataFrame({"cusip": ["1", "2", "3", "4", "6"], "split": [10.0, 1, 1, 1, 1], "move": [1.1, 1.0, 0, 1.2, .9],
                           "basis": ["market", "market", "gone", "market", "market"]})
    after = pl.DataFrame({"cusip": ["1", "2", "4", "5", "6", "7"], "px": [11.0, 10.0, 12.0, 12.0, 9.0, 10.0]})
    got = {r["key"]: r for r in changes.changes(prev, cur, before, after).to_dicts()}
    assert {k: r["action"] for k, r in got.items()} == {
        "SPLT": "held", "SOLD": "sold", "GONE": "gone", "MOVED": "added", "KEPT": "held", "NEW": "new"}
    assert round(got["MOVED"]["change_pct"]) == 20
    assert got["GONE"]["traded"] == 0 and got["SOLD"]["traded"] == -50
    s = changes.summarise(changes.changes(prev, cur, before, after)).to_dicts()[0]
    assert (s["new_count"], s["added_count"], s["sold_count"]) == (1, 1, 1)


def test_estimated_cost_follows_what_was_added():
    q = [date(2025, 3, 31), date(2025, 6, 30), date(2025, 9, 30)]
    cost, began, before = api._cost([(q[0], 10, 100.0), (q[1], 20, 120.0), (q[2], 10, 130.0)], date(2021, 9, 30))
    assert (cost, began, before) == (105.0, q[0], False)       # 10 at 100, 10 at 110, half sold
    assert api._cost([(q[0], 10, 100.0)], q[0]) == (None, q[0], True)


def test_names_read_like_names():
    assert api.tidy("AMERICAN EXPRESS CO") == "American Express Co"
    assert api.tidy("BANK OF AMERICA CORP /DE/") == "Bank of America Corp"
    assert api.tidy("AMAZON COM INC") == "Amazon Com Inc"
    assert api.tidy("Himalaya Capital Management LLC") == "Himalaya Capital Management LLC"


def test_the_roster_is_well_formed():
    people = roster()
    assert len(people) >= 60 and {p["kind"] for p in people} == {"investor", "fund", "company", "official"}
    for p in people:
        assert p.get("ciks") or p.get("house") or p.get("oge"), p["slug"]


def test_a_stock_nobody_reports_any_more_keeps_its_market_move():
    nan = float("nan")
    split, move, basis = returns.moves([10.0, 10.0, 10.0], [nan, nan, nan], [nan] * 3, [10.1, 10.1, 50.0], [0.5, nan, 55.0], [9, 9, 9])
    assert basis.tolist() == ["quote", "gone", "gone"]
    assert move[0] == pytest.approx(0.5 / 10.1) and move[1] == move[2] == 0


def _table(rows):
    return pl.DataFrame(rows, orient="row", schema={"holder_cik": pl.Int64, "cusip": pl.Utf8, "filed": pl.Utf8, "holder_name": pl.Utf8,
                                                   "symbol": pl.Utf8, "issuer": pl.Utf8, "shares": pl.Float64, "value": pl.Float64})


def test_a_live_quarter_gets_back_the_rows_the_shared_table_lost():
    day, old = "2026-11-14", "2026-10-20"
    table = _table([(1, "037833100", day, "M", "AAPL", "APPLE", 10.0, 2000.0), (1, "G00000101", day, "M", "", "KEPT", 1.0, 50.0)])
    raw = _table([(1, "037833100", day, "M", "AAPL", "APPLE", 10.0, 2.0),    # in thousands; put right in the table
                  (1, "G11111103", day, "M", "", "LOST", 5.0, 0.3), (1, "67066g104", day, "M", "", "NVIDIA", 3.0, 0.6),
                  (1, "G22222101", old, "M", "", "REPLACED", 9.0, 9.0),      # an earlier report, since restated
                  (1, "67066G904", day, "M", "", "NVIDIA CALL", 9.0, 9.0), (1, "278768AB2", day, "M", "", "A BOND", 9.0, 9.0)])
    got = positions.live_quarter(table, raw, {"67066G104": "NVDA"}, {}).sort("cusip")
    assert dict(zip(got["cusip"], got["value"], strict=True)) == {
        "037833100": 2000.0, "67066G104": 600.0, "G00000101": 50.0, "G11111103": 300.0}
    assert got.filter(pl.col("cusip") == "67066G104")["symbol"].item() == "NVDA"
    # Without the files, what the table has.
    assert len(positions.live_quarter(table, None, {}, {})) == 2


def test_a_change_of_ticker_is_not_a_trade():
    import polars as pl

    from src.investors.changes import changes

    def held(symbol, shares):
        return pl.DataFrame({"holder_cik": [1], "cusip": ["69932A204"], "symbol": [symbol], "issuer": ["PARAMOUNT"],
                             "shares": [shares], "value": [shares * 10.0]})

    before = pl.DataFrame({"cusip": ["69932A204"], "split": [1.0], "move": [1.0], "basis": ["filers"]})
    after = pl.DataFrame({"cusip": ["69932A204"], "px": [10.0]})
    [row] = changes(held("PSKY", 100.0), held("SKYD", 100.0), before, after).to_dicts()
    assert (row["symbol"], row["action"], row["traded"]) == ("SKYD", "held", 0.0)
