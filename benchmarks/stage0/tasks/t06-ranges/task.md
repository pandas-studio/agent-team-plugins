# Number ranges

Implement `ranges.py` with two functions. Numbers above 1,000,000 are outside
this task, for both functions: what happens with them is not specified.

## `summarize(numbers) -> str`

Writes a set of non-negative integers in short form. `numbers` is an iterable
of `int`s in any order, and a number may be repeated.

- The numbers are written in ascending order, each once.
- A run of two or more consecutive numbers is written as `FIRST-LAST`. A
  number that is in no such run is written alone.
- The parts are joined by `,` with no spaces.
- No numbers give an empty string.
- Raise `ValueError` when a number is negative.

`summarize([1, 2, 3, 5, 7, 8])` is `"1-3,5,7-8"`.

## `expand(text: str) -> list[int]`

Reads the short form and returns the numbers in ascending order.

- `text` is empty, or parts joined by `,`. A part is `N` or `A-B`.
- A number is written with ASCII digits and without leading zeros (`0` itself
  is allowed).
- In `A-B`, `A` is below `B`.
- Each part starts above the end of the part before it, so no number appears
  twice. Parts that could have been one run, as in `1-2,3`, are accepted.
- An empty string gives an empty list.
- Raise `ValueError` for anything else, including spaces and empty parts.
- `expand(summarize(numbers))` is the sorted list of the distinct numbers.
