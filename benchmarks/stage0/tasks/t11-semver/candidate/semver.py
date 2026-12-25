"""Order two semantic versions."""

_DIGITS = set("0123456789")
_IDENTIFIER = _DIGITS | set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz-")


def _number(text):
    if not text or not set(text) <= _DIGITS:
        raise ValueError("not a number: %r" % text)
    if len(text) > 1 and text[0] == "0":
        raise ValueError("leading zero: %r" % text)
    return int(text)


def _split(version):
    if not isinstance(version, str):
        raise TypeError("a version must be a str, not %s" % type(version).__name__)
    core, dash, prerelease = version.partition("-")
    parts = core.split(".")
    if len(parts) != 3:
        raise ValueError("expected MAJOR.MINOR.PATCH: %r" % version)
    numbers = tuple(_number(part) for part in parts)
    keys = []
    if dash:
        for identifier in prerelease.split("."):
            if not identifier or not set(identifier) <= _IDENTIFIER:
                raise ValueError("bad pre-release identifier: %r" % version)
            if set(identifier) <= _DIGITS:
                if len(identifier) > 1 and identifier[0] == "0":
                    raise ValueError("leading zero: %r" % version)
                keys.append((0, identifier))
            else:
                keys.append((1, identifier))
    return numbers, keys


def compare_versions(a, b):
    left, left_pre = _split(a)
    right, right_pre = _split(b)
    if left != right:
        return -1 if left < right else 1
    if bool(left_pre) != bool(right_pre):
        return 1 if not left_pre else -1
    if left_pre == right_pre:
        return 0
    return -1 if left_pre < right_pre else 1
