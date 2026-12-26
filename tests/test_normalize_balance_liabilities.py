"""Total liabilities worked out from the balance sheet."""
import pytest

from src.transform import normalize as norm

_TOTAL = "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"


def _at(end, val, filed, fp="Q2", form="10-Q"):
    return {"end": end, "val": val, "form": form, "fp": fp, "fy": 2026, "filed": filed,
            "accn": f"a-{filed}"}


def _balance(**tags):
    return {"cik": 1, "facts": {"us-gaap": {t: {"units": {"USD": pts}} for t, pts in tags.items()}}}


def _rows(cf, field):
    return {r["period_end"]: r for r in norm.standardize_company(cf) if r["field"] == field}


END, FILED = "2026-06-30", "2026-08-06"


def test_a_minority_interest_is_not_a_liability():
    """Sempra files no liabilities total: $7.3bn that belongs to the other
    owners of its subsidiaries was counted as owed."""
    cf = _balance(Assets=[_at(END, 115e9, FILED)], StockholdersEquity=[_at(END, 32.685e9, FILED)],
                  **{_TOTAL: [_at(END, 39.998e9, FILED)]})
    assert _rows(cf, "total_liabilities")[END]["value"] == pytest.approx(75.002e9)
    assert _rows(cf, "stockholders_equity")[END]["value"] == pytest.approx(32.685e9)


def test_the_minority_interest_line_serves_where_total_equity_is_not_filed():
    cf = _balance(Assets=[_at(END, 100e9, FILED)], StockholdersEquity=[_at(END, 30e9, FILED)],
                  MinorityInterest=[_at(END, 5e9, FILED)])
    assert _rows(cf, "total_liabilities")[END]["value"] == pytest.approx(65e9)


def test_total_equity_alone_is_taken_once():
    """Parent equity is then itself worked out from the total."""
    cf = _balance(Assets=[_at(END, 100e9, FILED)], MinorityInterest=[_at(END, 5e9, FILED)],
                  **{_TOTAL: [_at(END, 35e9, FILED)]})
    assert _rows(cf, "stockholders_equity")[END]["value"] == pytest.approx(30e9)
    assert _rows(cf, "total_liabilities")[END]["value"] == pytest.approx(65e9)


def test_a_total_older_than_the_restated_parent_equity_is_not_mixed_with_it():
    cf = _balance(Assets=[_at(END, 100e9, "2026-11-05")],
                  StockholdersEquity=[_at(END, 30e9, FILED), _at(END, 20e9, "2026-11-05")],
                  **{_TOTAL: [_at(END, 35e9, FILED)]})
    assert _rows(cf, "total_liabilities")[END]["value"] == pytest.approx(80e9)


def test_another_line_filed_as_total_equity_is_not_a_minority_interest():
    """Hurco files its other comprehensive loss (-$21M) under the total's tag:
    less its $198M of equity, liabilities read $277M on $256M of assets."""
    cf = _balance(Assets=[_at(END, 255.8e6, FILED)], StockholdersEquity=[_at(END, 198.1e6, FILED)],
                  **{_TOTAL: [_at(END, -21.3e6, FILED)]})
    assert _rows(cf, "total_liabilities")[END]["value"] == pytest.approx(57.7e6)


def test_the_filed_minority_interest_stands_over_such_a_total():
    cf = _balance(Assets=[_at(END, 100e9, FILED)], StockholdersEquity=[_at(END, 30e9, FILED)],
                  MinorityInterest=[_at(END, 1e9, FILED)], **{_TOTAL: [_at(END, -2e9, FILED)]})
    assert _rows(cf, "total_liabilities")[END]["value"] == pytest.approx(69e9)


def test_a_negative_minority_interest_is_taken_where_it_is_filed():
    cf = _balance(Assets=[_at(END, 100e9, FILED)], StockholdersEquity=[_at(END, 30e9, FILED)],
                  MinorityInterest=[_at(END, -1e9, FILED)], **{_TOTAL: [_at(END, 29e9, FILED)]})
    assert _rows(cf, "total_liabilities")[END]["value"] == pytest.approx(71e9)


def test_total_assets_filed_as_total_equity_do_not_wipe_out_the_liabilities():
    cf = _balance(Assets=[_at(END, 200e3, FILED)], StockholdersEquity=[_at(END, 10e3, FILED)],
                  **{_TOTAL: [_at(END, 200e3, FILED)]})
    assert _rows(cf, "total_liabilities")[END]["value"] == pytest.approx(190e3)


def test_a_filed_liabilities_total_stands():
    cf = _balance(Assets=[_at(END, 100e9, FILED)], StockholdersEquity=[_at(END, 30e9, FILED)],
                  Liabilities=[_at(END, 68e9, FILED)], **{_TOTAL: [_at(END, 31e9, FILED)]})
    assert _rows(cf, "total_liabilities")[END]["value"] == pytest.approx(68e9)
