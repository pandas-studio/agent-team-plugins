# Run-length encoding

Implement `rle.py` with two functions.

## `encode(text: str) -> str`

Writes each longest run of one character as the length of the run, in
decimal, followed by the character. `encode("aaabcc")` is `"3a1b2c"`.

- An empty text gives an empty string.
- Any character may appear in `text` except the ASCII digits `0`–`9`. Raise
  `ValueError` when `text` holds one.

## `decode(data: str) -> str`

Reads what `encode` writes. `decode("3a1b2c")` is `"aaabcc"`.

- `data` is a sequence of runs. A run is a count followed by one character
  that is not an ASCII digit. A count is a decimal number of one or more
  ASCII digits, at least 1 and without leading zeros. Counts may have several
  digits: `decode("12a")` is twelve `a`.
- Data that decodes to more than 1,000,000 characters is outside this task:
  what happens with it is not specified.
- `decode` does not require what `encode` would write: `decode("1a2a")` is
  `"aaa"`.
- An empty string gives an empty string.
- Raise `ValueError` for anything else: a character without a count, a count
  without a character, a count of 0, a count with a leading zero.
- `decode(encode(text)) == text` for every text that `encode` accepts.
