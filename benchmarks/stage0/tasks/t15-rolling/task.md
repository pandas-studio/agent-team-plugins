# Rolling maximum

Implement `rolling.py` with one function.

## `rolling_max(values, window: int) -> list`

For a list or tuple `values` of numbers, returns the largest number of each
run of `window` neighbours: item `i` of the result is the largest of
`values[i]`, `values[i + 1]`, … `values[i + window - 1]`.

- The result has `len(values) - window + 1` items. When `window` is larger
  than `len(values)`, the result is empty.
- `window` is an `int` of at least 1. Raise `TypeError` when it is not an
  `int` (a `bool` is not accepted) and `ValueError` when it is below 1.
- `values` is not changed, and the result is always a new list.
- The time taken grows with `len(values)` and not with `window`: 200,000
  values with a window of 100,000 are done in well under a second.

`rolling_max([1, 3, 2, 5, 4], 2)` is `[3, 3, 5, 5]`.
