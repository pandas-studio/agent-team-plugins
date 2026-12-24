# Merge intervals

Implement `intervals.py` with one function.

## `merge_intervals(intervals) -> list[tuple[int, int]]`

`intervals` is an iterable of `(start, end)` pairs of integers. A pair stands
for the closed interval that holds every integer from `start` to `end`, both
included. A pair may be a tuple or a list, and the pairs come in any order.

- Raise `ValueError` when a pair has `start > end`. `start == end` is a valid
  interval of one integer.
- Return a list of tuples in ascending order in which no two intervals overlap
  or touch: intervals that share an integer are merged, and so are intervals
  that are adjacent, such as `(1, 2)` and `(3, 4)`, which become `(1, 4)`.
  `(1, 2)` and `(4, 5)` stay apart.
- Together the returned intervals hold exactly the integers the input holds.
- An empty input gives an empty list.
- The input is not changed.
