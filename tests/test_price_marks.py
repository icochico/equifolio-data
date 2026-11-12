"""Quarter-end price marks derived from 13F filings."""
from __future__ import annotations

from datetime import date

import pytest

from src.api import licensing, queries
from src.ingest.eod import DERIVED_SOURCES, redistributable_providers
from src.load.compute import _price_period_type, _prices_sql

pl = pytest.importorskip("polars")

from src.transform.price_marks import SOURCE_13F, SOURCE_NPORT, derive_marks  # noqa: E402


def _holdings(symbol: str, period: str, price: float, n: int, **overrides):
    # Each row its own holding, as the silver identifies them (13F, N-PORT).
    rows = [{"symbol": symbol, "period_end": period, "shares": 100.0,
             "value": price * 100.0, "holder_cik": i, "cusip": symbol, "filed": period,
             "fund_series_id": f"S{i}", "holding_cusip": symbol} for i in range(n)]
    for k, v in overrides.items():
        rows[0][k] = v
    return rows


def test_the_median_recovers_the_closing_price():
    """A filer reports value and shares for the same quarter-end, so their ratio
    is that filer's arithmetic on the close."""
    out = derive_marks(pl.DataFrame(_holdings("AAPL", "2026-03-31", 253.79, 25)))
    assert out["close"].to_list() == [253.79]
    assert out["filers"].to_list() == [25]
    assert out["source"].to_list() == ["sec_13f"]


def test_one_mistaken_filer_does_not_move_the_answer():
    """The estimator is a median precisely so a filing in the wrong units is
    outvoted rather than averaged in."""
    rows = _holdings("AAPL", "2026-03-31", 253.79, 25)
    rows.append({"symbol": "AAPL", "period_end": "2026-03-31",
                 "shares": 100.0, "value": 253.79 * 100_000})  # thousands, not dollars
    out = derive_marks(pl.DataFrame(rows))
    assert out["close"].to_list() == [253.79]


def test_a_thinly_held_security_produces_no_mark():
    """Below the floor one mistaken filing *is* the answer, so no answer is
    given — a wrong price silently corrupts every valuation metric downstream."""
    out = derive_marks(pl.DataFrame(_holdings("THIN", "2026-03-31", 10.0, 3)))
    assert len(out) == 0


def test_disagreeing_filers_produce_no_mark():
    """A wide spread means they are not all reporting the same thing. The median
    of that is not a price."""
    rows = ([{"symbol": "X", "period_end": "2026-03-31", "shares": 100.0, "value": 100.0 * i}
             for i in range(1, 26)])
    out = derive_marks(pl.DataFrame(rows))
    assert len(out) == 0, "half the filers disagreeing by 2x is not a consensus"


def test_agreeing_filers_pass_the_spread_guard():
    """Real filings differ in the last decimal, not in magnitude."""
    rows = [{"symbol": "X", "period_end": "2026-03-31", "shares": 100.0,
             "value": 25379.0 + i} for i in range(25)]
    out = derive_marks(pl.DataFrame(rows))
    assert len(out) == 1
    assert out["spread"].to_list()[0] < 0.01


def test_rows_without_a_price_are_dropped_before_the_median():
    rows = _holdings("AAPL", "2026-03-31", 253.79, 25)
    rows += [{"symbol": "AAPL", "period_end": "2026-03-31", "shares": 0.0, "value": 100.0},
             {"symbol": "AAPL", "period_end": "2026-03-31", "shares": 100.0, "value": 0.0},
             {"symbol": "", "period_end": "2026-03-31", "shares": 1.0, "value": 1.0}]
    out = derive_marks(pl.DataFrame(rows))
    assert out["filers"].to_list() == [25], "unpriceable rows never reach the median"


def test_each_quarter_gets_its_own_mark():
    rows = (_holdings("AAPL", "2026-03-31", 253.79, 25)
            + _holdings("AAPL", "2025-12-31", 271.86, 25))
    out = derive_marks(pl.DataFrame(rows)).sort("dt")
    assert out["dt"].to_list() == ["2025-12-31", "2026-03-31"]
    assert out["close"].to_list() == [271.86, 253.79]


# --- how the rest of the platform sees them --------------------------------

def test_filings_derived_prices_are_redistributable():
    """13F filings are public domain, so a price computed from them is too —
    this is the only US equity price data the paid tier can be built on."""
    assert "sec_13f" in DERIVED_SOURCES
    assert "sec_13f" in redistributable_providers()
    assert licensing.dataset_is_redistributable("price_marks")


def test_fails_to_deliver_closes_are_redistributable():
    """The SEC publishes the FTD files itself; a close read from them is as
    public-domain as a 13F mark, and withholding it contradicted the metrics."""
    assert "sec_ftd" in DERIVED_SOURCES
    assert "sec_ftd" in redistributable_providers()


def test_the_metric_engine_reads_marks_by_default():
    sql = _prices_sql()
    assert "FROM price_marks" in sql
    assert "FROM eod_bars" not in sql, "the default must not be the vendor bars"


def test_a_mark_is_not_reported_as_a_daily_bar():
    """There is one per fiscal quarter; a consumer asking for period=daily
    expects a daily series."""
    assert _price_period_type() == "quarterly"


def test_marks_carry_no_intraday_columns():
    """A mark is one closing price. Reporting 0 for open/high/low would state a
    falsehood, so they are NULL and the analytics that need them drop out."""
    sql = _prices_sql()
    assert "NULL AS high" in sql and "NULL AS low" in sql and "NULL AS volume" in sql


def test_marks_are_not_split_adjusted():
    """adj_close mirrors close: these are as-traded prices, which is what an
    as-reported share count and EPS belong beside."""
    assert "close AS adj_close" in _prices_sql()


def test_the_marks_query_is_newest_first():
    sql, params = queries.price_marks("aapl", limit=8)
    assert "ORDER BY dt DESC" in sql
    assert params == {"symbol": "AAPL", "lim": 8}



def test_the_same_arithmetic_works_on_fund_holdings():
    """13F and N-PORT report the same two numbers about the same securities: a
    market value and a share count as of one date. N-PORT's funds report monthly,
    which is what fills in the months between quarter ends."""
    rows = [{"symbol": "AAPL", "period_end": "2026-04-30", "shares": 100.0,
             "value": 27135.0} for _ in range(25)]
    out = derive_marks(pl.DataFrame(rows), source=SOURCE_NPORT)
    assert out["close"].to_list() == [271.35]
    assert out["source"].to_list() == [SOURCE_NPORT]
    assert out["dt"].to_list() == ["2026-04-30"], "a month end, not a quarter end"


def test_both_derived_sources_are_redistributable():
    """Both are public domain, so both may back the paid tier."""
    from src.ingest.eod import DERIVED_SOURCES, redistributable_providers

    assert {SOURCE_13F, SOURCE_NPORT} <= set(DERIVED_SOURCES)
    assert {SOURCE_13F, SOURCE_NPORT} <= set(redistributable_providers())


def test_a_fails_to_deliver_price_is_the_prior_trading_days_close():
    """Settled Monday 3 Aug: the price printed is Friday 31 July's close."""
    import polars as pl

    from src.transform.price_marks import SOURCE_FTD, ftd_marks
    df = pl.DataFrame({"symbol": ["TTAM", "TTAM", "TTAM", "X"],
                       "settlement_date": ["2026-08-03", "2026-08-03", "2026-08-05", "2026-08-05"],
                       "price": [15.48, 15.50, 15.9, 0.0]})
    out = ftd_marks(df).sort("dt")
    # July's last mark and August's (also the newest)
    assert out["dt"].cast(pl.Utf8).to_list() == ["2026-07-31", "2026-08-04"]
    assert out["close"].to_list()[0] == 15.49
    assert set(out["source"]) == {SOURCE_FTD}


def test_fails_marks_by_symbol_slice_match_the_whole_file():
    """Sliced by symbol, every slice still dates its monthly window from the
    whole file's newest mark, not its own."""
    import polars as pl

    from src.transform.price_marks import ftd_marks, ftd_marks_by_symbol
    rows = []
    for i in range(30):
        for day in ("2023-06-14", "2024-01-10", "2024-01-24", "2025-08-05", "2026-08-05"):
            if i % 7 == 0 and day == "2026-08-05":
                continue  # some symbols stop failing before the newest date
            rows.append({"symbol": f"S{i}", "settlement_date": day, "price": 1.0 + i})
    df = pl.DataFrame(rows)
    key = ["symbol", "dt"]
    whole = ftd_marks(df).sort(key)
    sliced = ftd_marks_by_symbol(df.lazy(), chunk_rows=20).sort(key)
    assert sliced.equals(whole)
    assert "2023-06-13" not in sliced["dt"].cast(pl.Utf8).to_list(), "outside two years"


def test_a_silver_partition_with_a_new_column_does_not_stop_the_build(tmp_path):
    """etf_holdings gained asset_cat in October 2026, and the scan over old
    and new partitions failed: no marks were built from 11 October."""
    from src.transform.price_marks import build

    root = tmp_path / "silver" / "etf_holdings"
    old = _holdings("ACME", "2026-08-31", 10.0, 3)
    new = [dict(r, period_end="2026-09-30", value=1100.0, asset_cat="EC")
           for r in _holdings("ACME", "2026-09-30", 11.0, 3)]
    for dt, rows in (("2026-09-05", old), ("2026-10-10", new)):
        (root / f"dt={dt}").mkdir(parents=True)
        pl.DataFrame([dict(r, holding_ticker=r.pop("symbol")) for r in rows]).with_columns(
            pl.col("period_end").str.to_date()).write_parquet(root / f"dt={dt}" / "data.parquet")
    n = build(data_dir=str(tmp_path), as_of="2026-10-20", min_filers=1)
    marks = pl.read_parquet(tmp_path / "silver" / "price_marks" / "dt=2026-10-20" / "data.parquet")
    assert n == 2 and sorted(marks["close"].to_list()) == [10.0, 11.0]


def test_a_reused_tickers_fails_marks_start_with_its_security(tmp_path):
    """Under SPCX the fails file printed the Tuttle SPAC ETF's $22 until April
    2026 and SpaceX's $150 from June. N-PORT rows are resolved by CUSIP to the
    current security, so a fund's mark from before the reuse is its own."""
    from src.transform.price_marks import build

    ftd = tmp_path / "silver" / "ftd" / "dt=2026-10-01"
    ftd.mkdir(parents=True)
    pl.DataFrame({"settlement_date": ["2026-04-07", "2026-06-16", "2026-09-30"],
                  "cusip": ["19423L672", "84615Q103", "84615Q103"],
                  "symbol": ["SPCX"] * 3, "quantity": [1, 1, 1],
                  "description": ["COLLABORATIVE INVT SER TR SPAC", "SPACE EXPL", "SPACE EXPL"],
                  "price": [22.0, 140.0, 150.0]}).write_parquet(ftd / "data.parquet")
    etf = tmp_path / "silver" / "etf_holdings" / "dt=2026-10-01"
    etf.mkdir(parents=True)
    pl.DataFrame([dict(r, holding_ticker=r.pop("symbol")) for r in _holdings("SPCX", "2026-03-31", 99.0, 2)]
                 ).with_columns(pl.col("period_end").str.to_date()).write_parquet(etf / "data.parquet")
    build(data_dir=str(tmp_path), as_of="2026-10-20", min_filers=1)
    marks = pl.read_parquet(tmp_path / "silver" / "price_marks" / "dt=2026-10-20" / "data.parquet")
    assert sorted(marks["close"].to_list()) == [99.0, 140.0, 150.0]


def test_the_marks_query_reads_each_mark_once():
    """price_marks is a replacing merge tree: a rebuilt mark sits beside the
    one it replaces until a merge, and unmerged both were served."""
    sql, _ = queries.price_marks("aapl")
    assert "FROM price_marks FINAL" in sql


def test_marks_by_quarter_match_marks_over_the_whole_frame():
    """The 13F silver grew to 58M rows, two bulk quarters of ~21M each, and
    collecting it whole took 6.3 GB: the weekly build was killed by the
    scheduler's 4 GB limit and took the scheduler down with it. A mark is one
    symbol at one quarter end, so deriving each quarter on its own changes
    nothing."""
    from src.transform.price_marks import marks_by_quarter

    rows = (_holdings("AAPL", "2026-03-31", 253.79, 25)
            + _holdings("AAPL", "2025-12-31", 250.0, 9)
            + _holdings("MSFT", "2026-03-31", 380.0, 6)
            + _holdings("THIN", "2025-12-31", 10.0, 3))
    whole = derive_marks(pl.DataFrame(rows), min_filers=5)
    split = marks_by_quarter(pl.DataFrame(rows).lazy(), min_filers=5, source=SOURCE_13F)
    assert split.equals(whole)
    assert split["dt"].to_list() == ["2025-12-31", "2026-03-31", "2026-03-31"]


def test_marks_by_quarter_of_nothing_is_empty():
    from src.transform.price_marks import marks_by_quarter

    empty = pl.DataFrame(schema={"symbol": pl.String, "period_end": pl.String,
                                 "shares": pl.Float64, "value": pl.Float64})
    assert marks_by_quarter(empty.lazy(), source=SOURCE_13F).height == 0


def test_a_large_quarter_is_sliced_by_symbol_without_changing_a_mark():
    from src.transform.price_marks import marks_by_quarter

    rows = []
    for i in range(40):
        rows += _holdings(f"S{i}", "2026-03-31", 10.0 + i, 6)
    whole = derive_marks(pl.DataFrame(rows), min_filers=5)
    sliced = marks_by_quarter(pl.DataFrame(rows).lazy(), min_filers=5, chunk_rows=50)
    assert sliced.height == 40
    assert sliced.equals(whole)


def test_a_given_horizon_sets_the_monthly_window():
    """A symbol that stopped failing a year ago still gets the file's window."""
    import polars as pl

    from src.transform.price_marks import ftd_marks
    df = pl.DataFrame({"symbol": ["OLD"] * 2, "settlement_date": ["2024-06-14", "2025-08-05"],
                       "price": [5.0, 6.0]})
    own = ftd_marks(df)["dt"].cast(pl.Utf8).to_list()
    shared = ftd_marks(df, horizon=date(2026, 8, 4))["dt"].cast(pl.Utf8).to_list()
    assert "2024-06-13" in own
    assert "2024-06-13" not in shared and "2025-08-04" in shared


def test_a_holding_written_to_several_partitions_is_one_filer():
    """Daily and backfill partitions repeat the same 13F rows: 57.9M rows held
    13.4M holdings in November 2026, and three filers counted as twelve."""
    from src.transform.price_marks import marks_by_quarter

    rows = [{"holder_cik": cik, "cusip": "C1", "symbol": "THIN", "period_end": "2026-03-31",
             "shares": 100.0, "value": 1000.0, "filed": "2026-05-15"}
            for cik in (1, 2, 3) for _ in range(4)]
    lf = pl.DataFrame(rows).lazy()
    assert marks_by_quarter(lf, min_filers=5)["filers"].to_list() == [12]
    assert marks_by_quarter(lf, min_filers=3, holding=["holder_cik", "cusip"])["filers"].to_list() == [3]
    assert marks_by_quarter(lf, min_filers=5, holding=["holder_cik", "cusip"]).is_empty()


def test_an_amended_holding_counts_at_its_latest_filing():
    from src.transform.price_marks import marks_by_quarter

    rows = [{"holder_cik": cik, "cusip": "C1", "symbol": "AMND", "period_end": "2026-03-31",
             "shares": 100.0, "value": 1000.0, "filed": "2026-05-15"} for cik in range(5)]
    rows.append({**rows[0], "value": 5000.0, "filed": "2026-05-01"})
    out = marks_by_quarter(pl.DataFrame(rows).lazy(), min_filers=5,
                           holding=["holder_cik", "cusip"], latest="filed")
    assert out["filers"].to_list() == [5] and out["close"].to_list() == [10.0]
