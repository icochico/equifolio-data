# Tax-swap backtest

Sold stocks: in-universe names in the bottom 30% of 6-month return. Candidates: same 3-digit SIC, 0.33-3x market cap, volatility within 30%. Outcome: candidate y_ret6 (6-month excess return). Differences are against `close` (the most similar candidate), in percentage points per date, averaged over dates.

Dates used (22, y_ret6 known and oos Quality present): 2021-03-31 to 2026-06-30.
k and w were chosen on the earlier 11 dates; the table is the later 11 dates (2023-12-31 to 2026-06-30).

## Grid on the earlier dates (balanced minus close)

| k | w | mean pp | t |
|---|---|---|---|
| 4 | 0.3 | +1.21 | 2.01 |
| 4 | 0.5 | +1.18 | 2.34 |
| 4 | 0.7 | +0.89 | 2.35 |
| 6 | 0.3 | +1.00 | 1.25 |
| 6 | 0.5 | +1.12 | 1.92 |
| 6 | 0.7 | +0.84 | 2.21 |
| 8 | 0.3 | +1.09 | 1.19 |
| 8 | 0.5 | +1.21 | 1.80 |
| 8 | 0.7 | +1.00 | 2.67 |

Chosen: k = 4, w = 0.3.

## Later dates, difference from close (percentage points)

| mode | mean | median | t | dates won | halves (first / second) | by year |
|---|---|---|---|---|---|---|
| balanced | +1.00 | +0.52 | 1.55 | 7/11 | +2.45 / -0.22 | 2023: +2.7, 2024: +2.4, 2025: -0.2, 2026: -0.3 |
| upgrade | +0.91 | +0.28 | 1.41 | 7/11 | +2.25 / -0.21 | 2023: +1.9, 2024: +2.3, 2025: -0.3, 2026: -0.1 |

Gate: mean > 0, t >= 1, both halves > 0.

## Constants

```python
TOP_K = 4
BALANCE_W = 0.3
MODES = []
DEFAULT_MODE = "close"
OUTLOOK_POINTS = 1.0
```
