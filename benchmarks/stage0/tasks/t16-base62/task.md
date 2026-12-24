# Base 62

Implement `base62.py` with two functions.

The 62 digits are, in order of value from 0 to 61: `0`–`9`, then `A`–`Z`, then
`a`–`z`. So `9` is 9, `A` is 10, `Z` is 35, `a` is 36 and `z` is 61.

## `encode(number: int) -> str`

Writes a non-negative integer in base 62, most significant digit first, with
no leading `0`. Zero is written `0`.

- Raise `ValueError` when `number` is negative.
- Raise `TypeError` when `number` is not an `int`. A `bool` is not accepted.
- Numbers of any size are accepted.

## `decode(text: str) -> int`

Reads what `encode` writes.

- `text` is one or more of the 62 digits. It has no leading `0`, except the
  text `0` itself.
- Raise `ValueError` for anything else: an empty string, another character, a
  leading `0`.
- Raise `TypeError` when `text` is not a `str`.
- `decode(encode(n)) == n` for every `n >= 0`.
