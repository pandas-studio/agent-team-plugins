# Chunk ranges

Implement `chunks.py` with one function.

## `chunk_ranges(total: int, size: int, overlap: int = 0) -> list[tuple[int, int]]`

Splits the half-open range `[0, total)` into chunks and returns them in order
as `(start, end)` pairs, each standing for `[start, end)`.

- The first chunk starts at 0. Each later chunk starts `size - overlap` after
  the start of the chunk before it, so neighbours share `overlap` positions.
- A chunk has length `size`, except the last one, which ends at `total` and
  may be shorter.
- The list ends with the first chunk whose end reaches `total`. No chunk lies
  wholly inside the chunk before it.
- `total == 0` gives an empty list.
- Check the types first: raise `TypeError` when an argument is not an `int`.
  A `bool` is not accepted.
- Then raise `ValueError` when `total < 0`, `size <= 0`, `overlap < 0` or
  `overlap >= size`.
- The cost depends on the number of chunks, not on `total`:
  `chunk_ranges(10**12, 10**11)` returns its 10 pairs at once.

Examples:

- `chunk_ranges(10, 4)` is `[(0, 4), (4, 8), (8, 10)]`.
- `chunk_ranges(10, 4, 1)` is `[(0, 4), (3, 7), (6, 10)]`.
- `chunk_ranges(3, 4)` is `[(0, 3)]`.
