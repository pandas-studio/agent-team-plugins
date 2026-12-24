"""Split one line of comma-separated values."""


def _read_plain(line, position):
    """The plain field that starts at position, and the offset after it."""
    end = position
    while end < len(line) and line[end] != ",":
        if line[end] == '"':
            raise ValueError("double quote in a plain field at offset %d" % end)
        end += 1
    return line[position:end], end


def _read_quoted(line, position):
    """The quoted field whose opening quote is at position, and the offset after it."""
    pieces = []
    index = position + 1
    while True:
        closing = line.find('"', index)
        if closing < 0:
            raise ValueError("the quoted field at offset %d is not closed" % position)
        pieces.append(line[index:closing])
        if line[closing + 1:closing + 2] == '"':
            pieces.append('"')
            index = closing + 2
            continue
        after = closing + 1
        if after < len(line) and line[after] != ",":
            raise ValueError("unexpected character after the quote at offset %d" % closing)
        return "".join(pieces), after


def split_csv_line(line):
    fields = []
    position = 0
    while position < len(line):
        if line[position] == '"':
            value, position = _read_quoted(line, position)
        else:
            value, position = _read_plain(line, position)
        fields.append(value)
        if position < len(line):
            position += 1
    return fields
