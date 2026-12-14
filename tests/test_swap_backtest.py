import importlib.util
import math
from datetime import date
from pathlib import Path

import polars as pl
import pytest

spec = importlib.util.spec_from_file_location("swap_backtest", Path("scripts/swap_backtest.py"))
SB = importlib.util.module_from_spec(spec)
spec.loader.exec_module(SB)


def months(n, end=(2024, 12)):
    out, y, m = [], end[0], end[1]
    for _ in range(n):
        out.append(date(y, m, 1))
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return sorted(out)


def test_similarity_matches_the_api_weights():
    assert SB.similarity(0.8, 1.1, 1.1, 0.30, 0.30, False) == pytest.approx(90.0)
    assert SB.similarity(0.5, 1.0, 1.0, 0.3, 0.3, True) == pytest.approx(80.0)
    assert SB.similarity(None, 1.0, 1.0, 0.3, 0.3, False) == pytest.approx(50.0)


def test_monthly_stats_needs_eight_months():
    mo12 = months(12)
    vals = [0.01, -0.02, 0.03, 0.00, 0.02, -0.01, 0.04, -0.03, 0.01, 0.02, -0.02, 0.05]
    rows = [("LONG", m, v) for m, v in zip(mo12, vals)] + [("SHORT", m, 0.01 * i) for i, m in enumerate(mo12[-7:])]
    rets = pl.DataFrame(rows, schema=["symbol", "mo", "ret"], orient="row")
    mkt = pl.DataFrame({"mo": mo12, "mkt": [v * 0.5 for v in vals]})
    out = SB.monthly_stats(rets, mkt, date(2024, 12, 31))
    assert out["symbol"].to_list() == ["LONG"]
    mean = sum(vals) / 12
    sd = math.sqrt(sum((v - mean) ** 2 for v in vals) / 11)
    assert out["vol"][0] == pytest.approx(sd * math.sqrt(12), abs=1e-9)
    assert out["beta"][0] == pytest.approx(2.0, abs=1e-9)


def test_pair_corr_needs_eight_shared_months():
    mo12 = months(12)
    a = [0.01 * ((i * 7) % 5) for i in range(12)]
    rows = [("A", m, v) for m, v in zip(mo12, a)] + [("B", m, 2 * v) for m, v in zip(mo12, a)] \
        + [("C", m, v) for m, v in zip(mo12[-7:], a[-7:])]
    rets = pl.DataFrame(rows, schema=["symbol", "mo", "ret"], orient="row")
    pairs = pl.DataFrame({"symbol": ["A", "A"], "symbol_c": ["B", "C"]})
    out = SB.pair_corr(rets, pairs, date(2024, 12, 31))
    assert out["symbol_c"].to_list() == ["B"]
    assert out["corr"][0] == pytest.approx(1.0, abs=1e-9)


def test_pick_balanced_stays_inside_top_k():
    df = pl.DataFrame({
        "date": [date(2024, 1, 1)] * 4,
        "symbol": ["S"] * 4,
        "symbol_c": ["A", "B", "C", "D"],
        "sim": [90.0, 80.0, 70.0, 60.0],
        "outlook": [10.0, 20.0, 30.0, 100.0],
    })
    close = SB.pick(df, "close", 3, 0.5)
    assert close["symbol_c"].to_list() == ["A"]
    for mode in ("balanced", "upgrade"):
        got = SB.pick(df, mode, 3, 0.5)
        assert got.height == 1 and got["symbol_c"][0] != "D"
    assert SB.pick(df, "upgrade", 3, 0.5)["symbol_c"][0] == "C"
    assert SB.pick(df, "balanced", 3, 0.0)["symbol_c"][0] == "C"


def test_outlook_missing_reads_fifty_and_both_missing_is_null():
    d = date(2024, 1, 1)
    df = pl.DataFrame({
        "date": [d] * 4,
        "symbol": ["A", "B", "C", "D"],
        "ret6_risk_adj": [1.0, 2.0, None, None],
        "pred_quality": [1.0, None, 3.0, None],
    })
    out = SB.outlook(df)
    assert out[3] is None
    assert out[0] == pytest.approx((50.0 + 50.0) / 2)
    assert out[1] == pytest.approx((100.0 + 50.0) / 2)
    assert out[2] == pytest.approx((50.0 + 100.0) / 2)


def test_harvests_and_pool_filters():
    d = date(2024, 1, 1)
    syms = [f"S{i}" for i in range(10)]
    panel = pl.DataFrame({
        "date": [d] * 10, "symbol": syms, "sic": ["3571"] * 9 + ["3572"],
        "mcap": [100.0] * 10, "sigma_12m": [0.3] * 10,
        "ret_6m": [i / 10 for i in range(10)], "in_universe": [True] * 10,
    })
    h = SB.harvests(panel)
    assert h["symbol"].to_list() == ["S0", "S1", "S2"]
    panel = panel.with_columns(
        pl.when(pl.col("symbol") == "S5").then(1000.0).otherwise(pl.col("mcap")).alias("mcap"))
    p = SB.pool(panel, h.filter(pl.col("symbol") == "S0"))
    cands = p["symbol_c"].to_list()
    assert "S0" not in cands and "S5" not in cands
    assert set(cands) == {"S1", "S2", "S3", "S4", "S6", "S7", "S8", "S9"}
    assert p.filter(pl.col("symbol_c") == "S9")["peer"][0] is False
    assert p.filter(pl.col("symbol_c") == "S1")["peer"][0] is True


def test_compare_and_passes():
    rows = []
    for i, d in enumerate(months(8)):
        rows += [(d, "S", "A", 0.10 + 0.01 * i), (d, "S", "B", 0.0)]
    cand = pl.DataFrame(rows, schema=["date", "symbol", "symbol_c", "y_ret6"], orient="row")
    picks = cand.filter(pl.col("symbol_c") == "A")
    base = cand.filter(pl.col("symbol_c") == "B")
    r = SB.compare(picks, base)
    assert r["dates"] == 8 and r["dates_won"] == 8
    assert r["mean"] == pytest.approx(0.135)
    assert r["first_half"] > 0 and r["second_half"] > 0
    assert SB.passes(r)


def test_passes_needs_both_halves_positive():
    ok = {"mean": 0.01, "t": 1.5, "first_half": 0.02, "second_half": 0.001}
    assert SB.passes(ok)
    assert not SB.passes({**ok, "second_half": -0.001})
    assert not SB.passes({**ok, "t": 0.9})


def test_null_outlook_candidate_ranks_only_in_close():
    d = date(2024, 1, 1)
    df = pl.DataFrame({
        "date": [d] * 4, "symbol": ["S"] * 4, "symbol_c": ["A", "B", "C", "D"],
        "sim": [90.0, 80.0, 70.0, 60.0], "outlook": [None, 20.0, 30.0, 100.0],
    })
    assert SB.pick(df, "close", 3, 0.5)["symbol_c"].to_list() == ["A"]
    assert SB.pick(df, "upgrade", 3, 0.5)["symbol_c"].to_list() == ["C"]
    assert SB.pick(df, "balanced", 3, 0.5)["symbol_c"].to_list() == ["B"]


def test_no_pick_when_every_top_k_outlook_is_null():
    d = date(2024, 1, 1)
    df = pl.DataFrame({
        "date": [d] * 3, "symbol": ["S"] * 3, "symbol_c": ["A", "B", "C"],
        "sim": [90.0, 80.0, 70.0], "outlook": [None, None, 100.0],
    })
    assert SB.pick(df, "upgrade", 2, 0.5).height == 0
    assert SB.pick(df, "balanced", 2, 0.5).height == 0
    assert SB.pick(df, "close", 2, 0.5).height == 1


def test_outlook_ranks_within_each_date():
    d1, d2 = date(2024, 1, 1), date(2024, 2, 1)
    df = pl.DataFrame({
        "date": [d1, d1, d2, d2],
        "symbol": ["A", "B", "A", "B"],
        "ret6_risk_adj": [1.0, 2.0, 9.0, 3.0],
        "pred_quality": [1.0, 2.0, 9.0, 3.0],
    })
    assert SB.outlook(df).to_list() == pytest.approx([50.0, 100.0, 100.0, 50.0])


def test_outlook_rejects_duplicate_date_symbol_rows():
    d = date(2024, 1, 1)
    df = pl.DataFrame({
        "date": [d, d], "symbol": ["A", "A"],
        "ret6_risk_adj": [1.0, 2.0], "pred_quality": [1.0, 2.0],
    })
    with pytest.raises(ValueError):
        SB.outlook(df)


def _synthetic(n_dates=8, n_sym=14):
    import random
    rnd = random.Random(7)
    qe = [date(2020 + (i // 4), 3 * (i % 4) + 3, 28) for i in range(n_dates)]
    syms = [f"S{i}" for i in range(n_sym)]
    rows, oos_rows = [], []
    for d in qe:
        for i, s in enumerate(syms):
            rows.append((d, s, "3571", 100.0, 0.3 + 0.01 * i, rnd.random(), rnd.random(), True, rnd.gauss(0, 0.1)))
            oos_rows.append((d, s, rnd.random()))
    panel = pl.DataFrame(rows, schema=["date", "symbol", "sic", "mcap", "sigma_12m", "ret_6m", "ret6_risk_adj",
                                       "in_universe", "y_ret6"], orient="row")
    oos = pl.DataFrame(oos_rows, schema=["date", "symbol", "pred_quality"], orient="row")
    mos = months(40, end=(2022, 12))
    rets = pl.DataFrame([(s, m, rnd.gauss(0.01, 0.05)) for s in syms for m in mos],
                        schema=["symbol", "mo", "ret"], orient="row")
    mkt = pl.DataFrame({"mo": mos, "mkt": [rnd.gauss(0.01, 0.03) for _ in mos]})
    return panel, oos, rets, mkt


def test_run_and_main_write_the_constants_block(tmp_path):
    panel, oos, rets, mkt = _synthetic()
    rep = SB.run(panel, oos, rets, mkt)
    assert set(rep["modes"]) == {"close", "balanced", "upgrade"}
    assert rep["k"] in (4, 6, 8) and rep["w"] in (0.3, 0.5, 0.7)
    assert rep["modes"]["balanced"]["dates"] > 0
    out = tmp_path / "swap.md"
    SB.write_report(rep, str(out))
    txt = out.read_text()
    for key in ("TOP_K =", "BALANCE_W =", "MODES =", "DEFAULT_MODE =", "OUTLOOK_POINTS ="):
        assert key in txt
    assert "```" in txt


def test_gate_halves_are_the_choosing_and_the_testing_half():
    panel, oos, rets, mkt = _synthetic()
    rep = SB.run(panel, oos, rets, mkt)
    n = len(rep["dates"])
    # the first date's 12-month window is short in the synthetic data, so it may drop out
    assert rep["modes"]["balanced"]["dates"] >= n - 1
    assert rep["modes"]["balanced"]["dates"] > rep["oos"]["balanced"]["dates"]
    assert rep["oos"]["balanced"]["dates"] == n - n // 2
    assert rep["first_year"] == int(rep["dates"][0][:4])
    from datetime import date as _d
    assert rep["early"] == rep["dates"][: n // 2]
    assert rep["ship"] == [m for m in ("balanced", "upgrade") if SB.passes(rep["modes"][m])]
