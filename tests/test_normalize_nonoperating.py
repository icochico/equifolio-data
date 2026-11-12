"""Non-operating income: what sits between operating profit and pretax income
besides interest expense, for the filers that file no operating-income line.
"""
from __future__ import annotations

from src.transform.normalize import standardize_company

START, END = "2026-07-01", "2026-09-30"


def _nonop(**tags: float) -> float | None:
    us = {t: {"units": {"USD": [{"start": START, "end": END, "val": v * 1e6, "fy": 2027,
                                  "fp": "Q1", "form": "10-Q", "filed": "2026-11-04"}]}}
          for t, v in tags.items()}
    rows = [r for r in standardize_company({"cik": 1, "facts": {"us-gaap": us, "dei": {}}})
            if r["field"] == "nonoperating_income" and r["period_type"] == "quarterly"]
    return round(rows[0]["value"] / 1e6, 1) if rows else None


def test_the_filed_total_is_taken_as_filed():
    assert _nonop(NonoperatingIncomeExpense=38.0, OtherNonoperatingIncomeExpense=11.0,
                  InvestmentIncomeInterest=27.0) == 38.0


def test_without_a_total_other_income_and_interest_income_are_added():
    assert _nonop(OtherNonoperatingIncomeExpense=-11.0, InvestmentIncomeInterest=104.0) == 93.0
    assert _nonop(InvestmentIncomeInterest=9.3) == 9.3


def test_a_loss_stays_negative():
    assert _nonop(OtherNonoperatingIncomeExpense=-7.0) == -7.0


def test_other_income_below_interest_in_operating_costs_is_non_operating():
    # Coherent, September 2026: no operating-income line, interest tagged
    # InterestExpenseOperating, and "Other income, net" of $27.2M, below the
    # segment profit beside that interest, tagged OtherOperatingIncomeExpenseNet.
    assert _nonop(InterestExpenseOperating=46.3, OtherOperatingIncomeExpenseNet=27.2) == 27.2


def test_other_operating_income_stays_operating_beside_an_operating_line():
    assert _nonop(InterestExpenseOperating=46.3, OtherOperatingIncomeExpenseNet=27.2,
                  OperatingIncomeLoss=400.0) is None


def test_other_operating_income_stays_operating_beside_non_operating_interest():
    assert _nonop(InterestExpense=46.3, OtherOperatingIncomeExpenseNet=27.2) is None
