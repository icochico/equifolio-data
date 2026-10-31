"""The resellable monthly price series behind the ratings (spec §12)."""
import math
from datetime import date

import polars as pl
import pytest

from src.transform.ratings import prices as P


def frame(rows, schema=None):
    schema = schema or {"symbol": pl.Utf8, "mo": pl.Date, "px": pl.Float64}
    return pl.DataFrame(rows, schema=schema, orient="row")


MO = [date(2026, 1, 31), date(2026, 2, 28), date(2026, 3, 31), date(2026, 4, 30)]


def test_iex_wins_then_fails_to_deliver_then_the_13f_mark():
    iex = frame([("A", MO[0], 10.0)])
    ftd = frame([("A", MO[0], 9.0), ("B", MO[0], 20.0)])
    marks = frame([("A", MO[0], 8.0), ("B", MO[0], 19.0), ("C", MO[0], 30.0)])
    out = {(r["symbol"]): (r["px"], r["src"]) for r in P.combine(iex, ftd, marks).iter_rows(named=True)}
    assert out == {"A": (10.0, "iex"), "B": (20.0, "ftd"), "C": (30.0, "13f")}


def _shares(rows):
    return frame(rows, {"symbol": pl.Utf8, "dt": pl.Date, "shares": pl.Float64})


def _actions(rows=()):
    return frame(list(rows), {"symbol": pl.Utf8, "dt": pl.Date, "ratio": pl.Float64})


def test_a_split_confirmed_by_the_share_count_is_taken_out_of_returns():
    # 4:1 in March: the price falls to a quarter, and the next filing has 4x the shares.
    m = frame([("A", MO[0], 100.0), ("A", MO[1], 104.0), ("A", MO[2], 26.0), ("A", MO[3], 27.0)])
    sh = _shares([("A", date(2025, 12, 31), 1e8), ("A", date(2026, 3, 31), 4e8)])
    r = P.split_returns(m, sh, _actions()).sort("mo")
    assert r["ret"][2] == pytest.approx(0.0, abs=1e-9)        # 26 * 4 = 104: no move
    assert r["split"][2] == pytest.approx(4.0)


def test_corporate_actions_confirm_a_split_too():
    m = frame([("A", MO[0], 100.0), ("A", MO[1], 50.0)])
    r = P.split_returns(m, _shares([]), _actions([("A", date(2026, 2, 10), 2.0)])).sort("mo")
    assert r["ret"][1] == pytest.approx(0.0, abs=1e-9)


def test_an_unconfirmed_halving_is_a_real_fall():
    m = frame([("A", MO[0], 100.0), ("A", MO[1], 50.0)])
    sh = _shares([("A", date(2025, 12, 31), 1e8), ("A", date(2026, 3, 31), 1e8)])
    r = P.split_returns(m, sh, _actions()).sort("mo")
    assert r["ret"][1] == pytest.approx(-0.6931, abs=1e-3)
    assert r["split"][1] == 1.0


def test_price_at_takes_the_latest_month_end_not_too_old():
    m = frame([("A", MO[0], 10.0), ("A", MO[1], 11.0), ("B", MO[0], 5.0)])
    got = {r["symbol"]: r["px"] for r in P.price_at(m, date(2026, 3, 20)).iter_rows(named=True)}
    assert got == {"A": 11.0}                                   # B's January close is too old


def test_return_and_volatility_against_the_median_company():
    rows = []
    for i in range(13):
        mo = date(2025 + (i + 3) // 12, (i + 3) % 12 + 1, 1)
        rows += [("A", mo, 10.0 * 1.02 ** i), ("B", mo, 10.0), ("C", mo, 10.0 * 1.01 ** i)]
    m = frame(rows).with_columns(pl.col("mo").dt.month_end())
    r = P.split_returns(m, _shares([]), _actions())
    f = {x["symbol"]: x for x in P.price_features(r, date(2026, 4, 30)).iter_rows(named=True)}
    # the median company returns 1% a month; A 2%, so A beats it by ~12 x 0.99%
    assert f["A"]["exret_1y"] == pytest.approx(12 * (0.0198 - 0.00995), rel=0.02)
    assert f["A"]["sigma_1y"] == pytest.approx(0.0, abs=1e-9)
    assert f["B"]["exret_1y"] < 0


def test_too_few_months_gives_no_return_features():
    m = frame([("A", MO[0], 10.0), ("A", MO[1], 11.0)])
    r = P.split_returns(m, _shares([]), _actions())
    assert P.price_features(r, date(2026, 3, 1)).filter(pl.col("symbol") == "A").is_empty()


def test_a_split_sized_move_after_the_last_share_count_is_pending_not_a_crash():
    # APH, Sep 2026: a 2:1 split no filing has shown yet. Neither confirmed nor
    # refuted, so the month's return is left out until the next 10-Q says which.
    m = frame([("A", MO[0], 160.0), ("A", MO[1], 162.0), ("A", MO[2], 82.0)])
    sh = _shares([("A", date(2025, 12, 31), 1e8)])
    r = P.split_returns(m, sh, _actions()).sort("mo")
    assert r["ret"][2] is None and r["pending"][2] is True
    assert r["prev_px"][2] == pytest.approx(162.0)


def _jumps(rows=()):
    return frame(list(rows), {"symbol": pl.Utf8, "dt": pl.Date, "ratio": pl.Float64})


def _iex_months(rows=()):
    return frame(list(rows), {"symbol": pl.Utf8, "mo": pl.Date})


def test_a_one_day_jump_on_iex_confirms_a_split_no_filing_has_shown():
    # APH: 160.08 -> 84.31 over September, a 2:1 split on one day plus a month's drift.
    m = frame([("A", MO[0], 160.0), ("A", MO[1], 160.08), ("A", MO[2], 84.31)])
    sh = _shares([("A", date(2025, 12, 31), 1e8)])
    r = P.split_returns(m, sh, _actions(), jumps=_jumps([("A", date(2026, 3, 10), 2.0)]),
                        iex_months=_iex_months([("A", MO[2])])).sort("mo")
    assert r["split"][2] == pytest.approx(2.0) and r["pending"][2] is False
    assert r["ret"][2] == pytest.approx(math.log(84.31 * 2 / 160.08), rel=1e-9)


def test_a_month_iex_traded_without_a_jump_is_a_real_move():
    m = frame([("A", MO[0], 160.0), ("A", MO[1], 160.0), ("A", MO[2], 84.0)])
    sh = _shares([("A", date(2025, 12, 31), 1e8)])
    r = P.split_returns(m, sh, _actions(), jumps=_jumps(), iex_months=_iex_months([("A", MO[2])])).sort("mo")
    assert r["pending"][2] is False and r["ret"][2] == pytest.approx(math.log(84.0 / 160.0))


def _month_ends(n, y=2025, m=1):
    """n consecutive month ends from (y, m)."""
    out = []
    for i in range(n):
        k = m - 1 + i + 1                     # the month after, zero-based from y
        first_next = date(y + k // 12, k % 12 + 1, 1)
        out.append(date.fromordinal(first_next.toordinal() - 1))
    return out


def _series(sym, mos, pxs):
    return [(sym, mo, px) for mo, px in zip(mos, pxs)]


def test_momentum_is_the_six_month_excess_return_per_unit_of_volatility():
    mos = _month_ends(14)
    a = [10.0 * 1.02 ** i for i in range(13)] + [10.0 * 1.02 ** 12 * 0.9]
    b = [10.0] * 14
    c = [10.0 * 1.01 ** i for i in range(14)]
    m = frame(_series("A", mos, a) + _series("B", mos, b) + _series("C", mos, c))
    r = P.split_returns(m, _shares([]), _actions())
    f = {x["symbol"]: x for x in P.momentum_features(r, mos[-1]).iter_rows(named=True)}
    edge = math.log(1.02) - math.log(1.01)          # A over the median company, a month
    # six months, the latest included: the median's last month is 0 (B), A fell 10%
    assert f["A"]["ret_6m"] == pytest.approx(5 * edge + math.log(0.9), rel=1e-6)
    year = [math.log(1.02)] * 11 + [math.log(0.9)]  # A's twelve latest returns
    mean = sum(year) / 12
    sigma = math.sqrt(sum((x - mean) ** 2 for x in year) / 11) * math.sqrt(12)
    assert f["A"]["sigma_12m"] == pytest.approx(sigma, rel=1e-9)
    assert f["A"]["ret6_risk_adj"] == pytest.approx(f["A"]["ret_6m"] / sigma, rel=1e-9)
    assert f["B"]["ret6_risk_adj"] is None            # no volatility, no ratio


def test_momentum_needs_eight_months_of_returns_in_the_year():
    mos = _month_ends(14)
    m = frame(_series("A", mos[-8:], [10.0 + i for i in range(8)])
              + _series("B", mos, [10.0 + (i % 2) for i in range(14)])
              + _series("C", mos, [10.0] * 14))
    r = P.split_returns(m, _shares([]), _actions())
    f = {x["symbol"]: x for x in P.momentum_features(r, mos[-1]).iter_rows(named=True)}
    assert f.get("A", {}).get("ret6_risk_adj") is None   # 7 returns
    assert f["B"]["ret6_risk_adj"] is not None


def test_a_confirmed_split_is_not_a_fall():
    mos = _month_ends(14)
    px = [100.0 + i for i in range(10)] + [54.0, 55.0, 56.0, 57.0]  # a 2:1 split, confirmed by a filing
    m = frame(_series("A", mos, px) + _series("B", mos, [10.0] * 14))
    r = P.split_returns(m, _shares([]), _actions([("A", mos[9] + (mos[10] - mos[9]) / 2, 2.0)]))
    f = {x["symbol"]: x for x in P.momentum_features(r, mos[-1]).iter_rows(named=True)}
    assert f["A"]["ret_6m"] > 0                        # not -69%
