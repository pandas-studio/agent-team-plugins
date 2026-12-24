"""A buffer that keeps the newest items."""

from collections import deque


class RingBuffer:
    def __init__(self, capacity):
        if isinstance(capacity, bool) or not isinstance(capacity, int):
            raise TypeError("capacity must be an int, not %s" % type(capacity).__name__)
        if capacity < 1:
            raise ValueError("capacity must be at least 1")
        self._capacity = capacity
        self._items = deque(maxlen=capacity)

    def append(self, item):
        self._items.append(item)

    def pop_oldest(self):
        if not self._items:
            raise IndexError("pop from an empty buffer")
        return self._items.popleft()

    def is_full(self):
        return len(self._items) == self._capacity

    def __len__(self):
        return len(self._items)

    def __iter__(self):
        return iter(list(self._items))

    def __getitem__(self, index):
        if isinstance(index, bool) or not isinstance(index, int):
            raise TypeError("index must be an int, not %s" % type(index).__name__)
        size = len(self._items)
        if not -size <= index < size:
            raise IndexError("index %d is out of range" % index)
        return self._items[index]
