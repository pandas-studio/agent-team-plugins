"""Move a date by a number of months."""

import calendar
import datetime

_FIRST_YEAR = 1
_LAST_YEAR = 9999


def add_months(year, month, day, months):
    for name, value in (("year", year), ("month", month), ("day", day), ("months", months)):
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError("%s must be an int, not %s" % (name, type(value).__name__))
    if not _FIRST_YEAR <= year <= _LAST_YEAR:
        raise ValueError("year must be from 1 to 9999")
    if not 1 <= month <= 12:
        raise ValueError("month must be from 1 to 12")
    try:
        datetime.date(year, month, day)
    except (ValueError, OverflowError):
        raise ValueError("%d-%02d has no day %d" % (year, month, day)) from None

    # Count months from January of year 1, move, and turn the count back.
    count = (year - _FIRST_YEAR) * 12 + (month - 1) + months
    if count < 0 or count >= (_LAST_YEAR - _FIRST_YEAR + 1) * 12:
        raise ValueError("the result is outside years 1 to 9999")
    target_year = count // 12 + _FIRST_YEAR
    target_month = count % 12 + 1
    last_day = calendar.monthrange(target_year, target_month)[1]
    return (target_year, target_month, min(day, last_day))
