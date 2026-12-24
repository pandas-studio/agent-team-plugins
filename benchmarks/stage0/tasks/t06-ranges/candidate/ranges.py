"""Short form for sets of non-negative integers."""

_DIGITS = frozenset("0123456789")


def summarize(numbers):
    ordered = sorted(set(numbers))
    if ordered and ordered[0] < 0:
        raise ValueError("cannot write the negative number %d" % ordered[0])
    parts = []
    run_start = previous = None
    for number in ordered:
        if previous is not None and number == previous + 1:
            previous = number
            continue
        if previous is not None:
            parts.append(_write(run_start, previous))
        run_start = previous = number
    if previous is not None:
        parts.append(_write(run_start, previous))
    return ",".join(parts)


def _write(first, last):
    return str(first) if first == last else "%d-%d" % (first, last)


def _number(token):
    if not token or not set(token) <= _DIGITS:
        raise ValueError("not a number: %r" % token)
    if len(token) > 1 and token[0] == "0":
        raise ValueError("leading zero: %r" % token)
    return int(token)


def expand(text):
    numbers = []
    if not text:
        return numbers
    for part in text.split(","):
        pieces = part.split("-")
        if len(pieces) == 1:
            first = last = _number(pieces[0])
        elif len(pieces) == 2:
            first, last = _number(pieces[0]), _number(pieces[1])
            if first >= last:
                raise ValueError("range does not go up: %r" % part)
        else:
            raise ValueError("bad part: %r" % part)
        if numbers and first <= numbers[-1]:
            raise ValueError("part out of order: %r" % part)
        numbers.extend(range(first, last + 1))
    return numbers
