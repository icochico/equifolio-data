"""The backtest's yardstick: outcomes count dividends, a gate knows how much of a
difference is luck, and the newest dates are kept back for a final exam."""
import importlib.util
import json
import math
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import polars as pl
import pytest

spec = importlib.util.spec_from_file_location("fvb_ys", Path("scripts/fv_backtest.py"))
BT = importlib.util.module_from_spec(spec)
spec.loader.exec_module(BT)

MOS = [date(2024, m, 28) for m in range(1, 13)]


def rets(split=None):
    return pl.DataFrame({"symbol": ["A"] * 12, "mo": MOS, "px": [50.0] * 12, "ret": [None] + [0.0] * 11,
                         "split": split or [1.0] * 12})


def filed(dividends=400.0, shares=100.0, preferred=None):
    s = {("A", "annual", "dividends_paid"): [(date(2023, 12, 31), dividends, date(2024, 1, 1))],
         ("A", "annual", "shares_diluted"): [(date(2023, 12, 31), shares, date(2024, 1, 1))]}
    if preferred is not None:
        s[("A", "annual", "preferred_dividends")] = [(date(2023, 12, 31), preferred, date(2024, 1, 1))]
    return s


def growth(frame):
    return math.exp(sum(x for x in frame["ret"] if x is not None))


def test_a_dividend_is_part_of_the_outcome():
    # $4 a share a year on a $50 price is 8% a year: eleven months of it.
    out = BT.total_returns(rets(), filed())
    assert growth(out) == pytest.approx((1 + 0.08 / 12) ** 11)
    assert out["ret"][0] is None


def test_a_company_that_files_no_dividend_keeps_its_price_return():
    assert BT.total_returns(rets(), {}).equals(rets())


def test_preferred_dividends_are_not_the_common_holders():
    assert growth(BT.total_returns(rets(), filed(preferred=100.0))) == pytest.approx((1 + 0.06 / 12) ** 11)


def test_a_dividend_counts_only_once_filed():
    s = filed()
    s[("A", "annual", "dividends_paid")] = [(date(2023, 12, 31), 400.0, date(2024, 6, 1))]
    assert growth(BT.total_returns(rets(), s)) == pytest.approx((1 + 0.08 / 12) ** 7)


def test_a_split_after_the_share_count_rescales_it():
    split = [1.0, 2.0] + [1.0] * 10
    out = BT.total_returns(rets(split), filed())
    # 200 shares from February on, so $2 a share.
    assert growth(out) == pytest.approx((1 + 0.04 / 12) ** 11)


def test_an_impossible_yield_is_a_unit_error_and_adds_nothing():
    assert BT.total_returns(rets(), filed(dividends=40_000.0)).equals(rets())


def test_a_gap_in_the_months_carries_the_dividends_of_the_months_missed():
    r = rets().filter(~pl.col("mo").is_in([MOS[3], MOS[4]]))
    assert growth(BT.total_returns(r, filed())) == pytest.approx((1 + .08 / 12) ** 8 * (1 + .08 / 12 * 3))


def ics(diff, n=40, noise=0.02, seed=3):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2013-03-31", periods=n, freq="QE")
    base = pd.Series(rng.normal(0.04, 0.1, n), index=idx)
    return base, base + diff + rng.normal(0, noise, n)


def test_a_clear_gain_is_better():
    d = BT.ic_difference(*ics(0.03))
    assert d["call"] == "better" and d["t"] > 2


def test_a_clear_loss_is_worse():
    assert BT.ic_difference(*ics(-0.03))["call"] == "worse"


def test_a_tiny_difference_measured_tightly_is_no_worse():
    assert BT.ic_difference(*ics(-0.0005, noise=0.002))["call"] == "no worse"


def test_a_difference_lost_in_noise_is_unclear():
    assert BT.ic_difference(*ics(0.0, noise=0.08))["call"] == "unclear"


def test_the_same_model_twice_is_no_worse_not_better():
    b, _ = ics(0)
    d = BT.ic_difference(b, b)
    assert d["diff"] == 0 and d["call"] == "no worse"


def test_overlapping_outcomes_widen_the_error():
    # Four quarters share most of a year's return: the error must exceed the
    # one that takes every date as new evidence.
    rng = np.random.default_rng(0)
    e = rng.normal(0, 0.03, 63)
    x = pd.Series(np.convolve(e, np.ones(4), "valid"), index=pd.date_range("2010-03-31", periods=60, freq="QE"))
    d = BT.ic_difference(x * 0, x)
    assert d["se"] > 1.4 * x.std(ddof=1) / math.sqrt(len(x))


def dated(dates):
    return pd.DataFrame({"date": pd.to_datetime(dates), "key": list(range(len(dates)))})


def test_the_newest_dates_are_kept_out_of_every_gate():
    dev, held = BT.split_holdout(dated(["2023-12-31", "2024-03-31", "2025-09-30"]))
    assert list(dev.key) == [0] and list(held.key) == [1, 2]


def test_a_candidate_sits_the_final_exam_once(tmp_path):
    ledger = tmp_path / "exams.jsonl"
    BT.record_exam(str(ledger), "slow-growth", {"diff": 0.001})
    with pytest.raises(ValueError, match="slow-growth"):
        BT.record_exam(str(ledger), "slow-growth", {"diff": 0.002})
    assert [json.loads(x)["name"] for x in ledger.read_text().splitlines()] == ["slow-growth"]


def test_the_gap_record_groups_by_upside_and_is_relative_to_the_average():
    df = pd.DataFrame({"date": pd.Timestamp("2015-03-31"), "price": 10.0,
                       "fair_value": [4.0, 9.8, 35.0, 40.0], "rel": [-0.1, 0.0, 0.05, 0.07],
                       "beat": [False, False, True, True]})
    rec = {r["from"]: r for r in BT.gap_records(df)}
    assert rec[-1.0]["vs_average_pct"] == pytest.approx(-10.0)
    assert rec[2.0]["vs_average_pct"] == pytest.approx(6.0) and rec[2.0]["sample"] == 2
    assert rec[2.0]["beat_median"] == 1.0


def quarters(rel, n=48):
    d = pd.date_range("2012-03-31", periods=n, freq="QE")
    return pd.DataFrame({"date": d, "price": 10.0, "fair_value": 13.0, "rel": rel, "beat": True})


def test_a_gap_whose_outcome_flips_between_eras_is_not_clear():
    # +20 points on average, but -20 for the first half and +60 for the second.
    rec, = BT.gap_records(quarters([-0.2] * 24 + [0.6] * 24))
    assert rec["vs_average_pct"] == pytest.approx(20.0) and not rec["clear"]


def test_a_gap_that_paid_steadily_is_clear():
    rng = np.random.default_rng(2)
    rec, = BT.gap_records(quarters(0.05 + rng.normal(0, 0.02, 48)))
    assert rec["clear"]


def test_one_date_is_never_clear():
    rec, = BT.gap_records(quarters([0.05], 1))
    assert not rec["clear"]
