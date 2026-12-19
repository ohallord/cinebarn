import asyncio
import os
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from sqlalchemy import delete

from media_manager import features
from media_manager.database import AsyncSessionLocal
from media_manager.models import IntegrationConfig
from media_manager.web.app import app
from media_manager.web.api.auth import get_admin_user, get_current_active_user, get_current_user
from media_manager.web.services import playback_sync, transcode_scheduler as sched
from fastapi import HTTPException

ADMIN = {"username": "admin", "role": "admin"}


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def _wipe():
    async with AsyncSessionLocal() as db:
        await db.execute(delete(IntegrationConfig).where(IntegrationConfig.service_name == features.FEATURES_SERVICE))
        await db.commit()
    features.invalidate_cache()


class FeatureTestBase(unittest.TestCase):
    def setUp(self):
        self._env = patch.dict(os.environ, {}, clear=False)
        self._env.start()
        os.environ.pop("MM_DISABLED_FEATURES", None)
        run(_wipe())
        self.client = TestClient(app)
        app.dependency_overrides[get_current_user] = lambda: ADMIN
        app.dependency_overrides[get_current_active_user] = lambda: ADMIN
        app.dependency_overrides[get_admin_user] = lambda: ADMIN

    def tearDown(self):
        app.dependency_overrides.clear()
        run(_wipe())
        self._env.stop()


class TestResolution(FeatureTestBase):
    def test_default_is_all_enabled(self):
        eff = run(features.effective())
        self.assertEqual(set(eff), set(features.KEYS))
        self.assertTrue(all(eff.values()))

    def test_env_forces_off(self):
        os.environ["MM_DISABLED_FEATURES"] = " transcode , bogus,cleanup "
        eff = run(features.effective())
        self.assertFalse(eff["transcode"])
        self.assertFalse(eff["cleanup"])
        self.assertTrue(eff["playback"])
        self.assertEqual(features.env_disabled(), {"transcode", "cleanup"})

    def test_stored_setting_turns_off(self):
        async def go():
            async with AsyncSessionLocal() as db:
                await features.save_features(db, {"playback": False})
            return await features.effective(fresh=True)
        eff = run(go())
        self.assertFalse(eff["playback"])
        self.assertTrue(eff["transcode"])

    def test_env_beats_setting(self):
        async def go():
            async with AsyncSessionLocal() as db:
                await features.save_features(db, {"transcode": True})
            return await features.effective(fresh=True)
        os.environ["MM_DISABLED_FEATURES"] = "transcode"
        self.assertFalse(run(go())["transcode"])

    def test_corrupt_setting_falls_back_to_defaults(self):
        async def go():
            async with AsyncSessionLocal() as db:
                db.add(IntegrationConfig(service_name=features.FEATURES_SERVICE, api_url="",
                                         api_key_encrypted="", enabled=True, status="HEALTHY",
                                         extra_json="{not json"))
                await db.commit()
            return await features.effective(fresh=True)
        self.assertTrue(all(run(go()).values()))

    def test_is_enabled(self):
        os.environ["MM_DISABLED_FEATURES"] = "cleanup"
        self.assertFalse(run(features.is_enabled("cleanup")))
        self.assertTrue(run(features.is_enabled("transcode")))


class TestRouteGating(FeatureTestBase):
    def test_enabled_transcode_route_works(self):
        with patch("media_manager.web.api.transcode.media_probe_backfill.get_coverage",
                   AsyncMock(return_value={"total_items": 0, "pending_items": 0, "probed_items": 0})):
            self.assertEqual(self.client.get("/api/v1/transcode/probe-backfill").status_code, 200)

    def test_disabled_transcode_routes_404(self):
        os.environ["MM_DISABLED_FEATURES"] = "transcode"
        for method, path in [("get", "/api/v1/transcode/probe-backfill"), ("get", "/api/v1/transcode/jobs"),
                             ("post", "/api/v1/transcode/worker/claim")]:
            self.assertEqual(getattr(self.client, method)(path).status_code, 404, path)

    def test_disabled_cleanup_leaves_core_untouched(self):
        os.environ["MM_DISABLED_FEATURES"] = "cleanup"
        for path in ("/api/v1/cleanup/settings", "/api/v1/redownload/empty-files",
                     "/api/v1/inventory/duplicates"):
            self.assertEqual(self.client.get(path).status_code, 404, path)
        self.assertEqual(self.client.get("/api/v1/version").status_code, 200)
        self.assertEqual(self.client.get("/api/v1/inventory/counts").status_code, 200)

    def test_disabled_playback_and_downloads_404(self):
        os.environ["MM_DISABLED_FEATURES"] = "playback,downloads"
        for path in ("/api/v1/playback/config", "/api/v1/integrations/download-queue",
                     "/api/v1/integrations/sabnzbd/queue", "/api/v1/integrations/syncthing/downloads"):
            self.assertEqual(self.client.get(path).status_code, 404, path)
        self.assertEqual(self.client.post("/api/v1/integrations/download-queue/action", json={}).status_code, 404)

    def test_stored_setting_gates_without_restart(self):
        self.assertNotEqual(self.client.get("/api/v1/playback/config").status_code, 404)
        async def off():
            async with AsyncSessionLocal() as db:
                await features.save_features(db, {"playback": False})
        run(off())
        self.assertEqual(self.client.get("/api/v1/playback/config").status_code, 404)

    def test_unknown_feature_dependency_rejected(self):
        with self.assertRaises(ValueError):
            features.require_feature("nope")


class TestFeaturesApi(FeatureTestBase):
    def test_get_returns_effective_map(self):
        os.environ["MM_DISABLED_FEATURES"] = "transcode"
        res = self.client.get("/api/v1/features")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertFalse(data["features"]["transcode"])
        self.assertTrue(data["features"]["cleanup"])
        self.assertEqual(data["forced_off"], ["transcode"])
        self.assertEqual(set(data["catalog"]), set(features.KEYS))

    def test_get_requires_login(self):
        app.dependency_overrides.clear()
        self.assertIn(self.client.get("/api/v1/features").status_code, (401, 403))

    def test_put_updates_and_persists(self):
        res = self.client.put("/api/v1/admin/features", json={"features": {"cleanup": False}})
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.json()["features"]["cleanup"])
        self.assertFalse(self.client.get("/api/v1/features").json()["features"]["cleanup"])
        res = self.client.put("/api/v1/admin/features", json={"features": {"cleanup": True}})
        self.assertTrue(res.json()["features"]["cleanup"])

    def test_put_non_admin_403(self):
        def deny():
            raise HTTPException(status_code=403, detail="Admin access required")
        app.dependency_overrides[get_admin_user] = deny
        res = self.client.put("/api/v1/admin/features", json={"features": {"cleanup": False}})
        self.assertEqual(res.status_code, 403)
        self.assertTrue(run(features.effective(fresh=True))["cleanup"])

    def test_put_unknown_key_400(self):
        res = self.client.put("/api/v1/admin/features", json={"features": {"bogus": False}})
        self.assertEqual(res.status_code, 400)

    def test_put_non_bool_400(self):
        res = self.client.put("/api/v1/admin/features", json={"features": {"cleanup": "no"}})
        self.assertEqual(res.status_code, 422)

    def test_put_env_forced_key_409(self):
        os.environ["MM_DISABLED_FEATURES"] = "transcode"
        res = self.client.put("/api/v1/admin/features", json={"features": {"transcode": True}})
        self.assertEqual(res.status_code, 409)

    def test_row_hidden_from_integrations_list(self):
        self.client.put("/api/v1/admin/features", json={"features": {"cleanup": False}})
        res = self.client.get("/api/v1/integrations/config")
        self.assertEqual(res.status_code, 200)
        self.assertNotIn(features.FEATURES_SERVICE, [c["service_name"] for c in res.json()["configs"]])


class TestSchedulers(FeatureTestBase):
    def _loop(self, target, **patches):
        calls = {"n": 0}

        async def fake_sleep(_):
            calls["n"] += 1
            if calls["n"] > 2:
                raise asyncio.CancelledError
        return fake_sleep

    def test_transcode_tick_does_nothing_when_disabled(self):
        os.environ["MM_DISABLED_FEATURES"] = "transcode,downloads"
        work = AsyncMock()
        with patch.object(sched.asyncio, "sleep", self._loop(None)), \
             patch.object(sched, "run_transcode_housekeeping", work):
            with self.assertRaises(asyncio.CancelledError):
                run(sched.transcode_scheduler())
        work.assert_not_awaited()

    def test_transcode_tick_runs_when_enabled(self):
        work = AsyncMock()
        with patch.object(sched.asyncio, "sleep", self._loop(None)), \
             patch.object(sched, "run_transcode_housekeeping", work):
            with self.assertRaises(asyncio.CancelledError):
                run(sched.transcode_scheduler())
        self.assertEqual(work.await_count, 2)
        work.assert_awaited_with(transcode=True, alerts=True)

    def test_downloads_alerts_only_when_transcode_off(self):
        os.environ["MM_DISABLED_FEATURES"] = "transcode"
        work = AsyncMock()
        with patch.object(sched.asyncio, "sleep", self._loop(None)), \
             patch.object(sched, "run_transcode_housekeeping", work):
            with self.assertRaises(asyncio.CancelledError):
                run(sched.transcode_scheduler())
        work.assert_awaited_with(transcode=False, alerts=True)

    def test_housekeeping_alerts_only(self):
        from media_manager.web.services import integration_health, transcode_notify
        with patch.object(sched.transcode_jobs, "sweep_expired_leases", AsyncMock()) as sweep, \
             patch.object(integration_health, "run_health_checks", AsyncMock()) as health, \
             patch.object(transcode_notify, "run_notifications", AsyncMock()) as notify:
            run(sched.run_transcode_housekeeping(transcode=False, alerts=True))
        sweep.assert_not_awaited()
        notify.assert_not_awaited()
        health.assert_awaited_once()

    def test_playback_tick_skips_when_disabled(self):
        os.environ["MM_DISABLED_FEATURES"] = "playback"
        n = {"n": 0}

        async def fake_sleep(_):
            n["n"] += 1
            if n["n"] > 2:
                raise asyncio.CancelledError
        sync = AsyncMock(return_value={})
        with patch.object(playback_sync.asyncio, "sleep", fake_sleep), \
             patch.object(playback_sync, "run_playback_sync", sync):
            with self.assertRaises(asyncio.CancelledError):
                run(playback_sync.playback_sync_scheduler())
        sync.assert_not_awaited()

    def test_playback_tick_runs_when_enabled(self):
        n = {"n": 0}

        async def fake_sleep(_):
            n["n"] += 1
            if n["n"] > 2:
                raise asyncio.CancelledError
        sync = AsyncMock(return_value={})
        with patch.object(playback_sync.asyncio, "sleep", fake_sleep), \
             patch.object(playback_sync, "run_playback_sync", sync):
            with self.assertRaises(asyncio.CancelledError):
                run(playback_sync.playback_sync_scheduler())
        self.assertEqual(sync.await_count, 2)


class TestStartup(FeatureTestBase):
    def test_env_disabled_modules_start_no_scheduler(self):
        from media_manager.web import app as app_module
        os.environ["MM_DISABLED_FEATURES"] = "transcode,downloads,playback"
        started = []
        real = asyncio.create_task

        def spy(coro, *a, **kw):
            started.append(coro.__qualname__)
            return real(coro, *a, **kw)

        async def go():
            with patch.object(asyncio, "create_task", spy), \
                 patch.object(app_module, "init_db_schema", AsyncMock()):
                async with app_module.lifespan(app_module.app):
                    pass
        run(go())
        self.assertNotIn("transcode_scheduler", started)
        self.assertNotIn("playback_sync_scheduler", started)
        self.assertIn("weekly_metadata_sync_scheduler", started)
        self.assertIn("request_notify_scheduler", started)
        self.assertIn("log_retention_scheduler", started)

    def test_all_enabled_starts_every_scheduler(self):
        from media_manager.web import app as app_module
        started = []
        real = asyncio.create_task

        def spy(coro, *a, **kw):
            started.append(coro.__qualname__)
            return real(coro, *a, **kw)

        async def go():
            with patch.object(asyncio, "create_task", spy), \
                 patch.object(app_module, "init_db_schema", AsyncMock()):
                async with app_module.lifespan(app_module.app):
                    pass
        run(go())
        for name in ("transcode_scheduler", "playback_sync_scheduler"):
            self.assertIn(name, started)



class TestFrontendWiring(unittest.TestCase):
    """Static checks: the SPA has no JS test runner."""
    STATIC = os.path.join(os.path.dirname(__file__), "..", "media_manager", "web", "static")

    def _read(self, *parts):
        with open(os.path.join(self.STATIC, *parts), encoding="utf-8") as f:
            return f.read()

    def test_nav_links_carry_feature_attributes(self):
        html = self._read("index.html")
        for view, feat in (("transcode", "transcode"), ("cleanup", "cleanup"), ("duplicates", "cleanup"),
                           ("playback", "playback"), ("downloads", "downloads")):
            self.assertIn(f'id="nav-{view}" data-feature="{feat}"', html)
            self.assertIn(f'<a href="#{view}" class="more-row admin-only" data-feature="{feat}">', html)

    def test_navigate_refuses_disabled_views_and_panel_is_loaded(self):
        html = self._read("index.html")
        self.assertIn("FEATURE_VIEWS", html)
        self.assertIn('id="admin-features-list"', html)
        self.assertIn("/static/js/admin_features.js", html)

    def test_view_map_matches_backend_keys(self):
        auth = self._read("js", "auth.js")
        for key in features.KEYS:
            self.assertIn(f"'{key}'", auth)

    def test_panel_escapes_and_avoids_alert(self):
        js = self._read("js", "admin_features.js")
        self.assertIn("escapeHtml(meta.description)", js)
        self.assertNotIn("alert(", js)
        self.assertNotIn(".json()", js)


if __name__ == "__main__":
    unittest.main()
