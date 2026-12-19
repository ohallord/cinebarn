import asyncio
import time
import unittest

from fastapi import HTTPException

from media_manager.web.services import rate_limit as rl


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class TestSlidingWindowLimiter(unittest.TestCase):
    def test_blocks_after_max_then_frees_after_window(self):
        c = Clock()
        lim = rl.SlidingWindowLimiter(3, 10, clock=c)
        self.assertEqual([lim.hit("k") for _ in range(3)], [0, 0, 0])
        c.t += 4
        retry = lim.hit("k")
        self.assertAlmostEqual(retry, 6, places=3)
        self.assertEqual(lim.hit("other"), 0)  # keys are independent
        c.t += 6.1
        self.assertEqual(lim.hit("k"), 0)

    def test_blocked_hits_are_not_recorded(self):
        c = Clock()
        lim = rl.SlidingWindowLimiter(1, 10, clock=c)
        lim.hit("k")
        for _ in range(50):
            lim.hit("k")
        c.t += 10.1
        self.assertEqual(lim.hit("k"), 0)  # waiting out Retry-After always works

    def test_key_table_is_bounded(self):
        c = Clock()
        lim = rl.SlidingWindowLimiter(1, 10, max_keys=10, clock=c)
        for i in range(100):
            lim.hit(f"k{i}")
        self.assertLessEqual(len(lim._events), 10)
        c.t += 11
        for i in range(100):
            lim.hit(f"n{i}")
        self.assertLessEqual(len(lim._events), 10)

    def test_enforce_raises_429_with_retry_after(self):
        lim = rl.SlidingWindowLimiter(1, 30)
        rl.enforce(lim, "k")
        with self.assertRaises(HTTPException) as cm:
            rl.enforce(lim, "k")
        self.assertEqual(cm.exception.status_code, 429)
        self.assertGreaterEqual(int(cm.exception.headers["Retry-After"]), 1)

    def test_reset(self):
        lim = rl.SlidingWindowLimiter(1, 30)
        lim.hit("k")
        lim.reset()
        self.assertEqual(lim.hit("k"), 0)

    def test_pad_to_floor(self):
        async def go():
            t0 = time.monotonic()
            await rl.pad_to_floor(t0, 0.2, jitter_seconds=0)
            return time.monotonic() - t0
        self.assertGreaterEqual(asyncio.run(go()), 0.19)

    def test_pad_does_nothing_when_already_slow(self):
        async def go():
            t0 = time.monotonic() - 5
            s = time.monotonic()
            await rl.pad_to_floor(t0, 0.2, jitter_seconds=0)
            return time.monotonic() - s
        self.assertLess(asyncio.run(go()), 0.1)


if __name__ == "__main__":
    unittest.main()
