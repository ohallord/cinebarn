"""Log retention: prunes old app_log_events in batches, never touches protected tags."""
import asyncio
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

from sqlalchemy import delete, func, select

from media_manager.database import AsyncSessionLocal
from media_manager.models import AppLogEvent
from media_manager.web.services import log_retention

MARK = "[LRTEST]"
TAGS = (MARK, "[MEDIA_REQUEST]")


def _run(coro):
    return asyncio.run(coro)


async def _seed(old=5, new=3, old_requests=2):
    now = datetime.utcnow()
    async with AsyncSessionLocal() as db:
        await db.execute(delete(AppLogEvent).where(AppLogEvent.message.like("lrtest%")))
        for _ in range(old):
            db.add(AppLogEvent(level="INFO", event_tag=MARK, message="lrtest old", created_at=now - timedelta(days=200)))
        for _ in range(new):
            db.add(AppLogEvent(level="INFO", event_tag=MARK, message="lrtest new", created_at=now - timedelta(days=1)))
        for _ in range(old_requests):
            db.add(AppLogEvent(level="INFO", event_tag="[MEDIA_REQUEST]", message="lrtest request", created_at=now - timedelta(days=400)))
        await db.commit()


async def _count(tag=None):
    async with AsyncSessionLocal() as db:
        q = select(func.count()).select_from(AppLogEvent).where(AppLogEvent.message.like("lrtest%"))
        if tag:
            q = q.where(AppLogEvent.event_tag == tag)
        return (await db.execute(q)).scalar()


async def _cleanup():
    async with AsyncSessionLocal() as db:
        await db.execute(delete(AppLogEvent).where(AppLogEvent.message.like("lrtest%")))
        await db.commit()


class TestPruneLogs(unittest.TestCase):
    def tearDown(self):
        _run(_cleanup())

    def test_dry_run_counts_but_deletes_nothing(self):
        _run(_seed())
        async def go():
            async with AsyncSessionLocal() as db:
                return await log_retention.prune_logs(db, days=90, dry_run=True)
        self.assertEqual(_run(go()), 5)
        self.assertEqual(_run(_count()), 10)

    def test_apply_deletes_old_rows_in_batches_and_keeps_new(self):
        _run(_seed())
        async def go():
            async with AsyncSessionLocal() as db:
                return await log_retention.prune_logs(db, days=90, dry_run=False, batch_size=2)
        self.assertEqual(_run(go()), 5)
        self.assertEqual(_run(_count(MARK)), 3)

    def test_media_request_rows_are_never_deleted(self):
        _run(_seed())
        async def go():
            async with AsyncSessionLocal() as db:
                await log_retention.prune_logs(db, days=1, dry_run=False)
        _run(go())
        self.assertEqual(_run(_count("[MEDIA_REQUEST]")), 2)

    def test_days_zero_or_negative_is_disabled(self):
        _run(_seed())
        async def go(d):
            async with AsyncSessionLocal() as db:
                return await log_retention.prune_logs(db, days=d, dry_run=False)
        self.assertEqual(_run(go(0)), 0)
        self.assertEqual(_run(go(-5)), 0)
        self.assertEqual(_run(_count()), 10)


class TestSettings(unittest.TestCase):
    def test_defaults_are_dry_run_90_days(self):
        with patch.dict("os.environ", {}, clear=True):
            s = log_retention.load_settings()
        self.assertEqual((s["days"], s["dry_run"]), (90, True))

    def test_env_overrides(self):
        env = {"LOG_RETENTION_DAYS": "30", "LOG_RETENTION_DRY_RUN": "false"}
        with patch.dict("os.environ", env, clear=True):
            s = log_retention.load_settings()
        self.assertEqual((s["days"], s["dry_run"]), (30, False))

    def test_bad_days_falls_back_to_default(self):
        with patch.dict("os.environ", {"LOG_RETENTION_DAYS": "abc"}, clear=True):
            self.assertEqual(log_retention.load_settings()["days"], 90)


class TestSweep(unittest.TestCase):
    def tearDown(self):
        _run(_cleanup())

    def test_sweep_uses_settings_and_reports(self):
        _run(_seed())
        env = {"LOG_RETENTION_DAYS": "90", "LOG_RETENTION_DRY_RUN": "false"}
        with patch.dict("os.environ", env, clear=True):
            n = _run(log_retention.run_sweep())
        self.assertGreaterEqual(n, 5)
        self.assertEqual(_run(_count(MARK)), 3)

    def test_scheduler_survives_a_failed_sweep(self):
        calls = {"n": 0}
        async def boom():
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("db down")
            raise asyncio.CancelledError
        async def fast_sleep(_):
            return None
        async def go():
            with patch.object(log_retention, "run_sweep", boom), patch.object(log_retention.asyncio, "sleep", fast_sleep):
                with self.assertRaises(asyncio.CancelledError):
                    await log_retention.log_retention_scheduler()
        _run(go())
        self.assertEqual(calls["n"], 2)

    def test_first_sweep_runs_after_startup_delay_not_a_full_interval(self):
        sleeps = []
        async def rec_sleep(n):
            sleeps.append(n)
        async def stop():
            raise asyncio.CancelledError
        async def go():
            with patch.object(log_retention, "run_sweep", stop), patch.object(log_retention.asyncio, "sleep", rec_sleep):
                with self.assertRaises(asyncio.CancelledError):
                    await log_retention.log_retention_scheduler()
        _run(go())
        self.assertEqual(sleeps, [log_retention.LOG_RETENTION_STARTUP_DELAY_SECONDS])
        self.assertLess(log_retention.LOG_RETENTION_STARTUP_DELAY_SECONDS, log_retention.LOG_RETENTION_INTERVAL_SECONDS)


class TestAuthChallengePurgeFromLeaderTick(unittest.TestCase):
    def test_purge_is_forced_and_failures_are_swallowed(self):
        from unittest.mock import AsyncMock
        from media_manager.web.services import auth_challenges
        with patch.object(auth_challenges, "purge_expired", AsyncMock()) as purge:
            _run(log_retention.purge_auth_challenges())
        self.assertTrue(purge.await_args.kwargs["force"])
        with patch.object(auth_challenges, "purge_expired", AsyncMock(side_effect=RuntimeError("db"))):
            _run(log_retention.purge_auth_challenges())  # must not raise

    def test_scheduler_tick_purges_when_leader(self):
        from unittest.mock import AsyncMock
        with patch.object(log_retention, "run_sweep", AsyncMock()), \
             patch.object(log_retention, "purge_auth_challenges", AsyncMock()) as purge, \
             patch.object(log_retention.asyncio, "sleep", AsyncMock(side_effect=[None, asyncio.CancelledError()])):
            with self.assertRaises(asyncio.CancelledError):
                _run(log_retention.log_retention_scheduler())
        purge.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
