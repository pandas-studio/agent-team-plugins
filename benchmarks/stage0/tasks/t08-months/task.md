# Add months

Implement `months.py` with one function.

## `add_months(year: int, month: int, day: int, months: int) -> tuple[int, int, int]`

Takes a date of the Gregorian calendar and returns the date `months` months
later as `(year, month, day)`. A negative `months` goes back.

- The month moves by `months`, and the year follows: one month after December
  is January of the next year.
- The day stays the same when the new month has that day. Otherwise it
  becomes the last day of the new month: one month after 31 January is 28
  February, or 29 February in a leap year.
- A year is a leap year when it is divisible by 4, except that a year
  divisible by 100 is a leap year only when it is also divisible by 400.
- Years go from 1 to 9999. Raise `ValueError` when the date given is not a
  date in those years (a month outside 1 to 12, a day the month does not
  have, a year outside 1 to 9999) and when the result would be outside them.
- Raise `TypeError` when an argument is not an `int`. A `bool` is not
  accepted. Types are checked before values.

Examples: `add_months(2025, 1, 31, 1)` is `(2025, 2, 28)`,
`add_months(2024, 1, 31, 1)` is `(2024, 2, 29)` and
`add_months(2025, 3, 15, -4)` is `(2024, 11, 15)`.
