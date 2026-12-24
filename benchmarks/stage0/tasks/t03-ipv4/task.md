# IPv4 addresses

Implement `ipv4.py` with two functions.

## `parse_ipv4(text: str) -> int`

Reads an address in dotted form, such as `192.168.0.1`, and returns it as a
number from 0 to 2**32 - 1. The first part is the most significant byte.

- An address is exactly four parts separated by `.`.
- A part is one to three ASCII digits that stand for a number from 0 to 255.
  A part has no leading zero, except the part `0` itself.
- Nothing else is accepted: no whitespace, no sign, no other characters.
- Raise `ValueError` for a string that is not an address and `TypeError` when
  `text` is not a `str`.

## `format_ipv4(value: int) -> str`

Writes a number from 0 to 2**32 - 1 in dotted form.

- Raise `ValueError` when `value` is outside that range.
- Raise `TypeError` when `value` is not an `int`. A `bool` is not accepted.
- `parse_ipv4(format_ipv4(n)) == n` for every `n` in the range.
