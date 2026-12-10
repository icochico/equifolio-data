"""The harness's copy of the app's convertible netting (equifolio-api
`net_of_convertibles`)."""
import importlib.util
from datetime import date
from pathlib import Path

spec = importlib.util.spec_from_file_location("fvb_conv", Path("scripts/fv_backtest.py"))
fvb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fvb)

FY24, FY23 = date(2024, 12, 31), date(2023, 12, 31)
AT = date(2025, 3, 31)


def _series(conv_end=FY24, basic=656_996_000.0, conv=61_728_000.0):
    known = date(2025, 2, 19)
    out = {("AAL", "annual", "shares_diluted"): [(FY24, 721_300_000.0, known)],
           ("AAL", "annual", "shares_convertible"): [(conv_end, conv, known)]}
    if basic is not None:
        out[("AAL", "annual", "shares_basic")] = [(FY24, basic, known)]
    return out


def test_the_notes_shares_come_out_of_the_diluted_count():
    # American Airlines' 2024 10-K: 61.7M of 721.3M diluted shares were notes.
    got = fvb.convertible_share(_series(), "AAL", AT, 721_300_000.0, FY24)
    assert abs(got - 61_728_000 / 721_300_000) < 1e-12


def test_never_more_than_the_counts_own_dilution_over_basic():
    got = fvb.convertible_share(_series(conv=90_000_000.0), "AAL", AT, 721_300_000.0, FY24)
    assert abs(got - (721_300_000 - 656_996_000) / 721_300_000) < 1e-12


def test_nothing_without_a_basic_count_or_from_another_period():
    assert fvb.convertible_share(_series(basic=None), "AAL", AT, 721_300_000.0, FY24) == 0.0
    assert fvb.convertible_share(_series(conv_end=FY23), "AAL", AT, 721_300_000.0, FY24) == 0.0
