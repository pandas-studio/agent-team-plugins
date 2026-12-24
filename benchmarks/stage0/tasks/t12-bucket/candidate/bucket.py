"""A token bucket rate limiter."""


class TokenBucket:
    def __init__(self, capacity, refill_per_second, clock):
        for name, value in (("capacity", capacity), ("refill_per_second", refill_per_second)):
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError("%s must be an int, not %s" % (name, type(value).__name__))
            if value < 1:
                raise ValueError("%s must be at least 1" % name)
        self._capacity = capacity
        self._rate = refill_per_second
        self._clock = clock
        self._tokens = float(capacity)
        self._stamp = clock()

    def _refill(self):
        now = self._clock()
        self._tokens += (now - self._stamp) * self._rate
        self._stamp = now

    def available(self):
        self._refill()
        return float(min(self._tokens, self._capacity))

    def try_take(self, n=1):
        if isinstance(n, bool) or not isinstance(n, int):
            raise TypeError("n must be an int, not %s" % type(n).__name__)
        if n < 1 or n > self._capacity:
            raise ValueError("n must be from 1 to %d" % self._capacity)
        self._refill()
        if self._tokens < n:
            return False
        self._tokens -= n
        return True
