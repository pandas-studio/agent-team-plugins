"""Duration strings such as ``1h30m``."""

import re

_COMPONENT = re.compile(r"([0-9]+)([dhms])")
_FACTOR = {"d": 86400, "h": 3600, "m": 60, "s": 1}
_RANK = {"d": 0, "h": 1, "m": 2, "s": 3}
_BLANK = " \t"


def parse_duration(text):
    if not isinstance(text, str):
        raise TypeError("text must be a str, not %s" % type(text).__name__)
    body = text.strip(_BLANK)
    if not body:
        raise ValueError("empty duration")
    total = 0
    previous = -1
    position = 0
    while position < len(body):
        match = _COMPONENT.match(body, position)
        if match is None:
            raise ValueError("cannot read a component at offset %d" % position)
        number, unit = match.groups()
        rank = _RANK[unit]
        if rank < previous:
            raise ValueError("units must go from d to s")
        previous = rank
        total += int(number) * _FACTOR[unit]
        position = match.end()
        while position < len(body) and body[position] in _BLANK:
            position += 1
    return total


def format_duration(seconds):
    if isinstance(seconds, bool) or not isinstance(seconds, int):
        raise TypeError("seconds must be an int, not %s" % type(seconds).__name__)
    if seconds < 0:
        raise ValueError("seconds must not be negative")
    if seconds == 0:
        return "0s"
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    pieces = []
    for count, unit in ((days, "d"), (hours, "h"), (minutes, "m"), (secs, "s")):
        if count:
            pieces.append("%d%s" % (count, unit))
    return "".join(pieces)
