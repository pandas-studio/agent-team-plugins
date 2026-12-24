"""Split a range into chunks that may overlap."""


def _require_int(name, value):
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("%s must be an int, not %s" % (name, type(value).__name__))


def chunk_ranges(total, size, overlap=0):
    _require_int("total", total)
    _require_int("size", size)
    _require_int("overlap", overlap)
    if total < 0:
        raise ValueError("total must not be negative")
    if size <= 0:
        raise ValueError("size must be positive")
    if overlap < 0 or overlap >= size:
        raise ValueError("overlap must be at least 0 and below size")

    ranges = []
    start = 0
    while start < total:
        end = start + size
        if end >= total:
            ranges.append((start, total))
            break
        ranges.append((start, end))
        start += size - overlap
    return ranges
