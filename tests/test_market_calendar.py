"""US market holidays by rule, against the exchanges' published calendars."""
from datetime import date

from src.transform import market_calendar as mc


def test_2025_and_2026_holidays_match_the_published_calendar():
    assert sorted(mc.holidays(2025)) == [
        date(2025, 1, 1), date(2025, 1, 20), date(2025, 2, 17), date(2025, 4, 18),
        date(2025, 5, 26), date(2025, 6, 19), date(2025, 7, 4), date(2025, 9, 1),
        date(2025, 11, 27), date(2025, 12, 25)]
    assert sorted(mc.holidays(2026)) == [
        date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3),
        date(2026, 5, 25), date(2026, 6, 19), date(2026, 7, 3), date(2026, 9, 7),
        date(2026, 11, 26), date(2026, 12, 25)]


def test_weekend_holidays_are_observed_but_new_year_is_not_moved_back():
    # 4 July 2026 is a Saturday: closed Friday 3 July.
    assert not mc.is_session(date(2026, 7, 3))
    # 1 January 2022 was a Saturday: no closure on 31 December 2021.
    assert mc.is_session(date(2021, 12, 31))
    # Juneteenth 2027 is a Saturday: closed Friday 18 June.
    assert not mc.is_session(date(2027, 6, 18))


def test_sessions_between_skips_weekends_and_holidays():
    assert mc.sessions_between(date(2025, 12, 17), date(2026, 1, 20)) == 21
