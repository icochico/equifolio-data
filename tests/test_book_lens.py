import math

import polars as pl
import pytest

from src.transform import book_lens as B


def test_cohorts_follow_the_sic_ranges():
    assert B.cohort_of("6022") == "bank" and B.cohort_of("6199") == "bank" and B.cohort_of("6211") == "bank"
    assert B.cohort_of("6311") == "life"
    assert B.cohort_of("6331") == "pc" and B.cohort_of("6324") == "pc"
    assert B.cohort_of("6798") == "" and B.cohort_of("3674") == "" and B.cohort_of(None) == ""


def test_preferred_stock_is_not_common_equity():
    # JPM-like: $340bn equity of which $20bn preferred, $52bn goodwill, $3bn intangibles.
    assert B.tangible_common(340e9, 20e9, 52e9, 3e9) == pytest.approx(265e9)


def test_a_missing_line_is_zero_and_negative_tce_is_none():
    assert B.tangible_common(10e9, None, None, None) == 10e9
    assert B.tangible_common(1e9, 0, 2e9, 0) is None


def test_rote_is_on_average_tangible_equity():
    assert B.rote(12e9, 110e9, 90e9) == pytest.approx(0.12)
    assert B.rote(12e9, 100e9, None) == pytest.approx(0.12)
    assert B.rote(None, 100e9, 90e9) is None


def _cohort(n, slope=4.0, a=-0.4, cohort="bank", noise=0.0):
    rows = []
    for i in range(n):
        r = -0.05 + 0.25 * i / (n - 1)
        ptb = math.exp(a + slope * r + (noise if i % 2 else -noise))
        rows.append({"symbol": f"S{i}", "cohort": cohort, "price": ptb * 10.0, "tbvps": 10.0,
                     "rote": r, "loss_ratio": None})
    return pl.DataFrame(rows, schema={"symbol": pl.Utf8, "cohort": pl.Utf8, "price": pl.Float64,
                                      "tbvps": pl.Float64, "rote": pl.Float64, "loss_ratio": pl.Float64})


def test_the_fit_recovers_a_known_slope():
    out = B.fit(_cohort(40))
    row = out.filter(pl.col("symbol") == "S0").row(0, named=True)
    assert row["justified_ptb"] == pytest.approx(math.exp(-0.4 + 4.0 * -0.05), rel=1e-6)
    assert row["book_lens_resid_sd"] == pytest.approx(0.0, abs=1e-9)


def test_a_cohort_under_thirty_is_not_fitted():
    assert B.fit(_cohort(29)).height == 0


def test_rote_is_winsorised_before_the_fit():
    df = _cohort(40).with_columns(pl.when(pl.col("symbol") == "S5").then(5.0).otherwise(pl.col("rote")).alias("rote"))
    out = B.fit(df).filter(pl.col("symbol") == "S5").row(0, named=True)
    assert math.log(out["justified_ptb"]) < -0.4 + 4.0 * 0.8 + 1.0


def test_negative_or_missing_tangible_book_gets_no_lens():
    df = _cohort(40).with_columns(pl.when(pl.col("symbol") == "S3").then(None).otherwise(pl.col("tbvps")).alias("tbvps"))
    assert "S3" not in B.fit(df)["symbol"].to_list()


def test_pc_regresses_on_the_loss_ratio_too():
    # A loss ratio that does not move in step with ROTE (collinear regressors
    # are a degenerate cohort, not a fit).
    df = _cohort(40, cohort="pc").with_columns((0.6 + 0.05 * (pl.int_range(0, 40) % 7)).alias("loss_ratio"))
    out = B.fit(df)
    assert out.height == 40 and out["justified_ptb"].is_not_null().all()


def test_the_fit_is_estimated_on_investable_members_and_applied_to_all():
    # 40 large members on a steep line, 40 micro-caps flat at 1x book: the
    # micro-caps must not flatten the slope the large banks are valued on.
    big = _cohort(40, slope=4.0).with_columns(pl.lit(5e9).alias("market_cap"))
    small = _cohort(40, slope=0.0, a=0.0).with_columns(
        (pl.lit("M") + pl.col("symbol")).alias("symbol"), pl.lit(2e8).alias("market_cap"))
    out = B.fit(pl.concat([big, small]))
    s0 = out.filter(pl.col("symbol") == "S39").row(0, named=True)
    assert s0["justified_ptb"] == pytest.approx(math.exp(-0.4 + 4.0 * 0.2), rel=1e-6)
    assert "MS0" in out["symbol"].to_list(), "small members are still valued"


def test_a_non_finite_rote_is_left_out_not_fitted():
    df = _cohort(40).with_columns(pl.when(pl.col("symbol") == "S2").then(float("nan")).otherwise(pl.col("rote")).alias("rote"))
    out = B.fit(df)
    assert "S2" not in out["symbol"].to_list() and out.height == 39


def test_insurance_brokers_are_not_insurers():
    assert B.cohort_of("6411") == "" and B.cohort_of("6399") == "pc"


def test_the_fit_runs_without_numpy(monkeypatch):
    # The scheduler image has no numpy: importing it made every lens build
    # fail, and the snapshot of 17 Oct carried no lens for any bank.
    import builtins
    real = builtins.__import__

    def no_numpy(name, *a, **k):
        if name == "numpy" or name.startswith("numpy."):
            raise ModuleNotFoundError("No module named 'numpy'")
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", no_numpy)
    out = B.fit(_cohort(40))
    assert out.height == 40


def test_a_degenerate_cohort_is_not_fitted():
    # Every member with the same ROTE: the slope is unknowable.
    df = _cohort(40).with_columns(pl.lit(0.1).alias("rote"))
    assert B.fit(df).height == 0


def test_a_quarter_without_a_preferred_line_carries_the_last_filed_figure():
    from datetime import date
    bal = {
        date(2025, 9, 30): {"stockholders_equity": 300.0},
        date(2025, 12, 31): {"stockholders_equity": 300.0, "preferred_stock": 26.0},   # the 10-K
        date(2026, 3, 31): {"stockholders_equity": 301.0},
        date(2026, 9, 30): {"stockholders_equity": 303.0},
        date(2027, 3, 31): {"stockholders_equity": 305.0},                              # 455 days on
    }
    B.carry_preferred(bal)
    assert [bal[d].get("preferred_stock") for d in sorted(bal)] == [None, 26.0, 26.0, 26.0, None]


def test_a_filed_zero_preferred_is_a_redemption_not_a_gap():
    from datetime import date
    bal = {date(2025, 12, 31): {"preferred_stock": 26.0}, date(2026, 3, 31): {"preferred_stock": 0.0},
           date(2026, 6, 30): {}}
    B.carry_preferred(bal)
    assert bal[date(2026, 6, 30)]["preferred_stock"] == 0.0
