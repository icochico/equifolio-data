# Momentum fit, model_version 8 (2026-10-30)

Spec: `docs/superpowers/specs/2026-10-30-momentum-rating-design.md`. The panel
holds quarter ends from 2017-09-30 to 2026-09-30, one point-in-time row per
company, built with `scripts/ratings_fit.py build`. It is fitted with
`RATINGS_FIT_SPEC` holding only the momentum block, so the other ratings'
coefficients are untouched.

The prices are the resellable monthly series only: IEX HIST, then SEC
fails-to-deliver, then 13F marks. The target is the next six months' log
return against the median universe company. The evaluation is walk-forward
by year, out of sample, with test years 2019–2026 (29 dates). IC is the mean
per-date Spearman correlation.

## Each input alone, in sample (all 35 dates, universe rows)

| Input | IC, 6 months | t | IC, 12 months | t |
|---|---|---|---|---|
| `ret_6m`: six-month excess return (the old corner's ranking) | +0.048 | 3.21 | +0.022 | 1.04 |
| `mom_12_1`: 12-1 month excess return | +0.033 | 1.58 | +0.012 | 0.55 |
| `mom_risk_adj`: `mom_12_1` / volatility | +0.045 | 2.02 | +0.023 | 1.02 |
| `high_dist`: below the 12-month high | +0.055 | 2.21 | +0.039 | 1.35 |
| `ret6_risk_adj`: `ret_6m` / volatility | +0.055 | 3.46 | | |

The 12-1 return's worst date was 2020-09-30 (IC −0.37): the November 2020
rotation reversed the year's winners. The skipped month did not help in this
universe of month-end closes.

## Walk-forward candidates, out of sample (gate: beat `ret_6m` on the same rows, and Excellent beats Very Poor)

| Model | IC | t | `ret_6m` on its rows | Gate |
|---|---|---|---|---|
| `mom_12_1` + `mom_risk_adj` + `high_dist` | 0.042 | 1.52 | 0.052 | FAIL (`mom_12_1` dropped: wrong sign in a fold) |
| `mom_12_1` | 0.015 | 0.54 | 0.052 | FAIL |
| `mom_risk_adj` | 0.054 | 2.03 | 0.052 | PASS, but weaker t than the baseline |
| `high_dist` | 0.029 | 0.85 | 0.052 | FAIL |
| `ret_6m` + `high_dist` | 0.047 | 1.91 | 0.052 | FAIL |
| `ret6_risk_adj` + `high_dist` | 0.054 | 2.12 | 0.052 | PASS, weaker |
| `ret_6m` + `ret6_risk_adj` | 0.061 | 3.24 | 0.055 | PASS (`ret_6m` coefficient 0) |
| **`ret6_risk_adj`** (shipped) | **0.061** | **3.29** | **0.053** | **PASS** |

## The shipped model

- **Input:** `ret6_risk_adj`, the six-month return against the median company divided by the annualised volatility of the year's monthly returns.
- **Link:** rank, so the score is the company's percentile in the universe.
- **Against the baseline, date by date:** the model beats `ret_6m` on 20 of 29 dates, with a mean IC difference of +0.0073 (t 2.32).
- **12 months:** 0.037 against 0.032; it beats `ret_6m` on 17 of 27 dates (t 1.60).
- **By size:** at $2bn and up, 0.060 against 0.054; under $2bn, 0.045 against 0.042.
- **Bands:** the mean next-six-month excess return, out of sample.

| Band | n | Mean | Median |
|---|---|---|---|
| Excellent | 17,622 | +0.4% | +1.8% |
| Good | 17,607 | −0.1% | +1.1% |
| Neutral | 17,596 | −0.8% | +0.9% |
| Poor | 17,602 | −2.8% | −0.7% |
| Very poor | 17,590 | −5.4% | −2.5% |

**Coverage.** On 2026-09-30, 4,468 of the 6,277 universe companies (71%) had
the eight monthly returns a reading needs. The rest are not rated ("Under nine
months of resellable prices"); the old corner rated them from Yahoo closes.

**Not tested.** Trading volume: no resellable volume history before October
2025. Options volume: internal-only sources.

**Known limits:**
- One window, 2017–2026, with no 2009-style momentum crash in it.
- Month-end closes only, so the score moves monthly.
- Survivorship: a delisted company's last prints end its series.
