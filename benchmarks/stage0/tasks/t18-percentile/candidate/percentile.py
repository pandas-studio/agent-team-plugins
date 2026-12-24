"""Percentiles by the nearest-rank method."""


def percentile(values, p):
    if isinstance(p, bool) or not isinstance(p, int):
        raise TypeError("p must be an int, not %s" % type(p).__name__)
    if not 0 <= p <= 100:
        raise ValueError("p must be from 0 to 100, got %d" % p)
    ordered = sorted(values)
    if not ordered:
        raise ValueError("cannot take a percentile of no values")
    index = p * len(ordered) // 100
    return ordered[min(index, len(ordered) - 1)]
