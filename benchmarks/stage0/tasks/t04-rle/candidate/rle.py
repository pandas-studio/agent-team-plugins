"""Run-length encoding of text."""

from itertools import groupby

_DIGITS = "0123456789"


def encode(text):
    for char in text:
        if char in _DIGITS:
            raise ValueError("cannot encode the digit %r" % char)
    return "".join("%d%s" % (sum(1 for _ in run), char) for char, run in groupby(text))


def decode(data):
    pieces = []
    count = 0
    digits = 0
    for char in data:
        if char in _DIGITS:
            if digits == 0 and char == "0":
                raise ValueError("a count cannot start with 0")
            count = int(char)
            digits += 1
        else:
            if digits == 0:
                raise ValueError("%r has no count" % char)
            pieces.append(char * count)
            count = 0
            digits = 0
    if digits:
        raise ValueError("a count at the end has no character")
    return "".join(pieces)
