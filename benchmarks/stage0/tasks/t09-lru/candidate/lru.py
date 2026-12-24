"""A cache that drops the least recently used key."""

_MISSING = object()


class LRUCache:
    """Keys live in a dict; its insertion order is the order of use."""

    def __init__(self, capacity):
        if isinstance(capacity, bool) or not isinstance(capacity, int):
            raise TypeError("capacity must be an int, not %s" % type(capacity).__name__)
        if capacity < 1:
            raise ValueError("capacity must be at least 1")
        self._capacity = capacity
        self._items = {}

    def put(self, key, value):
        if len(self._items) >= self._capacity:
            del self._items[next(iter(self._items))]
        self._items.pop(key, None)
        self._items[key] = value

    def get(self, key, default=None):
        value = self._items.pop(key, _MISSING)
        if value is _MISSING:
            return default
        self._items[key] = value
        return value

    def delete(self, key):
        return self._items.pop(key, _MISSING) is not _MISSING

    def keys(self):
        return list(self._items)

    def __contains__(self, key):
        return key in self._items

    def __len__(self):
        return len(self._items)
