# Momentum rating Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** A fitted, out-of-sample-tested Momentum rating, computed by `compute:ratings` and served as `ratings.momentum`.

**Architecture:** The momentum inputs come from the resellable monthly series in `transform/ratings/prices.py`. They are joined into `features_at`, and a `momentum` rating (ridge, `link: rank`) is added to `ratings.yaml`. A six-month forward excess return becomes the fit target in `targets.py`, and `ratings_fit.py` gains a `momentum` entry.

**Tech Stack:** Python, polars, ClickHouse, pytest.

**Spec:** `docs/superpowers/specs/2026-10-30-momentum-rating-design.md`

## Global Constraints

- No vendor price is read: only `prices.load_monthly` (IEX, then fails-to-deliver, then 13F marks).
- `eod_bars` is never read. `materialize_price_analytics` is never run with `symbols=`.
- The scheduler container is not restarted, and no full materialize is started.
- Refitting must not change the other ratings' coefficients: momentum is fitted alone (`RATINGS_FIT_SPEC`) and only its block is installed.

## Review Focus

- A symbol with a pending, unconfirmed split month: its return is null, so `mom_12_1` counts one fewer month and stays finite.
- A gap in the monthly series (no price for a month): returns spanning more than about 35 days are excluded from the excess sum, as `market_returns` does.
- A newly listed company with under 9 months: not rated, with the reason given.
- `high_dist` on the split-free index, never on raw closes: a 2:1 split must not read as 50% below the high.
- Live `as_of` mid-month: the latest month end is used, never a partial month.

---

### Task 1: momentum features in prices.py

**Files:** Modify `src/transform/ratings/prices.py`. Test `tests/test_ratings_prices.py`.

**Produces:** `momentum_features(rets, as_of, mkt=None) -> DataFrame[symbol, mom_12_1, mom_risk_adj, high_dist, ret_6m]`.

- [ ] Tests:
  - `test_momentum_skips_the_latest_month_and_beats_the_median`
  - `test_momentum_needs_eight_of_the_eleven_months`
  - `test_high_dist_is_measured_on_the_split_free_index`
  - `test_ret_6m_includes_the_latest_month`
- [ ] Run them and see them fail (AttributeError).
- [ ] Implement. Anchor = the latest month end ≤ `as_of` per symbol, within 45 days.
  - `mom_12_1` = sum of excess `ret` for months in (anchor − 12 months, anchor − 1 month]; null if fewer than 8.
  - `ret_6m` = sum over (anchor − 6 months, anchor].
  - `sigma_1y` = std of the 12 latest rets × √12; `mom_risk_adj` = `mom_12_1 / sigma_1y` when sigma > 0.
  - `high_dist` = idx(anchor) − max idx over (anchor − 12 months, anchor], where idx = cumsum of split-free rets.
- [ ] Run the tests (pass), then commit.

### Task 2: features_at carries them

**Files:** `src/transform/ratings/features.py`; `tests/test_ratings_features.py`.

- [ ] Test `test_features_carry_momentum_inputs`: a Store with 14 months of prices for A gives finite `mom_12_1`, `high_dist` and `ret_6m`.
- [ ] Implement: join `P.momentum_features(rets, as_of, mkt)` in `features_at`. Pass, then commit.

### Task 3: forward excess return target

**Files:** `src/transform/ratings/targets.py`; `tests/test_ratings_targets.py`.

**Produces:** `forward_excess(store, as_of, months, universe_syms) -> DataFrame[symbol, y_retN]`.

- [ ] Test `test_forward_excess_is_against_the_median_company_over_n_months`.
- [ ] Implement: idx at the anchor month end and at anchor + N months (each within 45 days), minus the universe median of the same, clipped at the 1st/99th percentiles.
- [ ] Pass, then commit.

### Task 4: the fit knows momentum

**Files:** `scripts/ratings_fit.py`; `tests/test_ratings_fit.py`.

- [ ] Test `test_momentum_is_fitted_on_six_month_returns_against_ret_6m`: `TARGET["momentum"] == ("y_ret6", 184, 2019)` and `BASELINES["momentum"] == [("ret_6m", 1)]`.
- [ ] Implement:
  - `build` joins `forward_excess(…, 6)` as `y_ret6` and `forward_excess(…, 12)` as `y_ret12`;
  - add the `relabel-momentum OUT` command, which adds the momentum targets to an existing panel.
- [ ] Commit.

### Task 5: the rating in ratings.yaml and run.py

**Files:** `metrics/config/ratings.yaml`; `src/transform/ratings/run.py`; tests `tests/test_ratings_run.py` and `tests/test_ratings_model.py`.

- [ ] Tests:
  - `test_spec_file_loads_and_serves_four_ratings` (updated);
  - `test_momentum_without_a_year_of_prices_is_not_rated`.
- [ ] Implement:
  - in `ratings.yaml`, the `momentum` block: `link: rank`, `orientation: 1`, `min_coverage: 0.6`, `exclude_lenders: false`. Inputs with `lo`/`hi`, `sign: 1`, `unit: frac` (`mom_risk_adj` is `x`):
    - `mom_12_1` (−2, 2);
    - `mom_risk_adj` (−5, 5);
    - `high_dist` (−3, 0).
  - in `run.rows_for`, when the served rating is momentum and `mom_12_1` is null, write a None score with `NOT_RATED_SHORT_HISTORY`.
- [ ] Pass, then commit.

### Task 6: fit, gate, install

- [ ] Build the panel offline. ClickHouse is read through `docker exec … clickhouse-client` by a local shim that is not committed, so no credentials leave the container.
- [ ] Fit `momentum` alone (`RATINGS_FIT_SPEC` holding only momentum).
- [ ] If the gate passes, merge the fitted momentum block into `ratings.yaml`, bump `model_version`, and write `docs/ratings/momentum-fit-report.md` with the report and the single-input ICs. If it fails, record that in the report and leave `ratings.yaml` with an unfitted block that `run` skips.
- [ ] Run `pytest tests/test_ratings_*.py`, then commit.
