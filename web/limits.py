"""A small in-memory rate limiter: enough for one website process."""

import time
from collections import deque

WINDOW = 60.0  # seconds
FORGET_AFTER = 120.0  # a key idle this long (or for a whole window, if longer) is dropped, so memory stays small
MAX_KEYS = 10_000  # past this, the least recently seen key is dropped first


class RateLimiter:
    def __init__(self, limit: int, clock=time.monotonic, max_keys: int = MAX_KEYS, window: float = WINDOW):
        self.limit = limit
        self.window = window
        self.forget_after = max(FORGET_AFTER, window)
        self.max_keys = max_keys
        self.clock = clock
        self._hits = {}  # key -> deque of hit times inside the window
        self._last_sweep = clock()

    def allow(self, key: str) -> bool:
        """Count a request for key; False when it already made `limit` requests in the last `window` seconds."""
        now = self.clock()
        if now - self._last_sweep > self.forget_after:
            self._hits = {k: q for k, q in self._hits.items() if q and now - q[-1] <= self.forget_after}
            self._last_sweep = now
        hits = self._hits.pop(key, None)
        if hits is None:
            hits = deque()
            while len(self._hits) >= self.max_keys:
                del self._hits[next(iter(self._hits))]  # dicts keep order: the first key was seen longest ago
        self._hits[key] = hits  # re-inserted, so it moves to the newest end
        while hits and now - hits[0] >= self.window:
            hits.popleft()
        if len(hits) >= self.limit:
            return False
        hits.append(now)
        return True
