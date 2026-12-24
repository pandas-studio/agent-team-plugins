# Nearest-rank percentile

Implement `percentile.py` with one function.

## `percentile(values, p: int)`

Returns the `p`-th percentile of `values` by the nearest-rank method.

- `values` is a sequence of numbers in any order, with at least one number.
  It is not changed.
- `p` is an `int` from 0 to 100.
- Sort the numbers in ascending order and number them from 1 to `n`. The rank
  is the smallest whole number that is at least `p / 100 * n`. A rank of 0 is
  taken as 1, so the 0th percentile is the smallest number. The result is the
  number at that rank.
- The rank is exact: with 5 numbers the 40th percentile is the 2nd number
  (`40 / 100 * 5` is exactly 2), and the 41st is the 3rd.
- Raise `ValueError` when `values` is empty or `p` is outside 0 to 100.
- Raise `TypeError` when `p` is not an `int`. A `bool` is not accepted.

Example: for `[15, 20, 35, 40, 50]` the 30th percentile is 20, the 40th is 20,
the 50th is 35 and the 100th is 50.
