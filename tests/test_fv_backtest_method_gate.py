"""Phase 3's gate for a change to the fair-value method: ranking holds over the whole
sample and in each half of the dates, and the verdicts keep their order."""
import importlib.util
from pathlib import Path

import numpy as np
import pandas as pd

spec = importlib.util.spec_from_file_location("fvb_mg", Path("scripts/fv_backtest.py"))
BT = importlib.util.module_from_spec(spec)
spec.loader.exec_module(BT)

TR = {"undervalued": 0.03, "fair": 0.0, "expensive": -0.02}


def frame(noise_early: float, noise_late: float) -> pd.DataFrame:
    rng = np.random.default_rng(1)
    rows = []
    for y in range(2016, 2024):
        noise = noise_early if y < 2020 else noise_late
        for q in (3, 6, 9, 12):
            for _ in range(60):
                yy = rng.normal()
                rows.append({"date": pd.Timestamp(y, q, 28), "price": 10.0, "dcf": 10.0, "fair_value": 10.0,
                             "y": yy, "upside": yy + rng.normal() * noise})
    return pd.DataFrame(rows)


def test_a_candidate_that_ranks_better_in_both_halves_passes():
    rep = BT.method_gate_report(frame(2.0, 2.0), frame(1.5, 1.5), TR, TR)
    assert rep["ic_cand"] > rep["ic_base"]
    assert rep["halves_ok"] and rep["passes"]


def test_a_gain_in_one_half_only_fails():
    rep = BT.method_gate_report(frame(2.0, 2.0), frame(1.0, 4.0), TR, TR)
    assert not rep["halves_ok"]
    assert not rep["passes"]


def test_a_gain_that_luck_explains_does_not_pass_as_better():
    base = frame(2.0, 2.0)
    cand = base.assign(upside=base.upside + np.random.default_rng(5).normal(size=len(base)) * 0.05)
    rep = BT.method_gate_report(base, cand, TR, TR)
    assert rep["ic_call"] != "better"
    assert not rep["passes"]


def test_no_worse_passes_when_fewer_values_are_far_from_the_price():
    base = frame(2.0, 2.0)
    base.loc[base.index % 2 == 0, "fair_value"] = 50.0
    cand = base.assign(fair_value=10.0)
    rep = BT.method_gate_report(base, cand, TR, TR)
    assert rep["ic_call"] == "no worse"
    assert rep["far_off_base"] == 0.5 and rep["far_off_cand"] == 0.0
    assert rep["passes"]


def test_the_gate_never_reads_the_held_back_dates():
    late = frame(2.0, 2.0).assign(date=pd.Timestamp("2024-06-30"))
    a = BT.method_gate_report(frame(2.0, 2.0), frame(1.5, 1.5), TR, TR)
    b = BT.method_gate_report(pd.concat([frame(2.0, 2.0), late]), pd.concat([frame(1.5, 1.5), late]), TR, TR)
    assert a["ic_base"] == b["ic_base"] and a["ic_diff"] == b["ic_diff"]


def test_a_flipped_verdict_order_fails_even_when_ic_rises():
    flipped = {"undervalued": -0.01, "fair": 0.0, "expensive": 0.02}
    rep = BT.method_gate_report(frame(2.0, 2.0), frame(1.5, 1.5), TR, flipped)
    assert not rep["track_ok"]
    assert not rep["passes"]


def test_the_halves_split_the_dates_not_the_rows():
    early, late = BT.date_halves(frame(2.0, 2.0))
    assert early.date.max() < late.date.min()
    assert early.date.nunique() == late.date.nunique() == 16
