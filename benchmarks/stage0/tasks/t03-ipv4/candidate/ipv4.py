"""IPv4 addresses in dotted form."""

_DIGITS = "0123456789"
_LIMIT = 2 ** 32


def parse_ipv4(text):
    if not isinstance(text, str):
        raise TypeError("text must be a str, not %s" % type(text).__name__)
    parts = text.split(".")
    if len(parts) != 4:
        raise ValueError("expected four parts: %r" % text)
    result = 0
    for part in parts:
        if not 1 <= len(part) <= 3 or any(char not in _DIGITS for char in part):
            raise ValueError("bad part %r in %r" % (part, text))
        if part[0] == "0" and part != "0":
            raise ValueError("leading zero in %r" % text)
        octet = int(part)
        if octet > 255:
            raise ValueError("part above 255 in %r" % text)
        result = (result << 8) | octet
    return result


def format_ipv4(value):
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("value must be an int, not %s" % type(value).__name__)
    if not 0 <= value < _LIMIT:
        raise ValueError("value must be from 0 to 2**32 - 1")
    octets = []
    for _ in range(4):
        value, octet = divmod(value, 256)
        octets.append(str(octet))
    return ".".join(reversed(octets))
