from __future__ import annotations

from datetime import date, timedelta
from zoneinfo import ZoneInfo

from alert_ranker.session_calendar import _easter_sunday, nyse_session_for

# Full closures and 13:00 ET early closes for 2019-01-01 through 2028-12-31,
# taken from the NYSE Group holiday calendars (2018-12-04 for 2019-2021,
# 2021-12-27 for 2022-2024, 2022-12-21 for 2023-2025, 2024-11-08 for 2025-2027,
# 2025-12-23 for 2026-2028) plus the 2024-12-30 NYSE Group notice that January 9,
# 2025 is closed. Saturday New Year's Day is not observed on the prior Friday
# (NYSE Rule 7.2, stated on the 2022 and 2028 calendars). A weekday absent from
# both sets is a regular 09:30-16:00 ET session.
VERIFIED_FULL_CLOSURES = {
    date(2019, 1, 1),
    date(2019, 1, 21),
    date(2019, 2, 18),
    date(2019, 4, 19),
    date(2019, 5, 27),
    date(2019, 7, 4),
    date(2019, 9, 2),
    date(2019, 11, 28),
    date(2019, 12, 25),
    date(2020, 1, 1),
    date(2020, 1, 20),
    date(2020, 2, 17),
    date(2020, 4, 10),
    date(2020, 5, 25),
    date(2020, 7, 3),
    date(2020, 9, 7),
    date(2020, 11, 26),
    date(2020, 12, 25),
    date(2021, 1, 1),
    date(2021, 1, 18),
    date(2021, 2, 15),
    date(2021, 4, 2),
    date(2021, 5, 31),
    date(2021, 7, 5),
    date(2021, 9, 6),
    date(2021, 11, 25),
    date(2021, 12, 24),
    date(2022, 1, 17),
    date(2022, 2, 21),
    date(2022, 4, 15),
    date(2022, 5, 30),
    date(2022, 6, 20),
    date(2022, 7, 4),
    date(2022, 9, 5),
    date(2022, 11, 24),
    date(2022, 12, 26),
    date(2023, 1, 2),
    date(2023, 1, 16),
    date(2023, 2, 20),
    date(2023, 4, 7),
    date(2023, 5, 29),
    date(2023, 6, 19),
    date(2023, 7, 4),
    date(2023, 9, 4),
    date(2023, 11, 23),
    date(2023, 12, 25),
    date(2024, 1, 1),
    date(2024, 1, 15),
    date(2024, 2, 19),
    date(2024, 3, 29),
    date(2024, 5, 27),
    date(2024, 6, 19),
    date(2024, 7, 4),
    date(2024, 9, 2),
    date(2024, 11, 28),
    date(2024, 12, 25),
    date(2025, 1, 1),
    date(2025, 1, 9),
    date(2025, 1, 20),
    date(2025, 2, 17),
    date(2025, 4, 18),
    date(2025, 5, 26),
    date(2025, 6, 19),
    date(2025, 7, 4),
    date(2025, 9, 1),
    date(2025, 11, 27),
    date(2025, 12, 25),
    date(2026, 1, 1),
    date(2026, 1, 19),
    date(2026, 2, 16),
    date(2026, 4, 3),
    date(2026, 5, 25),
    date(2026, 6, 19),
    date(2026, 7, 3),
    date(2026, 9, 7),
    date(2026, 11, 26),
    date(2026, 12, 25),
    date(2027, 1, 1),
    date(2027, 1, 18),
    date(2027, 2, 15),
    date(2027, 3, 26),
    date(2027, 5, 31),
    date(2027, 6, 18),
    date(2027, 7, 5),
    date(2027, 9, 6),
    date(2027, 11, 25),
    date(2027, 12, 24),
    date(2028, 1, 17),
    date(2028, 2, 21),
    date(2028, 4, 14),
    date(2028, 5, 29),
    date(2028, 6, 19),
    date(2028, 7, 4),
    date(2028, 9, 4),
    date(2028, 11, 23),
    date(2028, 12, 25),
}

VERIFIED_EARLY_CLOSES = {
    date(2019, 7, 3),
    date(2019, 11, 29),
    date(2019, 12, 24),
    date(2020, 11, 27),
    date(2020, 12, 24),
    date(2021, 11, 26),
    date(2022, 11, 25),
    date(2023, 7, 3),
    date(2023, 11, 24),
    date(2024, 7, 3),
    date(2024, 11, 29),
    date(2024, 12, 24),
    date(2025, 7, 3),
    date(2025, 11, 28),
    date(2025, 12, 24),
    date(2026, 11, 27),
    date(2026, 12, 24),
    date(2027, 11, 26),
    date(2028, 7, 3),
    date(2028, 11, 24),
}

_NY = ZoneInfo("America/New_York")

# Known correct Gregorian Easter dates, independently verified.
KNOWN_EASTER_DATES = {
    2023: date(2023, 4, 9),
    2024: date(2024, 3, 31),
    2025: date(2025, 4, 20),
    2026: date(2026, 4, 5),
    2027: date(2027, 3, 28),
    2028: date(2028, 4, 16),
    2029: date(2029, 4, 1),
    2030: date(2030, 4, 21),
    2031: date(2031, 4, 13),
}


def test_easter_sunday_matches_known_dates() -> None:
    for year, expected in KNOWN_EASTER_DATES.items():
        assert _easter_sunday(year) == expected, f"year {year}"


def test_good_friday_2026_is_closed_and_april_10_is_open() -> None:
    good_friday_2026 = KNOWN_EASTER_DATES[2026] - timedelta(days=2)
    assert good_friday_2026 == date(2026, 4, 3)
    assert nyse_session_for(good_friday_2026) is None
    assert nyse_session_for(date(2026, 4, 10)) is not None


def _assert_regular(day: date) -> None:
    session = nyse_session_for(day)
    assert session is not None, day
    assert session.is_early_close is False
    close = session.close.astimezone(_NY)
    open_ = session.open.astimezone(_NY)
    assert (open_.hour, open_.minute) == (9, 30)
    assert (close.hour, close.minute) == (16, 0)


def test_july_2_2021_is_a_regular_close() -> None:
    _assert_regular(date(2021, 7, 2))


def test_december_23_2022_is_a_regular_close() -> None:
    _assert_regular(date(2022, 12, 23))


def test_january_9_2025_is_closed() -> None:
    assert nyse_session_for(date(2025, 1, 9)) is None


def test_july_2_2027_is_a_regular_close() -> None:
    _assert_regular(date(2027, 7, 2))


def test_saturday_new_years_is_not_observed_on_the_prior_friday() -> None:
    """NYSE Rule 7.2 leaves December 31 open when January 1 is a Saturday."""
    _assert_regular(date(2021, 12, 31))
    _assert_regular(date(2027, 12, 31))


def test_nyse_session_matches_verified_2019_through_2028_calendar() -> None:
    overlap = VERIFIED_FULL_CLOSURES & VERIFIED_EARLY_CLOSES
    assert overlap == set()
    day = date(2019, 1, 1)
    end = date(2028, 12, 31)
    while day <= end:
        session = nyse_session_for(day)
        if day.weekday() >= 5 or day in VERIFIED_FULL_CLOSURES:
            assert session is None, day
        elif day in VERIFIED_EARLY_CLOSES:
            assert session is not None, day
            assert session.is_early_close is True
            close = session.close.astimezone(_NY)
            assert (close.hour, close.minute) == (13, 0), day
        else:
            _assert_regular(day)
        day += timedelta(days=1)
