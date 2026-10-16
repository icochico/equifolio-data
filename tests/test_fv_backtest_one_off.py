"""The harness's copy of the app's one-off rule (fair_value::detect_one_off)."""
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("fvb_oneoff", Path("scripts/fv_backtest.py"))
fvb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fvb)


def _patch(monkeypatch, now, prior):
    monkeypatch.setattr(fvb, "ttm", lambda series, s, f, d: now.get(f))
    monkeypatch.setattr(fvb, "ttm_prior", lambda series, s, f, d: prior.get(f))


def test_a_prior_years_one_off_loss_does_not_make_this_years_income_a_gain(monkeypatch):
    # Arm: $387M of mostly interest income against a year with a $141M loss.
    _patch(monkeypatch, {"pretax_income": 1264.0, "operating_income": 877.0, "interest_expense": 0.0},
           {"pretax_income": 559.0, "operating_income": 700.0, "interest_expense": 0.0})
    assert fvb.one_off({}, "ARM", None, 5156.0, 0.2) is None


def test_teradatas_settlement_is_measured_from_zero(monkeypatch):
    _patch(monkeypatch, {"pretax_income": 591.0, "operating_income": 127.0, "interest_expense": 25.0},
           {"pretax_income": 148.0, "operating_income": 185.0, "interest_expense": 27.0})
    after_tax, _ = fvb.one_off({}, "TDC", None, 1691.0, 0.225)
    assert abs(after_tax - 489.0 * 0.775) < 1e-9
