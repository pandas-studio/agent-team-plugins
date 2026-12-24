"""A token bucket rate limiter."""


class TokenBucket:
    def __init__(self, capacity, refill_per_second, clock):
        raise NotImplementedError
