# Least recently used cache

Implement `lru.py` with one class.

## `LRUCache(capacity)`

A mapping that holds at most `capacity` keys. A key is "used" when it is put
or read with `get`.

- `LRUCache(capacity)`: `capacity` is an `int` of at least 1. Raise `TypeError`
  when it is not an `int` (a `bool` is not accepted) and `ValueError` when it
  is below 1.
- `put(key, value)`: stores the value and marks the key as the most recently
  used. When the key is new and the cache is full, the least recently used key
  is removed first. Replacing the value of a key that is already there never
  removes another key.
- `get(key, default=None)`: returns the stored value and marks the key as the
  most recently used. For a missing key it returns `default` and changes
  nothing. A stored value may be `None`.
- `delete(key)`: removes the key and returns `True`, or returns `False` when
  the key is missing.
- `key in cache`: tells whether the key is there. It does not count as a use.
- `len(cache)`: the number of keys.
- `keys()`: a list of the keys from the least to the most recently used.
