"""The backtest hands the model trailing operating income, as the live assembly does."""
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("fvb_oi", Path("scripts/fv_backtest.py"))
fvb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fvb)


def test_fundamentals_carry_trailing_operating_income(monkeypatch):
    flows = {"revenue": 1000.0, "operating_income": 180.0, "depreciation_amortization": 20.0}
    monkeypatch.setattr(fvb, "ttm", lambda series, s, f, d: flows.get(f))
    monkeypatch.setattr(fvb, "ttm_prior", lambda series, s, f, d: None)
    monkeypatch.setattr(fvb, "latest", lambda series, s, f, d: (100.0, "2024-03-31") if f == "shares_diluted" else (None, None))
    fu = fvb.fundamentals_at({}, "X", None)
    assert fu["oi"] == 180.0
    assert fu["ebitda"] == 200.0
