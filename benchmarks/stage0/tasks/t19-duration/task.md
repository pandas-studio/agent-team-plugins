# Duration strings

Implement `duration.py` with two functions. Durations above 10**15 seconds
are outside this task, for both functions: what happens with them is not
specified.

## `parse_duration(text: str) -> int`

Returns the number of seconds that a duration string stands for.

- A duration is one or more components. A component is a non-negative decimal
  integer (ASCII digits `0`–`9` only, at least one digit) followed directly by
  one unit letter: `d` (86400 seconds), `h` (3600), `m` (60) or `s` (1).
- Components may be separated by ASCII spaces or tabs, and the string may
  begin and end with spaces or tabs. There is no whitespace between a number
  and its unit.
- Units appear in the order `d`, `h`, `m`, `s`, and each unit appears at most
  once. `1h30m` is valid. `30m1h` and `1h1h` are not.
- Unit letters are lower case only.
- Leading zeros are allowed: `05m` is 300.
- Raise `ValueError` for every other string: an empty string or one that holds
  only whitespace, an unknown unit, a number without a unit, a unit without a
  number, a sign, a decimal point, any other character, and a repeated or
  out-of-order unit.
- Raise `TypeError` when `text` is not a `str`.

## `format_duration(seconds: int) -> str`

Returns the canonical string for a number of seconds.

- Components go in the order `d`, `h`, `m`, `s`, with nothing between them.
- A component whose number is zero is left out. Numbers have no leading zeros.
- Hours are below 24, minutes and seconds below 60. Days are not limited.
- `0` gives `0s`.
- Raise `ValueError` for a negative number.
- Raise `TypeError` when `seconds` is not an `int`. A `bool` is not accepted.
- `parse_duration(format_duration(n)) == n` for every `n` from 0 to 10**15.
