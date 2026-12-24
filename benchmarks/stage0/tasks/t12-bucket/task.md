# Token bucket

Implement `bucket.py` with one class.

## `TokenBucket(capacity, refill_per_second, clock)`

A rate limiter. The bucket holds up to `capacity` tokens, starts full, and
gains `refill_per_second` tokens for each second that passes, in proportion
(half a second gives half as many). It never holds more than `capacity`:
time that passes while the bucket is full adds nothing.

- `capacity` and `refill_per_second` are `int`s of at least 1. Raise
  `TypeError` when one is not an `int` (a `bool` is not accepted) and
  `ValueError` when one is below 1. Values above 1,000,000 are outside this
  task: what happens with them is not specified.
- `clock` is a function without arguments that returns the current time in
  seconds as a number. It never goes backwards. The bucket reads the time
  only by calling `clock`.
- `available()` returns the number of tokens in the bucket now, as a `float`.
- `try_take(n=1)`: when the bucket holds at least `n` tokens now, removes `n`
  and returns `True`. Otherwise it returns `False` and removes nothing.
- `n` is an `int` from 1 to `capacity`. Raise `TypeError` when it is not an
  `int` (a `bool` is not accepted) and `ValueError` when it is below 1 or
  above `capacity`.
