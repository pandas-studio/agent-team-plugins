# Query strings

Implement `query.py` with one function.

## `parse_query(query: str) -> dict[str, list[str]]`

Reads the query part of a URL, without the leading `?`, and returns the values
of each key in the order they appear. The keys of the dict are in the order
of their first appearance.

- Pairs are separated by `&`. An empty pair, which comes from `&&` and from
  an `&` at either end, is skipped.
- A pair is split at its first `=` into a key and a value. A pair without `=`
  is a key with the value `""`.
- Keys and values are decoded in two steps. First every `+` becomes a space.
  Then every `%XX`, where `XX` is two hexadecimal digits in either case,
  becomes the byte with that value, and the bytes are read as UTF-8. So `%2B`
  is a plus sign and `%ED%95%9C` is `한`. Characters that are not escaped
  stay as they are.
- A key that is empty after decoding is an error.
- An empty query gives an empty dict.
- Raise `ValueError` for a `%` that is not followed by two hexadecimal digits,
  for escaped bytes that are not valid UTF-8, and for an empty key.
- Raise `TypeError` when `query` is not a `str`.

Examples:

- `a=1&b=2&a=3` gives `{"a": ["1", "3"], "b": ["2"]}`.
- `name=J%C3%BCrgen+M&flag` gives `{"name": ["Jürgen M"], "flag": [""]}`.
