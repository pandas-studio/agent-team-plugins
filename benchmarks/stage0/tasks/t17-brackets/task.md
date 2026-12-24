# Bracket check

Implement `brackets.py` with one function.

## `first_unbalanced(text: str) -> int`

Checks the brackets `(` `)` `[` `]` `{` `}` in `text`. Every other character
is ignored.

- The brackets are balanced when each closing bracket closes the nearest
  opening bracket that is still open, the two are of the same kind, and no
  opening bracket is left open at the end. Return `-1` for a balanced text.
- Otherwise return the index in `text` of the first problem:
  - Reading from the left, the first closing bracket that has no open bracket
    to close, or whose nearest open bracket is of another kind, is the
    problem. Return its index. Nothing after it is looked at.
  - When there is no such closing bracket and brackets are left open at the
    end, return the index of the earliest opening bracket that is left open.
- Raise `TypeError` when `text` is not a `str`.

Examples: `"a(b)c"` gives `-1`, `"(]"` gives `1`, `"(("` gives `0` and
`"()("` gives `2`.
