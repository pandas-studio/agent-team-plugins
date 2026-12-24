"""Flatten nested lists and tuples."""

_OPENED = (list, tuple)


def flatten(value, depth=None):
    if not isinstance(value, _OPENED):
        raise TypeError("value must be a list or a tuple, not %s" % type(value).__name__)
    if depth is not None:
        if isinstance(depth, bool) or not isinstance(depth, int):
            raise TypeError("depth must be None or an int, not %s" % type(depth).__name__)
        if depth < 0:
            raise ValueError("depth must not be negative")

    output = []
    pending = [(item, 0) for item in reversed(value)]
    while pending:
        item, level = pending.pop()
        if isinstance(item, _OPENED) and (depth is None or level < depth):
            for child in reversed(item):
                pending.append((child, level + 1))
        else:
            output.append(item)
    return output
