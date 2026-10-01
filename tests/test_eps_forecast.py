"""An expected EPS computed only from what the company already filed."""
import pytest

from src.transform.eps_forecast import Quarter, expectations, expected_for

#: Calendar quarter ends, oldest first.
ENDS = ["2024-03-31", "2024-06-30", "2024-09-30", "2024-12-31",
        "2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31",
        "2026-03-31"]


def hist(values):
    return [Quarter(period_end=e, eps=v) for e, v in zip(ENDS, values)]


def test_the_base_is_the_year_ago_quarter_not_the_last_one():
    """Earnings are seasonal: a December quarter is not a March quarter."""
    assert expected_for("2025-03-31", hist([1.0, 5.0, 2.0, 3.0])) == 1.0


def test_the_recent_year_over_year_drift_is_carried_forward():
    # Each quarter 0.20 above the one a year before it.
    h = hist([1.0, 2.0, 3.0, 4.0, 1.2, 2.2, 3.2, 4.2])
    assert expected_for("2026-03-31", h) == pytest.approx(1.4)


def test_losses_do_not_break_the_arithmetic():
    """Percentage growth is meaningless across zero, and much of this universe
    loses money: -0.10 to -0.05 is not '-50% growth'."""
    h = hist([-0.10, -0.12, -0.08, -0.06, -0.05, -0.07, -0.03, -0.01])
    got = expected_for("2026-03-31", h)
    assert got is not None and -0.05 <= got <= 0.06


def test_a_company_without_a_year_of_filings_gets_no_expectation():
    assert expected_for("2024-09-30", hist([1.0, 2.0])) is None
    assert expected_for("2024-03-31", []) is None


def test_a_missing_quarter_does_not_shift_the_seasons():
    """With one quarter absent, the base must still be the quarter a YEAR back,
    not whichever figure happens to sit four rows earlier."""
    h = [q for q in hist([1.0, 2.0, 3.0, 4.0, 1.5, 2.5, 3.5, 4.5]) if q.period_end != "2024-09-30"]
    # Dec 2025's base is Dec 2024 = 4.0, never Sep 2024 (which is gone) or
    # Jun 2024 = 2.0.
    got = expected_for("2025-12-31", [q for q in h if q.period_end < "2025-12-31"])
    assert got is not None and got > 4.0


def test_a_53_week_calendar_still_matches_its_year_ago_quarter():
    prior = [Quarter("2025-06-28", 1.57, filed="2025-07-31"),
             Quarter("2025-09-27", 1.6, filed="2025-10-30"),
             Quarter("2025-12-27", 1.7, filed="2026-01-29"),
             Quarter("2026-03-28", 1.8, filed="2026-04-30")]
    assert expected_for("2026-06-27", prior) == 1.57


def test_a_recent_listing_gets_no_expectation_from_its_comparatives():
    """Cerebras: its year-ago quarter ($1.91, a pre-IPO remeasurement gain) and
    one quarter since are not a year of history."""
    prior = [Quarter("2025-03-31", -0.46), Quarter("2025-06-30", 1.91),
             Quarter("2026-03-31", -0.22)]
    assert expected_for("2026-06-30", prior) is None


def test_expectations_are_point_in_time():
    """A quarter's expectation may not use quarters filed after it."""
    h = [
        Quarter("2024-03-31", 1.0, filed="2024-04-20"),
        Quarter("2024-06-30", 2.0, filed="2024-07-20"),
        Quarter("2024-09-30", 3.0, filed="2024-10-20"),
        Quarter("2024-12-31", 4.0, filed="2025-01-20"),
        Quarter("2025-03-31", 1.5, filed="2025-04-20"),
    ]
    got = expectations(h)
    assert set(got) == {"2025-03-31"}
    assert got["2025-03-31"] == 1.0  # the year-ago quarter; no drift available yet
