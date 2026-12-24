"""Integers in base 62."""


def _digit(value):
    if value < 10:
        return chr(ord("0") + value)
    if value < 36:
        return chr(ord("A") + value - 10)
    return chr(ord("a") + value - 36)


def _value(char):
    if "0" <= char <= "9":
        return ord(char) - ord("0")
    if "A" <= char <= "Z":
        return ord(char) - ord("A") + 10
    if "a" <= char <= "z":
        return ord(char) - ord("a") + 36
    raise ValueError("not a base 62 digit: %r" % char)


def encode(number):
    if isinstance(number, bool) or not isinstance(number, int):
        raise TypeError("number must be an int, not %s" % type(number).__name__)
    if number < 0:
        raise ValueError("cannot encode the negative number %d" % number)
    text = ""
    while True:
        number, rest = divmod(number, 62)
        text = _digit(rest) + text
        if number == 0:
            return text


def decode(text):
    if not isinstance(text, str):
        raise TypeError("text must be a str, not %s" % type(text).__name__)
    if not text:
        raise ValueError("empty text")
    if text[0] == "0" and text != "0":
        raise ValueError("leading zero in %r" % text)
    total = 0
    for char in text:
        total = total * 62 + _value(char)
    return total
