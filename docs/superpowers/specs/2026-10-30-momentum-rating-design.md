# Momentum rating — design

Status: approved direction (user, 2026-10-30: "go ahead and start with your plan to
improve Momentum"). Calls marked **(call)** were made without the user and are
listed for review.

## Why

The Investment Profile pentagon on the Overview has five corners. Four are the
rating cards' scores (Value, Growth, Quality, Health), fitted and tested out of
sample here. The fifth, Momentum, is `score_momentum` in equifolio-api
(`src/services/investment_profile.rs`): the raw trailing six-month return,
including the latest month, put through a fixed curve (`50 + 50·r/(|r|+50)`),
read from Yahoo daily closes. It ranks nothing against anything, it was never
tested against what happened next, and it reads a vendor price on a customer
page.

The goal: Momentum becomes a sixth rating computed by `compute:ratings`,
fitted by `scripts/ratings_fit.py`, served on `/v1/ratings/{symbol}` as
`ratings.momentum`, and the pentagon reads it.

## Goals

- A 0–100 Momentum score whose higher values have, out of sample, been
  followed by higher returns against the median company.
- Beat the current six-month return on the same rows, out of sample, by the
  same per-date rank correlation the Growth and Quality gates use.
- Only resellable prices (ratings spec §12): the monthly series in
  `transform/ratings/prices.py` (IEX HIST, else SEC fails-to-deliver, else the
  13F mark), split-free.
- Each input explained as a factor, like every other card.

## Non-goals

- A trading signal. Momentum describes the trend; it is not a recommendation.
- Daily updating. The series is month-end closes, so the score moves when a
  month closes **(call)**: a 12-month signal skipping the latest month barely
  moves within a month, and a daily score needs a daily resellable price
  history, which exists only from October 2025 (IEX).
- The AI review does not review Momentum (unchanged).

## Anti-goals

- Never reward trading volume naively. High-volume winners reverse sooner
  (Lee & Swaminathan 2000).
- Never quietly read `eod_bars` (Yahoo, internal only) for a customer-facing score.

## Licensing ruling **(call)**

| Source | Licence | Usable here |
|---|---|---|
| `eod_bars` | Yahoo, internal only | No |
| `price_analytics` (incl. its `momentum`) | computed from `eod_bars` | No |
| `eod_bars_iex` | IEX HIST terms: redistribution with attribution | Yes, credited; from 2025-10-14 only |
| `fails_to_deliver` prices | SEC, public domain | Yes; 2004 onward |
| `price_marks` (13F, N-PORT) | derived from filings | Yes |
| `options_sentiment` | Cboe, internal only | No |

The rating reads only the monthly series the other ratings read, which is
built from the three resellable sources in that order and carries IEX's
attribution (`prices.ATTRIBUTION`).

**Volume is excluded, for data reasons first.** No resellable volume history
reaches back more than a year: fails-to-deliver and 13F marks carry no volume,
and IEX's volume is one venue's (2–3% of the consolidated tape) from October
2025 only. A one-year history cannot be tested out of sample at a six-month
horizon. **Options volume is excluded** (Cboe and Yahoo, internal only, and a
days-long horizon). Both can return as display-only context lines later.

## Inputs (candidates)

All are computed from the split-free monthly log returns (`prices.split_returns`),
in excess of the median company's return each month (`prices.market_returns`),
as of the latest month end on or before the date:

| Key | Definition | Expected sign |
|---|---|---|
| `mom_12_1` | Sum of the excess monthly log returns from 12 months back to 1 month back: the latest month is skipped (short-term reversal). At least 8 of the 11 returns are needed. | + |
| `mom_risk_adj` | `mom_12_1 / sigma_1y`, where `sigma_1y` is the annualised volatility of the monthly returns over the year | + |
| `high_dist` | Log distance of the latest close below the highest month-end close of the past 12 months (≤ 0), on the split-free index | + (nearer the high is better) |

The cross-sectional percentile is the model's link (`link: rank`): the score is
the company's percentile, among the universe on that date, of the fitted
combination. Each input is clipped to bounds in `ratings.yaml` (`lo`/`hi`), as
every rating's are, so no single month's extremes dominate.

`high_dist` uses month-end closes, not daily highs **(call)**: daily highs exist
only in the internal bars. It is the 52-week-high effect (George & Hwang 2004)
measured on what may be resold.

Baseline, for the gate only: `ret_6m`, the sum of the six latest monthly excess
log returns including the latest month. It ranks companies like today's
`score_momentum`, whose curve is monotone.

## Target

`y_ret6`: the company's split-free log return over the next six months minus
the median company's, clipped at the 1st and 99th percentiles of the date
**(call)**: six months is the horizon at which the 12-1 effect is strongest and
least prone to reversal. The report also shows 12 months.

## Fit and gate

`scripts/ratings_fit.py`, unchanged in method:
- quarter ends from 2017-09-30;
- walk-forward by year, first test year 2019;
- training only on dates whose six-month window has closed;
- ridge with sign constraints (an input that fits the wrong way is dropped).

The gate: the model's per-date Spearman IC with `y_ret6` beats `ret_6m`'s on
the same rows, and the excellent band's mean `y_ret6` beats the very poor
band's.

An input survives if the sign-constrained fit keeps it with a non-zero
coefficient. The report also gives each input's IC alone, which says what each
carries.

**History is short (call).** The fit panel starts in 2017, like the other
ratings. That includes the 2020 rebound and the 2023 reversal, but not the
2009 momentum crash. A longer monthly-only panel from 2006 (fails-to-deliver
reach back to 2004) is a follow-up if the 2017+ result is marginal.

## Universe and serving

- The rated universe is the ratings universe (`in_universe`), lenders and
  insurers included: price momentum means the same for a bank.
- Not rated when `mom_12_1` is missing, with the reason "Under nine months of
  resellable prices" **(call)**: imputing a trend at its sector's median would
  invent one.
- `rows_for` writes a `momentum` row like the others: score, prediction,
  model_version and factors, each factor's `value` raw, `pct` null, and
  `impact` signed.

## Result (2026-10-30)

Of the candidates, only a risk-adjusted **six-month** return beat the plain
six-month return out of sample. The 12-1 month return, its risk adjustment
and the distance below the year's high did not, alone or combined
(`docs/ratings/momentum-fit-report.md`).

The shipped model is a single input:
- `ret6_risk_adj`: the six-month return against the median company, divided
  by the annualised volatility of the year's monthly returns, at least eight
  of them;
- ranked in the universe (`link: rank`);
- model_version 8.

Out of sample, 2019–2026, its IC is 0.061 (t 3.29) against 0.053 (t 3.08),
and it beats the baseline on 20 of 29 dates. Mean next-six-month excess
return runs from −5.4% (Very Poor) to +0.4% (Excellent). 71% of the universe
is rated; the rest are "Under nine months of resellable prices".

## What the API should read (later step, equifolio-api)

- **Transport:** `services::findata::fetch_ratings` already deserialises
  `ratings` as a map, so `ratings.momentum` (a `FindataRating`) arrives with no
  change to the transport.
- **The corner:** in `investment_profile`, the Momentum corner becomes
  `ratings["momentum"].score` (0–100), replacing
  `score_momentum(trailing_return_pct(closes))`.
  - Absent or not rated (`score` null with `not_rated_reason`): the corner shows
    "—", and the reason can be its tooltip.
  - Drop the handler's Yahoo `recent` closes read and `momentum_return_pct`,
    with `trailing_return_pct`, `score_momentum`, `MOMENTUM_*` and their tests.
  - The corner keeps its label "Momentum" and the caption "market data, not
    reviewed".
- **The words:** the row's `factors` hold `ret6_risk_adj` (unit `x`, impact
  signed), then two context entries, impact 0:
  - `ret_6m` (unit `frac`, log return against the median company: show
    `exp(v) − 1` as a percent);
  - `sigma_12m` (unit `frac`, annualised).

  Suggested sentence: "Up 18% over six months against the median company, on
  32% annual swings", or "Down …". The score band is the corner's label.
- **Attribution:** the score is built from IEX HIST, SEC fails-to-deliver and
  13F prices, so the profile carries the ratings' price attribution
  (`prices.ATTRIBUTION`), as the rating cards do.
- **Cadence:** the score changes when a month closes, not daily.

## Left to the builder

The ridge lambda (chosen by the fit), the anchors (none: the rank link), and
the order of factors in the text.
