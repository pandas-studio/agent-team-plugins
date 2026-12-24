"""Greedy word wrap."""


def wrap(text, width):
    if width < 1:
        raise ValueError("width must be at least 1, got %r" % (width,))
    lines = []
    current = ""
    for word in text.split(" "):
        if not word:
            continue
        if not current:
            current = word
        elif len(current) + len(word) <= width:
            current += " " + word
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines
