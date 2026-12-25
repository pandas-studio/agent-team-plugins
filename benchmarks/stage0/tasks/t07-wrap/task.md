# Word wrap

Implement `wrap.py` with one function.

## `wrap(text: str, width: int) -> list[str]`

Breaks `text` into lines of at most `width` characters.

- A word is a longest run of characters other than the ASCII space. Words are
  separated by one or more spaces. `text` holds no other whitespace.
- A line is one or more words joined by single spaces. It has no space at
  either end.
- Lines are filled greedily: a line takes the next word whenever the line
  with that word is at most `width` characters long.
- A word longer than `width` is not broken. It stands alone on its line.
- A text with no word (empty, or spaces only) gives an empty list.
- Raise `ValueError` when `width` is below 1.

Examples:

- `wrap("the quick brown fox", 10)` is `["the quick", "brown fox"]`.
- `wrap("hi extraordinary day", 5)` is `["hi", "extraordinary", "day"]`.
