"""Merge closed integer intervals."""


def merge_intervals(intervals):
    ordered = sorted(tuple(pair) for pair in intervals)
    for start, end in ordered:
        if start > end:
            raise ValueError("an interval ends before it starts: (%r, %r)" % (start, end))

    result = []
    for start, end in ordered:
        if result and start <= result[-1][1] + 1:
            result[-1] = (result[-1][0], end)
        else:
            result.append((start, end))
    return result
