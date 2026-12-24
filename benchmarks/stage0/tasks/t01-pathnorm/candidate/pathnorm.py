"""Simplify a slash-separated path."""


def normalize(path):
    if not isinstance(path, str):
        raise TypeError("path must be a str, not %s" % type(path).__name__)
    if not path:
        raise ValueError("cannot normalise an empty path")
    rooted = path[0] == "/"
    stack = []
    for name in path.split("/"):
        if name in ("", "."):
            continue
        if name != "..":
            stack.append(name)
        elif stack and stack[-1] != "..":
            del stack[-1]
        elif not rooted:
            stack.append(name)
    if rooted:
        return "/" + "/".join(stack)
    if not stack:
        return "."
    return "/".join(stack)
