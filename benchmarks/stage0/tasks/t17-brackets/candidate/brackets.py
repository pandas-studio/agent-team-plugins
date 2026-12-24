"""Find the first unbalanced bracket."""

_OPENING = "([{"
_CLOSING = ")]}"


def first_unbalanced(text):
    if not isinstance(text, str):
        raise TypeError("text must be a str, not %s" % type(text).__name__)
    open_positions = []
    for position, character in enumerate(text):
        if character in _OPENING:
            open_positions.append(position)
        elif character in _CLOSING:
            if not open_positions:
                return position
            opener = text[open_positions[-1]]
            if _OPENING.index(opener) != _CLOSING.index(character):
                return position
            open_positions.pop()
    if open_positions:
        return open_positions[0]
    return -1
