# Tax-swap backtest

Sold stocks: in-universe names in the bottom 30% of 6-month return. Candidates: same 3-digit SIC, 0.33-3x market cap, volatility within 30%. Outcome: candidate y_ret6 (6-month excess return). Differences are against `close` (the most similar candidate), in percentage points per date, averaged over dates.

Dates used (22, y_ret6 known and oos Quality present): 2021-03-31 to 2026-06-30. k and w were chosen on the earlier 11 dates (the choosing half, in-sample for k and w); the later 11 dates (2023-12-31 to 2026-06-30) are the testing half.

## Grid on the choosing half (one run) (balanced minus close)

| k | w | mean pp | t |
|---|---|---|---|
| 4 | 0.3 | +1.14 | 1.87 |
| 4 | 0.5 | +1.03 | 2.38 |
| 4 | 0.7 | +0.61 | 1.97 |
| 6 | 0.3 | +1.09 | 1.34 |
| 6 | 0.5 | +1.09 | 1.74 |
| 6 | 0.7 | +0.62 | 1.86 |
| 8 | 0.3 | +1.19 | 1.39 |
| 8 | 0.5 | +1.03 | 1.46 |
| 8 | 0.7 | +0.57 | 1.67 |

Chosen: k = 8, w = 0.3.

## The gate, one run: all dates at the chosen k and w (pp over close)

Halves are the choosing half / the testing half.

| mode | mean | median | t | dates won | halves | by year |
|---|---|---|---|---|---|---|
| balanced | +1.19 | +0.83 | 1.88 | 14/22 | +1.19 / +1.20 | 2021: +2.7, 2022: +1.4, 2023: -0.4, 2024: +3.6, 2025: -0.5, 2026: -0.5 |
| upgrade | +1.30 | +0.87 | 1.93 | 16/22 | +1.54 / +1.06 | 2021: +3.2, 2022: +1.8, 2023: -0.6, 2024: +3.5, 2025: -0.7, 2026: -0.2 |

Gate: mean > 0, t >= 1, both halves > 0. Passing: ['balanced', 'upgrade'].

## Out of sample: testing half alone (pp over close)

| mode | mean | t | dates won |
|---|---|---|---|
| balanced | +1.20 | 1.22 | 7/11 |
| upgrade | +1.06 | 0.97 | 8/11 |

By year (balanced, testing half): 2023: +1.6, 2024: +3.6, 2025: -0.5, 2026: -0.5.

Read the by-year figures for where the edge sat: it was strongest in 2023-24 and near zero or slightly negative in 2025-26. The choosing half is in-sample for k and w.

## Run-to-run variance

The tables above are one run. Six runs of the same command on the same panel chose (k, w) = 4/0.5, 8/0.3, 6/0.3, 6/0.5, 4/0.5, 8/0.3: k of 4, 6 or 8 (two each) and w of 0.3 or 0.5 (three each). Balanced's mean over all 22 dates ranged +1.05 to +1.24 pp (t 1.9 to 3.4) and its later-half mean +0.9 to +1.4 pp. Balanced and upgrade passed the gate in all six runs. The 2025-26 edge was near zero or slightly negative in every run.

Cause: the month-end price in `prices.py` (`argMin(px, dist)` over ftd rows) picks a different row between loads when two rows are equally close to month end, which changes about 3% of ftd prices and so the returns, similarities and picks. It is a pre-existing upstream bug and is not fixed here.

Ruling: because the input varies, the shipped constants come from all six runs rather than one draw: k = 6 (the middle of the chosen values), w = 0.5 (chosen in three of six runs, tied with 0.3; the tie is broken toward the more conservative weight, which keeps more weight on similarity, given the fading 2025-26 edge), both modes ship, balanced is the default, and the outlook line reads "about 1 point" since the range does not support a decimal.

## Limits

1. Production similarity uses daily IEX returns (the findata risk profile); this backtest uses monthly returns, so it approximates the shipped score.
2. The dates are roughly quarterly and the target is a 6-month forward return, so adjacent windows overlap and the per-date t statistics are overstated.
3. With 22 dates (11 per half), a t between about 1.2 and 1.9 is weak evidence.
4. Upgrade passes on the full period, but its out-of-sample (later-half) t is below 1: 0.97 in the committed run (balanced 1.22).
5. The constants block below is pinned by ruling across six runs, so it differs from what `write_report` prints for any one run.

## Constants

```python
TOP_K = 6
BALANCE_W = 0.5
MODES = ["balanced", "upgrade"]
DEFAULT_MODE = "balanced"
OUTLOOK_POINTS = 1
FIRST_YEAR = 2021
```
