"""The largest value of each window."""


def rolling_max(values, window):
    if isinstance(window, bool) or not isinstance(window, int):
        raise TypeError("window must be an int, not %s" % type(window).__name__)
    if window < 1:
        raise ValueError("window must be at least 1")
    count = len(values)
    if window > count:
        return []

    # Cut the values into blocks of `window`. A window covers the end of one
    # block and the start of the next, so its largest value is the larger of
    # "largest from here to the end of my block" and "largest from the start
    # of that block to there".
    to_block_end = [None] * count
    from_block_start = [None] * count
    for index in range(count):
        if index % window == 0:
            from_block_start[index] = values[index]
        else:
            from_block_start[index] = max(from_block_start[index - 1], values[index])
    for index in range(count - 1, -1, -1):
        if index == count - 1 or (index + 1) % window == 0:
            to_block_end[index] = values[index]
        else:
            to_block_end[index] = max(to_block_end[index + 1], values[index])

    return [max(to_block_end[start], from_block_start[start + window - 1])
            for start in range(count - window + 1)]
