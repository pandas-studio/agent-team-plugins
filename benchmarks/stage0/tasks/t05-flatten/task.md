# Flatten

Implement `flatten.py` with one function.

## `flatten(value, depth=None) -> list`

Returns a new list with the items of `value`, in order, in which nested lists
and tuples are replaced by their own items.

- `value` is a `list` or a `tuple`. Raise `TypeError` for anything else.
- Only lists and tuples are opened. A string, a dict, a set or any other
  object is an item and stays as it is.
- `depth` says how many levels of nesting are opened. `None` opens all of
  them. `0` opens none, so the result is a copy of `value` as a list. `1`
  opens the lists and tuples that are directly in `value`, and not the ones
  inside those.
- Raise `TypeError` when `depth` is neither `None` nor an `int` (a `bool` is
  not accepted) and `ValueError` when it is negative.
- An empty nested list adds nothing.
- `value` and the lists and tuples inside it are not changed.
- Nesting can be thousands of levels deep. Do not rely on recursion.

Examples:

- `flatten([1, [2, [3, [4]]]])` is `[1, 2, 3, 4]`.
- `flatten([1, [2, [3, [4]]]], 1)` is `[1, 2, [3, [4]]]`.
- `flatten(["ab", ("c", ["d"])])` is `["ab", "c", "d"]`.
