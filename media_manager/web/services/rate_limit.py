"""
Small in-process helpers in front of the code endpoints (forgot-password, verify-2fa,
reset-password).

- SlidingWindowLimiter: at most N hits per window per key. It is per process (per pod):
  with R replicas the effective ceiling is R times higher. That is acceptable because the
  hard limits (5 guesses per code, 5 codes per user per 10 minutes) live in the database
  and are shared; this only blunts floods and spares the database from write load.
  Callers count every request, so a flood of unknown usernames or tokens is stopped
  before it reaches the database.
- pad_to_floor: sleeps so a handler never answers faster than a minimum, which hides the
  difference in database work between a known and an unknown username.
"""
import asyncio
import random
import time
from collections import deque
from typing import Callable, Deque, Dict

from fastapi import HTTPException


class SlidingWindowLimiter:
    def __init__(self, max_events: int, window_seconds: float, max_keys: int = 10000,
                 clock: Callable[[], float] = time.monotonic):
        self.max_events = max_events
        self.window = window_seconds
        self.max_keys = max_keys
        self._clock = clock
        self._events: Dict[str, Deque[float]] = {}

    def hit(self, key: str) -> float:
        """Record a hit. Returns 0 if allowed, else the seconds until a slot frees up
        (a blocked hit is not recorded, so waiting out Retry-After always works)."""
        now = self._clock()
        q = self._events.get(key)
        if q is None:
            if len(self._events) >= self.max_keys:
                self._evict(now)
            q = self._events[key] = deque()
        while q and now - q[0] >= self.window:
            q.popleft()
        if len(q) >= self.max_events:
            return max(self.window - (now - q[0]), 0.001)
        q.append(now)
        return 0.0

    def _evict(self, now: float) -> None:
        for k in [k for k, q in self._events.items() if not q or now - q[-1] >= self.window]:
            del self._events[k]
        if len(self._events) >= self.max_keys:  # still full of live keys: drop the oldest half
            for k in list(self._events)[: self.max_keys // 2]:
                del self._events[k]

    def reset(self) -> None:
        self._events.clear()


def enforce(limiter: SlidingWindowLimiter, key: str) -> None:
    retry = limiter.hit(key)
    if retry:
        raise HTTPException(status_code=429, detail="Too many requests. Try again shortly.",
                            headers={"Retry-After": str(max(1, int(retry + 0.999)))})


async def pad_to_floor(started: float, floor_seconds: float, jitter_seconds: float = 0.05) -> None:
    """Sleep until `floor_seconds` (+ a little jitter) have passed since `started`."""
    target = floor_seconds + random.uniform(0, jitter_seconds)
    remaining = target - (time.monotonic() - started)
    if remaining > 0:
        await asyncio.sleep(remaining)
