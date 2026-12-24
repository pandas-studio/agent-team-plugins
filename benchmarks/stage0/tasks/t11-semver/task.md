# Version order

Implement `semver.py` with one function.

## `compare_versions(a: str, b: str) -> int`

Returns `-1` when version `a` comes before `b`, `1` when it comes after, and
`0` when the two have the same precedence.

A version is `MAJOR.MINOR.PATCH`, optionally followed by `-` and a pre-release.

- `MAJOR`, `MINOR` and `PATCH` are decimal numbers written with ASCII digits
  and without leading zeros (`0` itself is allowed).
- A pre-release is one or more identifiers separated by `.`. An identifier is
  not empty and holds only ASCII letters, ASCII digits and `-`. An identifier
  made of digits only is numeric and has no leading zeros.
- Nothing else is a version: no build metadata (`+…`), no `v` prefix, no
  whitespace.
- A number of more than 18 digits is outside this task: what happens with it
  is not specified.

Precedence:

1. Compare `MAJOR`, then `MINOR`, then `PATCH`, as numbers.
2. With those equal, a version without a pre-release comes after one with a
   pre-release.
3. Two pre-releases are compared identifier by identifier from the left:
   - two numeric identifiers compare as numbers;
   - a numeric identifier comes before one that is not numeric;
   - two identifiers that are not numeric compare by ASCII order;
   - when all the identifiers of the shorter one are equal to the other's, the
     shorter pre-release comes first.

Raise `ValueError` when `a` or `b` is not a version, and `TypeError` when one
of them is not a `str`.
