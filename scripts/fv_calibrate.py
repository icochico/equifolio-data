"""The fair value's calibration constants, from a scored backtest run.

    python scripts/fv_calibrate.py OUT_DIR     # an fv_backtest.py build+run dir

Prints, ready to paste into equifolio-api:
* `fair_value::UPSIDE_PERCENTILES`: upside at the 5th..95th percentile over
  the run's last eight quarter-ends;
* `rating_track_record` Valuation bands: each band's mean one-year return
  against SPY (winsorised 1/99), scored with the live clamps. Price returns
  on both sides: no filing gives SPY's dividends;
* `fair_value::value_quality_record`: the value-and-quality fifths' three-year
  return, dividends included, against the average stock, with the value table rebuilt from the
  eight quarters before each date.
Run `fv_backtest.py track-record OUT_DIR` for the verdicts' record. Needs a
run built with FV_PRICES=resellable (it reads load_resellable.pkl).
"""
import json, os, sys, bisect, math, pickle
import numpy as np, pandas as pd
D = sys.argv[1]
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import importlib.util
spec = importlib.util.spec_from_file_location("bt", os.path.join(HERE, "fv_backtest.py"))
bt = importlib.util.module_from_spec(spec); spec.loader.exec_module(bt)

uni = pd.read_json(f"{D}/universe.jsonl", lines=True, dtype={"sic": str})
out = pd.read_json(f"{D}/outputs.jsonl", lines=True)
inp = {}
with open(f"{D}/inputs.jsonl") as fh:
    for l in fh:
        r = json.loads(l); i = r["inputs"]
        inp[r["key"]] = (i.get("gross_profitability"), i.get("peer_gross_profitability") or [])
df = uni.merge(out, on="key"); df["date"] = pd.to_datetime(df.date).dt.date
df = df[(df.fair_value > 0) & (df.price > 0)].copy()
df["up"] = df.fair_value / df.price - 1
dates = sorted(df.date.unique())

def pct_in(t, x):
    if x <= t[0]: return min(0.05 * max(x - (t[0] - 1.0), 0.0), 0.05)
    if x >= t[18]: return 0.95 + 0.05 * min((x - t[18]) / max(abs(t[18]), 1.0), 1.0)
    i = bisect.bisect_right(t, x) - 1
    return 0.05 * (i + 1) + 0.05 * (x - t[i]) / (t[i + 1] - t[i])

# 1. the live table: the last eight quarter-ends
last8 = df[df.date.isin(dates[-8:])]
TABLE = list(np.percentile(last8.up, list(range(5, 100, 5))))
print(f"UPSIDE_PERCENTILES ({len(last8):,} stock-quarters, {dates[-8]}..{dates[-1]}):")
print(", ".join(f"{v:.4f}" for v in TABLE))

rets = bt.index_returns(pickle.load(open(f"{D}/load_resellable.pkl", "rb"))[7])
total = bt._resellable_returns(D)  # with dividends, under FV_RETURNS=total
def r(sym, d, m, full=False, idx=rets):
    v = bt.fwd_return(idx, sym, d, m, require_full=full); return np.nan if v is None else v

# 2. Valuation card bands: fair value alone, the live clamps; 1y vs SPY
def vscore(row):
    s = 100 * pct_in(TABLE, row.up)
    if row.verdict == "expensive": s = min(s, 59.0)
    elif row.verdict == "undervalued": s = max(s, 40.0)
    else: s = min(max(s, 20.0), 79.0)
    held = isinstance(row.quality_hold, dict) or (isinstance(row.quality_hold, str) and row.quality_hold)
    if not row.reliable or held: s = min(max(s, 40.0), 59.0)
    elif row.confidence_score < 45: s = 50 + (s - 50) / 2
    return s
df["vs"] = df.apply(vscore, axis=1)
df["band"] = pd.cut(df.vs, [-1, 20, 40, 60, 80, 101], right=False, labels=["very_poor", "poor", "neutral", "good", "excellent"])
spy = {d: r("SPY", d, 12) for d in dates}
df["x1"] = [r(s, d, 12) - spy[d] for s, d in zip(df.symbol, df.date)]
v = df.dropna(subset=["x1"]).copy()
lo, hi = v.x1.quantile([0.01, 0.99]); v["x1"] = v.x1.clip(lo, hi)
g = v.groupby("band", observed=True).x1.agg(["mean", "size"])
print(f"\nValuation bands, 1y vs SPY, {v.date.min()}..{v.date.max()}:")
for b in ["excellent", "good", "neutral", "poor", "very_poor"]:
    if b in g.index: print(f"  {b}: ({g.loc[b,'mean']:.4f}, {int(g.loc[b,'size'])})")

# 3. value-quality fifths: value table rebuilt from the eight quarters before each date
rows = []
for i, d in enumerate(dates):
    if i < 8: continue
    prior = df[df.date.isin(dates[i - 8:i])].up
    t = list(np.percentile(prior, list(range(5, 100, 5))))
    for row in df[df.date == d].itertuples():
        own, peers = inp.get(row.key, (None, []))
        peers = [p for p in peers if p is not None and math.isfinite(p)]
        if own is None or len(peers) < 3: continue
        q = sum(1 for p in peers if p <= own) / len(peers)
        sc = round((pct_in(t, row.up) + q) / 2 * 100)
        fifth = 1 if sc <= 20 else 2 if sc <= 40 else 3 if sc <= 60 else 4 if sc <= 80 else 5
        rows.append((d, row.symbol, fifth))
vq = pd.DataFrame(rows, columns=["date", "symbol", "fifth"])
vq["r"] = [r(s, d, 36, True, total) for s, d in zip(vq.symbol, vq.date)]
vq = vq.dropna(subset=["r"])
lo, hi = vq.r.quantile([0.01, 0.99]); vq["r"] = vq.r.clip(lo, hi)
vq["rel"] = vq.r - vq.groupby("date").r.transform("mean")
vq["beat"] = vq.r > vq.groupby("date").r.transform("median")
rel = vq.groupby(["date", "fifth"]).rel.mean().unstack().mean()
beat = vq.groupby(["date", "fifth"]).beat.mean().unstack().mean()
n = vq.fifth.value_counts()
print(f"\nvalue-quality fifths, 3y vs average, {vq.date.min()}..{vq.date.max()}:")
for f in range(1, 6):
    print(f"  {f} => ({rel[f]*100:.1f}, {beat[f]:.3f}, {int(n[f]):_}),")
