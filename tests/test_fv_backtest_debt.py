"""The backtest reads debt as the live model does (equifolio-api `total_debt`)."""
from datetime import date

from scripts.fv_backtest import debt_at

SEP, JUN = date(2026, 9, 30), date(2026, 6, 30)


def test_a_total_larger_than_the_lines_is_the_debt():
    assert debt_at([(None, None), (14.0, SEP)], (2380.0, SEP)) == 2380.0
    assert debt_at([(None, None), (None, None)], (3743.0, SEP)) == 3743.0


def test_a_total_older_than_the_lines_is_not():
    assert debt_at([(0.0, SEP), (0.0, SEP)], (456.0, JUN)) == 0.0


def test_the_earlier_rules_can_be_reproduced():
    lines, total = [(None, None), (14.0, SEP)], (2380.0, SEP)
    assert debt_at(lines, total, "lines") == 14.0 and debt_at(lines, total, "empty") == 14.0
    assert debt_at([(None, None)] * 2, total, "empty") == 2380.0
    assert debt_at([(None, None)] * 2, total, "lines") == 0.0
    assert debt_at([(None, None)] * 2, (None, None)) == 0.0
