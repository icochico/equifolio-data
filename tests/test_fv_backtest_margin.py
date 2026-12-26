"""The model reads gross margins in percent; the backtest holds fractions."""
from __future__ import annotations

import re
from pathlib import Path

from scripts import fv_backtest as bt


def test_a_margin_is_sent_in_percent():
    assert bt.margin_pct(0.53) == 53.0
    assert bt.margin_pct(None) is None


def test_every_margin_in_the_inputs_goes_through_it():
    src = Path(bt.__file__).read_text()
    sent = re.findall(r'"gross_margin": ([^,]+),', src)
    assert len(sent) == 4 and all(v.startswith("margin_pct(") for v in sent), sent
