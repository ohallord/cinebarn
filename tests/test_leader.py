import asyncio
import itertools
import os
import unittest
from unittest.mock import AsyncMock, patch

from media_manager.web.services import leader
from tests.pg_fixture import LocalPostgres, requires_postgres


_ids = itertools.count(1)


class FakeBackend:
    """In-memory lock table shared by every Leader built on it (stands in for Postgres)."""

    def __init__(self, table=None):
        self.table = table if table is not None else {}
        self.alive = True

    async def try_acquire(self, key):
        if key in self.table:
            return None
        token = next(_ids)
        self.table[key] = token
        return (key, token)

    async def is_alive(self, handle):
        return self.alive and self.table.get(handle[0]) == handle[1]

    async def release(self, handle):
        if self.table.get(handle[0]) == handle[1]:
            del self.table[handle[0]]


def run(coro):
    return asyncio.run(coro)


class TestLeader(unittest.TestCase):
    def test_only_one_of_two_contenders_leads(self):
        table = {}
        a, b = leader.Leader(FakeBackend(table)), leader.Leader(FakeBackend(table))

        async def go():
            async with a.leadership("sync") as la, b.leadership("sync") as lb:
                return la, lb
        self.assertEqual(run(go()), (True, False))

    def test_leadership_is_held_across_ticks(self):
        a = leader.Leader(FakeBackend())

        async def go():
            out = []
            for _ in range(3):
                async with a.leadership("sync") as ok:
                    out.append(ok)
            return out
        self.assertEqual(run(go()), [True, True, True])

    def test_fails_over_when_holder_releases(self):
        table = {}
        a, b = leader.Leader(FakeBackend(table)), leader.Leader(FakeBackend(table))

        async def go():
            async with a.leadership("sync") as la:
                pass
            async with b.leadership("sync") as lb1:
                pass
            await a.release("sync")
            async with b.leadership("sync") as lb2:
                pass
            return la, lb1, lb2
        self.assertEqual(run(go()), (True, False, True))

    def test_fails_over_when_holder_connection_dies(self):
        table = {}
        backend_a = FakeBackend(table)
        a, b = leader.Leader(backend_a), leader.Leader(FakeBackend(table))

        async def go():
            async with a.leadership("sync") as la:
                pass
            table.clear()  # server dropped the dead session's lock
            async with b.leadership("sync") as lb:
                pass
            async with a.leadership("sync") as la2:  # a notices it lost the lock
                pass
            return la, lb, la2
        self.assertEqual(run(go()), (True, True, False))

    def test_names_are_independent(self):
        a = leader.Leader(FakeBackend())

        async def go():
            async with a.leadership("one") as x, a.leadership("two") as y:
                return x, y
        self.assertEqual(run(go()), (True, True))

    def test_hold_false_releases_on_exit(self):
        table = {}
        a, b = leader.Leader(FakeBackend(table)), leader.Leader(FakeBackend(table))

        async def go():
            async with a.leadership("job", hold=False) as la:
                async with b.leadership("job", hold=False) as lb:
                    pass
            async with b.leadership("job", hold=False) as lb2:
                pass
            return la, lb, lb2
        self.assertEqual(run(go()), (True, False, True))

    def test_backend_error_means_not_leader(self):
        backend = FakeBackend()
        backend.try_acquire = AsyncMock(side_effect=OSError("db down"))
        a = leader.Leader(backend)

        async def go():
            async with a.leadership("sync") as ok:
                return ok
        self.assertFalse(run(go()))

    def test_still_leader(self):
        table = {}
        backend = FakeBackend(table)
        a = leader.Leader(backend)

        async def go():
            before = await a.still_leader("job")  # never acquired
            async with a.leadership("job"):
                during = await a.still_leader("job")
            table.clear()  # lock lost
            after = await a.still_leader("job")
            again = await a.still_leader("job")
            return before, during, after, again
        self.assertEqual(run(go()), (False, True, False, False))

    def test_still_leader_survives_backend_errors_as_false(self):
        backend = FakeBackend()
        a = leader.Leader(backend)

        async def go():
            async with a.leadership("job"):
                pass
            backend.is_alive = AsyncMock(side_effect=OSError("down"))
            return await a.still_leader("job")
        self.assertFalse(run(go()))

    def test_module_still_leader(self):
        leader.set_leader(leader.Leader(FakeBackend()))
        try:
            async def go():
                async with leader.leadership("m"):
                    return await leader.still_leader("m")
            self.assertTrue(run(go()))
        finally:
            leader.set_leader(None)

    def test_keepalive_settings_cover_a_silent_drop_in_about_a_minute(self):
        k = leader.KEEPALIVE_SETTINGS
        total = int(k["tcp_keepalives_idle"]) + int(k["tcp_keepalives_interval"]) * int(k["tcp_keepalives_count"])
        self.assertLessEqual(total, 90)

    def test_release_all(self):
        table = {}
        a = leader.Leader(FakeBackend(table))

        async def go():
            async with a.leadership("x"):
                pass
            async with a.leadership("y"):
                pass
            await a.release_all()
        run(go())
        self.assertEqual(table, {})

    def test_lock_key_is_stable_and_distinct(self):
        self.assertEqual(leader.lock_key("a"), leader.lock_key("a"))
        self.assertNotEqual(leader.lock_key("a"), leader.lock_key("b"))
        self.assertLess(abs(leader.lock_key("a")), 2 ** 63)

    def test_sqlite_is_always_leader(self):
        a = leader.Leader(leader.AlwaysLeaderBackend())

        async def go():
            async with a.leadership("sync") as x, a.leadership("sync") as y:
                return x, y
        self.assertEqual(run(go()), (True, True))

    def test_module_leadership_uses_default_backend(self):
        leader.set_leader(leader.Leader(FakeBackend()))
        try:
            async def go():
                async with leader.leadership("m") as ok:
                    return ok
            self.assertTrue(run(go()))
        finally:
            leader.set_leader(None)

    def test_default_leader_is_always_on_sqlite(self):
        leader.set_leader(None)
        with patch.object(leader, "USE_POSTGRES", False):
            self.assertIsInstance(leader.get_leader().backend, leader.AlwaysLeaderBackend)
        leader.set_leader(None)


class TestSchedulersRespectLeadership(unittest.TestCase):
    """Each loop body runs only on the leader; the tick still sleeps either way."""

    def _loop(self, scheduler, module, body_name, is_leader, patches=()):
        class FakeLeadership:
            def __init__(self, ok):
                self.ok = ok
                self.names = []

            def __call__(self, name, hold=True):
                self.names.append(name)
                ok = self.ok

                class CM:
                    async def __aenter__(s):
                        return ok

                    async def __aexit__(s, *a):
                        return False
                return CM()

        fake = FakeLeadership(is_leader)
        sleeps = {"n": 0}

        async def fake_sleep(_):
            sleeps["n"] += 1
            if sleeps["n"] > 3:
                raise asyncio.CancelledError

        body = AsyncMock()

        async def go():
            with patch.object(module, "leadership", fake), \
                 patch.object(module.asyncio, "sleep", fake_sleep), \
                 patch.object(module, body_name, body):
                try:
                    await scheduler()
                except asyncio.CancelledError:
                    pass
        run(go())
        return body, fake

    def test_metadata_sync(self):
        from media_manager.web.services import metadata_sync as m
        body, fake = self._loop(m.weekly_metadata_sync_scheduler, m, "run_metadata_sync", True)
        self.assertTrue(body.await_count >= 1)
        self.assertEqual(set(fake.names), {"metadata_sync"})
        body, _ = self._loop(m.weekly_metadata_sync_scheduler, m, "run_metadata_sync", False)
        body.assert_not_awaited()

    def test_log_retention(self):
        from media_manager.web.services import log_retention as m
        body, fake = self._loop(m.log_retention_scheduler, m, "run_sweep", True)
        self.assertTrue(body.await_count >= 1)
        self.assertEqual(set(fake.names), {"log_retention"})
        body, _ = self._loop(m.log_retention_scheduler, m, "run_sweep", False)
        body.assert_not_awaited()

    def test_request_notify(self):
        from media_manager.web.services import request_notify as m
        body, fake = self._loop(m.request_notify_scheduler, m, "run_request_notifications", True)
        self.assertTrue(body.await_count >= 1)
        self.assertEqual(set(fake.names), {"request_notify"})
        body, _ = self._loop(m.request_notify_scheduler, m, "run_request_notifications", False)
        body.assert_not_awaited()

    def test_playback_sync(self):
        from media_manager.web.services import playback_sync as m
        with patch("media_manager.features.is_enabled", AsyncMock(return_value=True)):
            body, fake = self._loop(m.playback_sync_scheduler, m, "run_playback_sync", True)
            self.assertTrue(body.await_count >= 1)
            self.assertEqual(set(fake.names), {"playback_sync"})
            body, _ = self._loop(m.playback_sync_scheduler, m, "run_playback_sync", False)
            body.assert_not_awaited()

    def test_transcode_housekeeping(self):
        from media_manager.web.services import transcode_scheduler as m
        eff = {"transcode": True, "downloads": True}
        with patch("media_manager.features.effective", AsyncMock(return_value=eff)):
            body, fake = self._loop(m.transcode_scheduler, m, "run_transcode_housekeeping", True)
            self.assertTrue(body.await_count >= 1)
            self.assertEqual(set(fake.names), {"housekeeping"})
            body, _ = self._loop(m.transcode_scheduler, m, "run_transcode_housekeeping", False)
            body.assert_not_awaited()


@requires_postgres
class TestPostgresAdvisoryLockIntegration(unittest.TestCase):
    """Real pg_try_advisory_lock against a throwaway local instance."""

    @classmethod
    def setUpClass(cls):
        cls.pg = LocalPostgres()
        cls.uri = cls.pg.uri

    @classmethod
    def tearDownClass(cls):
        cls.pg.stop()

    def test_exclusion_failover_and_crash_release(self):
        async def go():
            a = leader.Leader(leader.PostgresAdvisoryBackend(self.uri))
            b = leader.Leader(leader.PostgresAdvisoryBackend(self.uri))
            res = []
            async with a.leadership("sync") as x:
                res.append(x)
            async with b.leadership("sync") as y:
                res.append(y)
            await a.release("sync")
            async with b.leadership("sync") as z:
                res.append(z)
            # the holder's connection dying (process crash) frees the lock
            handle = b._held["sync"]
            await handle.conn.invalidate()
            async with a.leadership("sync") as w:
                res.append(w)
            async with b.leadership("sync") as v:  # b notices it lost the lock
                res.append(v)
            await a.release_all()
            await b.release_all()
            return res
        self.assertEqual(run(go()), [True, False, True, True, False])

    def test_lock_connection_has_server_side_keepalives_and_still_leader_tracks_it(self):
        from sqlalchemy import text

        async def go():
            a = leader.Leader(leader.PostgresAdvisoryBackend(self.uri))
            async with a.leadership("ka") as ok:
                conn = a._held["ka"].conn
                shown = [(await conn.execute(text(f"SHOW {k}"))).scalar() for k in leader.KEEPALIVE_SETTINGS]
            alive = await a.still_leader("ka")
            await a._held["ka"].conn.invalidate()
            lost = await a.still_leader("ka")
            await a.release_all()
            return ok, shown, alive, lost
        ok, shown, alive, lost = run(go())
        self.assertTrue(ok)
        self.assertEqual(shown, ["30", "10", "3"])
        self.assertTrue(alive)
        self.assertFalse(lost)


if __name__ == "__main__":
    unittest.main()
