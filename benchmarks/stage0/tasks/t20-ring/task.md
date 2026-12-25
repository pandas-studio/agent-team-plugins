# Ring buffer

Implement `ring.py` with one class.

## `RingBuffer(capacity)`

Holds the last `capacity` items that were appended.

- `RingBuffer(capacity)`: `capacity` is an `int` of at least 1. Raise
  `TypeError` when it is not an `int` (a `bool` is not accepted) and
  `ValueError` when it is below 1. A capacity above 1,000,000 is outside this
  task: what happens with it is not specified.
- `append(item)`: adds `item` as the newest. When the buffer is full, the
  oldest item is dropped first.
- `pop_oldest()`: removes the oldest item and returns it. Raise `IndexError`
  when the buffer is empty.
- `len(buffer)`: the number of items held.
- `is_full()`: `True` when the buffer holds `capacity` items.
- Iterating gives the items from the oldest to the newest and does not change
  the buffer.
- `buffer[index]`: `0` is the oldest item, `1` the next, and so on. A negative
  index counts from the newest: `-1` is the newest. Raise `IndexError` when
  there is no such item and `TypeError` when `index` is not an `int` (a `bool`
  and a slice are not accepted).
- Any object may be an item, `None` included.
