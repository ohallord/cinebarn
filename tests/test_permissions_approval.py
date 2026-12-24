"""Per-user permissions, the request approval gate, quotas and the permission-editing rules."""
import asyncio
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete, select, text

from media_manager import permissions as perm
from media_manager.database import AsyncSessionLocal
from media_manager.models import AppLogEvent, IntegrationConfig, Request, User
from media_manager.web.api.auth import get_current_active_user
from media_manager.web.app import app
from media_manager.web.services import request_policy
from media_manager.web.services.auth import create_access_token

NAMES = ("pa_pending", "pa_auto", "pa_mgr", "pa_admin", "pa_admin2", "pa_um", "pa_target", "pa_other")
PERMS = {
    "pa_pending": perm.ADD,
    "pa_auto": perm.ADD | perm.AUTO_APPROVE,
    "pa_mgr": perm.ADD | perm.MANAGE_REQUESTS,
    "pa_um": perm.ADD | perm.MANAGE_USERS | perm.TRANSCODE,
    "pa_target": perm.ADD,
    "pa_other": perm.ADD | perm.AUTO_APPROVE,
}
RADARR = "media_manager.web.api.integrations.RadarrClient"
SONARR = "media_manager.web.api.integrations.SonarrClient"
EMAIL = "media_manager.web.api.requests.send_email_notification"


class _Base(unittest.TestCase):
    def setUp(self):
        asyncio.run(self._reset(seed=True))

    def tearDown(self):
        app.dependency_overrides.clear()
        asyncio.run(self._reset(seed=False))

    async def _reset(self, seed):
        async with AsyncSessionLocal() as db:
            await db.execute(delete(Request))
            await db.execute(delete(AppLogEvent).where(AppLogEvent.event_tag == "[MEDIA_REQUEST]"))
            await db.execute(delete(User).where(User.username.in_(NAMES)))
            await db.execute(delete(IntegrationConfig).where(
                IntegrationConfig.service_name.in_(("radarr", "sonarr", "tmdb", request_policy.POLICY_SERVICE))))
            if seed:
                for n in NAMES:
                    admin = n.startswith("pa_admin")
                    db.add(User(username=n, role="admin" if admin else "user",
                                permissions=perm.ALL if admin else PERMS[n], email=f"{n}@example.test"))
                db.add_all([
                    IntegrationConfig(service_name="radarr", api_url="http://radarr.test", api_key_encrypted="k"),
                    IntegrationConfig(service_name="sonarr", api_url="http://sonarr.test", api_key_encrypted="k"),
                ])
            await db.commit()

    def user(self, name):
        async def get():
            async with AsyncSessionLocal() as db:
                return (await db.execute(select(User).where(User.username == name))).scalar_one()
        return asyncio.run(get())

    def requests(self):
        async def get():
            async with AsyncSessionLocal() as db:
                return (await db.execute(select(Request).order_by(Request.id))).scalars().all()
        return asyncio.run(get())

    def login(self, name):
        u = self.user(name)
        app.dependency_overrides[get_current_active_user] = lambda: u
        return TestClient(app)

    def set_policy(self, **updates):
        async def run():
            async with AsyncSessionLocal() as db:
                await request_policy.save_policy(db, updates)
        asyncio.run(run())

    def set_perms(self, name, bits):
        async def run():
            async with AsyncSessionLocal() as db:
                u = (await db.execute(select(User).where(User.username == name))).scalar_one()
                u.permissions = bits
                await db.commit()
        asyncio.run(run())

    def mock_radarr(self, cls, tmdb=123):
        inst = cls.return_value
        inst.get_profiles = AsyncMock(return_value=[{"id": 7, "name": "HD"}])
        inst.get_root_folders = AsyncMock(return_value=[{"id": 1, "path": "/m/"}])
        inst.add_movie = AsyncMock(return_value={"success": True, "data": {"id": 99}})

        async def lookup(tmdb_id):
            return {"title": self.TITLES.get(tmdb_id, "Looked Up"), "tmdbId": tmdb_id, "year": 2020}
        inst.lookup_movie_by_tmdb_id = AsyncMock(side_effect=lookup)
        return inst

    TITLES = {}

    def mock_sonarr(self, cls):
        s = cls.return_value
        s.get_profiles = AsyncMock(return_value=[{"id": 3, "name": "HD"}])
        s.get_root_folders = AsyncMock(return_value=[{"path": "/tv/"}])
        s.get_language_profiles = AsyncMock(return_value=[])
        s.add_series = AsyncMock(return_value={"success": True, "data": {"id": 8}})

        async def lookup(tvdb_id):
            return {"title": f"Show {tvdb_id}", "tvdbId": tvdb_id, "year": 2019}
        s.lookup_series_by_tvdb_id = AsyncMock(side_effect=lookup)
        return s

    def movie_body(self, tmdb=123, title="Example Movie"):
        self.TITLES = {**self.TITLES, tmdb: title}
        return {"type": "movie", "media_data": {"title": title, "tmdbId": tmdb, "year": 2024},
                "quality_profile_id": 7, "root_folder_path": "/m/"}


class TestPermissionHelpers(unittest.TestCase):
    def test_admin_role_has_everything(self):
        self.assertEqual(perm.effective_permissions({"role": "admin"}), perm.ALL)
        self.assertTrue(perm.has_permission({"role": "admin", "permissions": 0}, perm.MANAGE_USERS))

    def test_admin_bit_ignored_for_non_admin_role(self):
        self.assertFalse(perm.has_permission({"role": "user", "permissions": perm.ALL}, perm.ADMIN))
        self.assertTrue(perm.has_permission({"role": "user", "permissions": perm.ALL}, perm.MANAGE_USERS))

    def test_non_int_falls_back_to_pre_upgrade_default(self):
        self.assertEqual(perm.effective_permissions({"role": "user"}), perm.DEFAULT_NEW_USER)
        self.assertEqual(perm.effective_permissions({"role": "user", "permissions": True}), perm.DEFAULT_NEW_USER)
        self.assertEqual(perm.describe(perm.ADD | perm.ADMIN), ["add", "admin"])


class TestApprovalGate(_Base):
    @patch(RADARR)
    def test_user_without_auto_approve_gets_pending_and_arr_not_called(self, radarr):
        inst = self.mock_radarr(radarr)
        res = self.login("pa_pending").post("/api/v1/integrations/add", json=self.movie_body())
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data["status"], "pending")
        self.assertTrue(data["success"])  # the existing UI reads success/message
        self.assertIn("message", data)
        inst.add_movie.assert_not_awaited()
        (r,) = self.requests()
        self.assertEqual((r.status, r.title, r.tmdb_id), ("pending", "Example Movie", 123))
        self.assertIn("quality_profile_id", r.payload_json)
        # the [MEDIA_REQUEST] log event is still written
        async def logs():
            async with AsyncSessionLocal() as db:
                return (await db.execute(select(AppLogEvent).where(AppLogEvent.event_tag == "[MEDIA_REQUEST]", AppLogEvent.context_json.is_not(None)))).scalars().all()
        self.assertEqual(len(asyncio.run(logs())), 1)

    @patch(RADARR)
    def test_pending_rerequest_refreshes_without_duplicate_and_approved_is_not_downgraded(self, radarr):
        inst = self.mock_radarr(radarr)
        client = self.login("pa_pending")
        client.post("/api/v1/integrations/add", json=self.movie_body())
        client.post("/api/v1/integrations/add", json=self.movie_body())
        self.assertEqual(len(self.requests()), 1)

        async def approve():
            async with AsyncSessionLocal() as db:
                r = (await db.execute(select(Request))).scalar_one()
                r.status = "approved"
                await db.commit()
        asyncio.run(approve())
        res = client.post("/api/v1/integrations/add", json=self.movie_body())
        self.assertEqual(res.json()["status"], "approved")
        self.assertEqual(self.requests()[0].status, "approved")
        inst.add_movie.assert_not_awaited()

    @patch(RADARR)
    def test_add_by_tmdb_pending_looks_up_but_does_not_add(self, radarr):
        inst = self.mock_radarr(radarr, tmdb=555)
        res = self.login("pa_pending").post("/api/v1/integrations/add-by-tmdb", json={"tmdb_id": 555})
        self.assertEqual(res.json()["status"], "pending")
        inst.add_movie.assert_not_awaited()
        (r,) = self.requests()
        self.assertEqual((r.title, r.tmdb_id, r.status), ("Looked Up", 555, "pending"))

    @patch(SONARR)
    @patch("media_manager.web.api.integrations.TMDbClient")
    def test_add_tv_by_tmdb_pending_then_approve_replays(self, tmdb, sonarr):
        async def add_tmdb():
            async with AsyncSessionLocal() as db:
                db.add(IntegrationConfig(service_name="tmdb", api_url="http://tmdb.test", api_key_encrypted="k"))
                await db.commit()
        asyncio.run(add_tmdb())
        tmdb.return_value.get_tv_external_ids = AsyncMock(return_value={"tvdb_id": 77})
        s = self.mock_sonarr(sonarr)
        s.lookup_series_by_tvdb_id = AsyncMock(return_value={"title": "Show", "tvdbId": 77})
        s.add_series = AsyncMock(return_value={"success": True, "data": {"id": 41}})
        res = self.login("pa_pending").post("/api/v1/integrations/add-tv-by-tmdb", json={"tmdb_id": 9})
        self.assertEqual(res.json()["status"], "pending")
        s.add_series.assert_not_awaited()
        (r,) = self.requests()
        with patch(EMAIL, new=AsyncMock(return_value=True)):
            ok = self.login("pa_mgr").post(f"/api/v1/requests/{r.id}/approve")
        self.assertEqual(ok.status_code, 200)
        s.add_series.assert_awaited_once()
        rows = self.requests()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0].status, rows[0].arr_id), ("approved", 41))

    @patch(RADARR)
    def test_forged_title_is_replaced_by_the_server_side_lookup(self, radarr):
        inst = self.mock_radarr(radarr)
        body = {"type": "movie", "media_data": {"title": "Totally Different", "tmdbId": 123, "titleSlug": "evil"}}
        self.assertEqual(self.login("pa_pending").post("/api/v1/integrations/add", json=body).status_code, 200)
        (r,) = self.requests()
        self.assertEqual((r.title, r.year), ("Looked Up", 2020))
        self.assertNotIn("Totally Different", r.payload_json)
        self.assertNotIn("evil", r.payload_json)
        inst.add_movie.assert_not_awaited()

    @patch(RADARR)
    def test_pending_add_rejects_bad_ids_unknown_lookup_folder_and_profile(self, radarr):
        inst = self.mock_radarr(radarr)
        c = self.login("pa_pending")
        post = lambda **over: c.post("/api/v1/integrations/add", json={**self.movie_body(), **over}).status_code
        self.assertEqual(post(media_data={"title": "x"}), 400)  # no id
        self.assertEqual(post(root_folder_path="/etc"), 400)
        # quality_profile_id is honoured (and validated) only for request staff
        self.set_perms("pa_pending", PERMS["pa_pending"] | perm.MANAGE_REQUESTS)
        c = self.login("pa_pending")
        self.assertEqual(post(quality_profile_id=999), 400)
        inst.lookup_movie_by_tmdb_id = AsyncMock(return_value=None)
        self.assertEqual(post(), 404)
        self.assertEqual(self.requests(), [])
        # same checks on the by-tmdb route
        inst.lookup_movie_by_tmdb_id = AsyncMock(return_value={"title": "T", "tmdbId": 1})
        self.assertEqual(c.post("/api/v1/integrations/add-by-tmdb", json={"tmdb_id": 1, "quality_profile_id": 999}).status_code, 400)

    @patch(SONARR)
    def test_pending_tv_add_derives_title_from_tvdb_lookup(self, sonarr):
        s = self.mock_sonarr(sonarr)
        body = {"type": "tv", "media_data": {"title": "Forged", "tvdbId": 5}, "season_monitor": "firstSeason"}
        self.assertEqual(self.login("pa_pending").post("/api/v1/integrations/add", json=body).status_code, 200)
        (r,) = self.requests()
        self.assertEqual((r.title, r.tvdb_id), ("Show 5", 5))
        s.add_series.assert_not_awaited()
        body["media_data"] = {"title": "x"}
        self.assertEqual(self.login("pa_pending").post("/api/v1/integrations/add", json=body).status_code, 400)

    @patch(RADARR)
    def test_quota_recheck_after_insert_rolls_back_the_losing_racer(self, radarr):
        self.mock_radarr(radarr)
        self.set_policy(quota_movie_limit=1)
        self.login("pa_pending").post("/api/v1/integrations/add", json=self.movie_body(1, "A"))
        real = request_policy.enforce_quota

        async def racy(db, user, media_type, inserted=False):
            if not inserted:
                return  # both racers passed the pre-check
            await real(db, user, media_type, inserted=True)
        with patch.object(request_policy, "enforce_quota", racy):
            res = self.login("pa_pending").post("/api/v1/integrations/add", json=self.movie_body(2, "B"))
        self.assertEqual(res.status_code, 429)
        self.assertEqual([r.title for r in self.requests()], ["A"])

    @patch(RADARR)
    def test_pending_without_arr_configured_is_400(self, radarr):
        async def drop():
            async with AsyncSessionLocal() as db:
                await db.execute(delete(IntegrationConfig).where(IntegrationConfig.service_name == "radarr"))
                await db.commit()
        asyncio.run(drop())
        res = self.login("pa_pending").post("/api/v1/integrations/add", json=self.movie_body())
        self.assertEqual(res.status_code, 400)

    @patch(RADARR)
    def test_user_without_add_permission_is_403(self, radarr):
        self.mock_radarr(radarr)
        self.set_perms("pa_pending", 0)
        for path, body in (("/add", self.movie_body()), ("/add-by-tmdb", {"tmdb_id": 1}),
                           ("/add-tv-by-tmdb", {"tmdb_id": 1})):
            res = self.login("pa_pending").post(f"/api/v1/integrations{path}", json=body)
            self.assertEqual(res.status_code, 403, path)
        self.assertEqual(self.requests(), [])

    @patch(RADARR)
    def test_auto_approve_user_behaves_as_before(self, radarr):
        inst = self.mock_radarr(radarr)
        res = self.login("pa_auto").post("/api/v1/integrations/add", json=self.movie_body())
        self.assertEqual(res.status_code, 200)
        self.assertNotIn("status", res.json())
        inst.add_movie.assert_awaited_once()
        (r,) = self.requests()
        self.assertEqual((r.status, r.arr_id), ("approved", 99))

    @patch(RADARR)
    def test_admin_behaves_as_before(self, radarr):
        inst = self.mock_radarr(radarr)
        self.assertEqual(self.login("pa_admin").post("/api/v1/integrations/add", json=self.movie_body()).status_code, 200)
        inst.add_movie.assert_awaited_once()


class TestApproveDecline(_Base):
    def _pending(self, radarr, tmdb=123):
        inst = self.mock_radarr(radarr, tmdb=tmdb)
        self.login("pa_pending").post("/api/v1/integrations/add", json=self.movie_body(tmdb=tmdb))
        return inst, self.requests()[-1]

    @patch(RADARR)
    def test_approve_calls_add_once_sets_approved(self, radarr):
        inst, row = self._pending(radarr)
        mgr = self.login("pa_mgr")
        with patch(EMAIL, new=AsyncMock(return_value=True)) as mail:
            res = mgr.post(f"/api/v1/requests/{row.id}/approve")
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.json()["status"], "approved")
            again = mgr.post(f"/api/v1/requests/{row.id}/approve")
        self.assertEqual(again.status_code, 409)
        inst.add_movie.assert_awaited_once()
        _, kwargs = inst.add_movie.call_args
        self.assertEqual((kwargs["quality_profile_id"], kwargs["root_folder_path"]), (7, "/m/"))
        (r,) = self.requests()
        self.assertEqual(r.status, "approved")
        self.assertEqual(r.decided_by, self.user("pa_mgr").id)
        self.assertIsNotNone(r.decided_at)
        self.assertEqual(r.arr_id, 99)
        mail.assert_awaited_once()
        self.assertEqual(mail.await_args.args[0], "pa_pending@example.test")

    @patch(RADARR)
    def test_overlapping_approves_second_gets_409_and_add_runs_once(self, radarr):
        inst, row = self._pending(radarr)
        second_client = TestClient(app)
        seen = {}

        async def add_movie(**kwargs):
            # The first approve is mid-flight (row 'approving'); a second approve and a decline now race it.
            import sqlite3
            from media_manager.config import DB_PATH
            conn = sqlite3.connect(DB_PATH, timeout=2)
            seen["status"] = conn.execute("SELECT status FROM requests").fetchone()[0]
            conn.close()
            seen["second"] = second_client.post(f"/api/v1/requests/{row.id}/approve").status_code
            seen["decline"] = second_client.post(f"/api/v1/requests/{row.id}/decline").status_code
            return {"success": True, "data": {"id": 99}}
        inst.add_movie = AsyncMock(side_effect=add_movie)
        with patch(EMAIL, new=AsyncMock(return_value=True)):
            res = self.login("pa_mgr").post(f"/api/v1/requests/{row.id}/approve")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(seen, {"status": "approving", "second": 409, "decline": 409})
        inst.add_movie.assert_awaited_once()
        self.assertEqual(self.requests()[0].status, "approved")

    @patch(RADARR)
    def test_no_write_transaction_is_open_during_the_arr_call(self, radarr):
        import sqlite3
        from media_manager.config import DB_PATH
        inst, row = self._pending(radarr)
        seen = {}

        async def add_movie(**kwargs):
            conn = sqlite3.connect(DB_PATH, timeout=0.3, isolation_level=None)
            try:
                conn.execute("BEGIN IMMEDIATE")  # fails with 'database is locked' if a write lock is held
                conn.execute("ROLLBACK")
                seen["free"] = True
            except sqlite3.OperationalError as e:
                seen["free"] = str(e)
            finally:
                conn.close()
            return {"success": True, "data": {"id": 1}}
        inst.add_movie = AsyncMock(side_effect=add_movie)
        with patch(EMAIL, new=AsyncMock(return_value=True)):
            self.assertEqual(self.login("pa_mgr").post(f"/api/v1/requests/{row.id}/approve").status_code, 200)
        self.assertEqual(seen, {"free": True})

    @patch(RADARR)
    def test_stale_approving_can_be_reclaimed_fresh_cannot(self, radarr):
        inst, row = self._pending(radarr)

        async def mark(minutes):
            async with AsyncSessionLocal() as db:
                r = (await db.execute(select(Request))).scalar_one()
                r.status, r.decided_at = "approving", datetime.utcnow() - timedelta(minutes=minutes)
                await db.commit()
        asyncio.run(mark(1))
        mgr = self.login("pa_mgr")
        self.assertEqual(mgr.post(f"/api/v1/requests/{row.id}/approve").status_code, 409)
        inst.add_movie.assert_not_awaited()
        asyncio.run(mark(60))
        with patch(EMAIL, new=AsyncMock(return_value=True)):
            self.assertEqual(mgr.post(f"/api/v1/requests/{row.id}/approve").status_code, 200)
        inst.add_movie.assert_awaited_once()
        self.assertEqual(self.requests()[0].status, "approved")

    @patch(RADARR)
    def test_approve_rechecks_requester_active_and_still_has_add(self, radarr):
        inst, row = self._pending(radarr)

        async def set_user(**vals):
            async with AsyncSessionLocal() as db:
                u = (await db.execute(select(User).where(User.username == "pa_pending"))).scalar_one()
                for k, v in vals.items():
                    setattr(u, k, v)
                await db.commit()
        mgr = self.login("pa_mgr")
        asyncio.run(set_user(is_active=False))
        self.assertEqual(mgr.post(f"/api/v1/requests/{row.id}/approve").status_code, 409)
        asyncio.run(set_user(is_active=True, permissions=perm.AUTO_APPROVE))
        self.assertEqual(mgr.post(f"/api/v1/requests/{row.id}/approve").status_code, 409)
        inst.add_movie.assert_not_awaited()
        self.assertEqual(self.requests()[0].status, "pending")
        # and the admin can still decline it
        self.assertEqual(mgr.post(f"/api/v1/requests/{row.id}/decline").status_code, 200)

    @patch(RADARR)
    def test_approval_does_not_move_the_quota_window(self, radarr):
        inst, row = self._pending(radarr)
        old = datetime.utcnow() - timedelta(days=3)

        async def age():
            async with AsyncSessionLocal() as db:
                r = (await db.execute(select(Request))).scalar_one()
                r.requested_at = old
                await db.commit()
        asyncio.run(age())
        with patch(EMAIL, new=AsyncMock(return_value=True)):
            self.assertEqual(self.login("pa_mgr").post(f"/api/v1/requests/{row.id}/approve").status_code, 200)
        (r,) = self.requests()
        self.assertEqual(r.requested_at, old)
        self.assertGreater(r.decided_at, old + timedelta(days=2))

    @patch(RADARR)
    def test_approve_failure_leaves_request_pending(self, radarr):
        inst, row = self._pending(radarr)
        inst.add_movie.return_value = {"success": False, "error": "boom"}
        res = self.login("pa_mgr").post(f"/api/v1/requests/{row.id}/approve")
        self.assertEqual(res.status_code, 502)
        self.assertIn("boom", res.json()["detail"])
        (r,) = self.requests()
        self.assertEqual((r.status, r.decided_by, r.decided_at), ("pending", None, None))
        # an exception inside the arr call also returns it to the queue
        inst.add_movie.side_effect = RuntimeError("down")
        with self.assertRaises(RuntimeError):
            self.login("pa_mgr").post(f"/api/v1/requests/{row.id}/approve")
        self.assertEqual(self.requests()[0].status, "pending")
        inst.add_movie.side_effect = None
        inst.add_movie.return_value = {"success": True, "data": {"id": 5}}
        with patch(EMAIL, new=AsyncMock(return_value=True)):
            self.assertEqual(self.login("pa_mgr").post(f"/api/v1/requests/{row.id}/approve").status_code, 200)

    @patch(RADARR)
    def test_decline_sets_declined_never_adds_and_emails_reason(self, radarr):
        inst, row = self._pending(radarr)
        with patch(EMAIL, new=AsyncMock(return_value=True)) as mail:
            res = self.login("pa_admin").post(f"/api/v1/requests/{row.id}/decline", json={"reason": "no room"})
            self.assertEqual(res.status_code, 200)
            again = self.login("pa_admin").post(f"/api/v1/requests/{row.id}/decline")
        self.assertEqual(again.status_code, 409)
        inst.add_movie.assert_not_awaited()
        (r,) = self.requests()
        self.assertEqual((r.status, r.decline_reason), ("declined", "no room"))
        self.assertIn("no room", mail.await_args.args[2])
        # approving a declined request is also a 409
        self.assertEqual(self.login("pa_mgr").post(f"/api/v1/requests/{row.id}/approve").status_code, 409)

    @patch(RADARR)
    def test_decline_without_body_and_email_opt_out_and_failure(self, radarr):
        inst, row = self._pending(radarr)
        async def opt_out():
            async with AsyncSessionLocal() as db:
                u = (await db.execute(select(User).where(User.username == "pa_pending"))).scalar_one()
                u.notify_on_available = False
                await db.commit()
        asyncio.run(opt_out())
        with patch(EMAIL, new=AsyncMock(return_value=True)) as mail:
            self.assertEqual(self.login("pa_mgr").post(f"/api/v1/requests/{row.id}/decline").status_code, 200)
        mail.assert_not_awaited()

    @patch(RADARR)
    def test_email_failure_does_not_fail_the_decision(self, radarr):
        inst, row = self._pending(radarr)
        with patch(EMAIL, new=AsyncMock(side_effect=RuntimeError("smtp down"))):
            self.assertEqual(self.login("pa_mgr").post(f"/api/v1/requests/{row.id}/decline").status_code, 200)

    @patch(RADARR)
    def test_unknown_request_404_and_missing_payload_422(self, radarr):
        mgr = self.login("pa_mgr")
        self.assertEqual(mgr.post("/api/v1/requests/987654/approve").status_code, 404)
        self.assertEqual(mgr.post("/api/v1/requests/987654/decline").status_code, 404)
        inst, row = self._pending(radarr)
        mgr = self.login("pa_mgr")

        async def corrupt(value):
            async with AsyncSessionLocal() as db:
                r = (await db.execute(select(Request))).scalar_one()
                r.payload_json = value
                await db.commit()
        for value in (None, '{"endpoint": "nope"}'):
            asyncio.run(corrupt(value))
            self.assertEqual(mgr.post(f"/api/v1/requests/{row.id}/approve").status_code, 422)
        self.assertEqual(self.requests()[0].status, "pending")

    @patch(RADARR)
    def test_list_filters_and_requires_manage_requests(self, radarr):
        inst, row = self._pending(radarr)
        self.login("pa_auto").post("/api/v1/integrations/add", json=self.movie_body(tmdb=2, title="Other"))
        mgr = self.login("pa_mgr")
        allr = mgr.get("/api/v1/requests").json()["requests"]
        self.assertEqual(len(allr), 2)
        pend = mgr.get("/api/v1/requests?status=pending").json()["requests"]
        self.assertEqual([r["id"] for r in pend], [row.id])
        self.assertEqual(pend[0]["username"], "pa_pending")
        self.assertEqual(pend[0]["details"]["root_folder_path"], "/m/")
        self.assertEqual((pend[0]["details"]["quality_profile_id"], pend[0]["details"]["quality_profile_name"]), (7, "HD"))
        self.assertEqual(mgr.get("/api/v1/requests?status=approving").json()["requests"], [])
        self.assertEqual(mgr.get("/api/v1/requests?status=bogus").status_code, 400)
        self.assertEqual(self.login("pa_auto").get("/api/v1/requests").status_code, 403)
        self.assertEqual(self.login("pa_auto").post(f"/api/v1/requests/{row.id}/approve").status_code, 403)
        self.assertEqual(self.login("pa_auto").post(f"/api/v1/requests/{row.id}/decline").status_code, 403)

    def test_unauthenticated_is_401(self):
        c = TestClient(app)
        self.assertEqual(c.get("/api/v1/requests").status_code, 401)
        self.assertEqual(c.post("/api/v1/requests/1/approve").status_code, 401)
        self.assertEqual(c.post("/api/v1/integrations/add", json=self.movie_body()).status_code, 401)

    @patch(RADARR)
    def test_pending_and_declined_requests_show_in_my_requests_without_arr_lookup(self, radarr):
        inst, row = self._pending(radarr)
        from media_manager.web.services import request_status

        async def run():
            async with AsyncSessionLocal() as db:
                reqs = await request_status.load_requests(db, username="pa_pending")
                await request_status.apply_statuses(db, reqs, radarr, radarr)
                return reqs
        reqs = asyncio.run(run())
        self.assertEqual(reqs[0]["status"], "pending")
        self.assertIsNone(reqs[0]["decline_reason"])

    @patch(RADARR)
    def test_declined_request_exposes_its_reason_to_my_requests(self, radarr):
        inst, row = self._pending(radarr)
        from media_manager.web.services import request_status
        self.assertEqual(self.login("pa_mgr").post(
            f"/api/v1/requests/{row.id}/decline", json={"reason": "not now"}).status_code, 200)

        async def run():
            async with AsyncSessionLocal() as db:
                return await request_status.load_requests(db, username="pa_pending")
        reqs = asyncio.run(run())
        self.assertEqual((reqs[0]["status"], reqs[0]["decline_reason"]), ("declined", "not now"))


class TestQuotas(_Base):
    @patch(RADARR)
    def test_quota_exceeded_is_429_and_counts_pending(self, radarr):
        inst = self.mock_radarr(radarr)
        self.set_policy(quota_movie_limit=2)
        c = self.login("pa_pending")
        self.assertEqual(c.post("/api/v1/integrations/add", json=self.movie_body(1, "A")).status_code, 200)
        self.assertEqual(c.post("/api/v1/integrations/add", json=self.movie_body(2, "B")).status_code, 200)
        res = c.post("/api/v1/integrations/add", json=self.movie_body(3, "C"))
        self.assertEqual(res.status_code, 429)
        self.assertIn("limit", res.json()["detail"].lower())
        self.assertEqual(len(self.requests()), 2)
        # TV quota is separate and still unlimited
        self.assertNotEqual(c.post("/api/v1/integrations/add-by-tmdb", json={"tmdb_id": 9}).status_code, 200)

    @patch(RADARR)
    def test_auto_approved_users_are_limited_too(self, radarr):
        inst = self.mock_radarr(radarr)
        self.set_policy(quota_movie_limit=1)
        c = self.login("pa_auto")
        self.assertEqual(c.post("/api/v1/integrations/add", json=self.movie_body(1, "A")).status_code, 200)
        self.assertEqual(c.post("/api/v1/integrations/add", json=self.movie_body(2, "B")).status_code, 429)
        inst.add_movie.assert_awaited_once()

    @patch(RADARR)
    def test_exempt_users_not_limited(self, radarr):
        self.mock_radarr(radarr)
        self.set_policy(quota_movie_limit=1)
        for name in ("pa_admin", "pa_mgr"):
            c = self.login(name)
            for i in range(3):
                res = c.post("/api/v1/integrations/add", json=self.movie_body(i + 10 * len(name), f"T{name}{i}"))
                self.assertEqual(res.status_code, 200, name)

    @patch(RADARR)
    def test_window_is_respected_and_declined_does_not_count(self, radarr):
        self.mock_radarr(radarr)
        self.set_policy(quota_movie_limit=1, quota_days=7)
        c = self.login("pa_pending")
        self.assertEqual(c.post("/api/v1/integrations/add", json=self.movie_body(1, "A")).status_code, 200)
        self.assertEqual(c.post("/api/v1/integrations/add", json=self.movie_body(2, "B")).status_code, 429)

        async def age(days, status="pending", title="A"):
            async with AsyncSessionLocal() as db:
                r = (await db.execute(select(Request).where(Request.title == title))).scalar_one()
                r.requested_at = datetime.utcnow() - timedelta(days=days)
                r.status = status
                await db.commit()
        asyncio.run(age(8))  # outside the 7 day window
        self.assertEqual(c.post("/api/v1/integrations/add", json=self.movie_body(2, "B")).status_code, 200)
        asyncio.run(age(0, "declined", "B"))  # declined requests are not counted
        self.assertEqual(c.post("/api/v1/integrations/add", json=self.movie_body(3, "C")).status_code, 200)

    @patch(RADARR)
    def test_per_user_override_beats_global_and_zero_means_unlimited(self, radarr):
        self.mock_radarr(radarr)
        self.set_policy(quota_movie_limit=1)

        async def override(value):
            async with AsyncSessionLocal() as db:
                u = (await db.execute(select(User).where(User.username == "pa_pending"))).scalar_one()
                u.quota_movie = value
                await db.commit()
        asyncio.run(override(3))
        c = self.login("pa_pending")
        for i in range(3):
            self.assertEqual(c.post("/api/v1/integrations/add", json=self.movie_body(i + 1, f"M{i}")).status_code, 200)
        self.assertEqual(c.post("/api/v1/integrations/add", json=self.movie_body(9, "Z")).status_code, 429)
        asyncio.run(override(0))
        c = self.login("pa_pending")
        self.assertEqual(c.post("/api/v1/integrations/add", json=self.movie_body(9, "Z")).status_code, 200)

    @patch(SONARR)
    def test_tv_quota(self, sonarr):
        self.mock_sonarr(sonarr)
        self.set_policy(quota_tv_limit=1)
        c = self.login("pa_pending")
        body = {"type": "tv", "media_data": {"title": "S1", "tvdbId": 1}}
        self.assertEqual(c.post("/api/v1/integrations/add", json=body).status_code, 200)
        body = {"type": "tv", "media_data": {"title": "S2", "tvdbId": 2}}
        self.assertEqual(c.post("/api/v1/integrations/add", json=body).status_code, 429)

    def test_policy_normalisation(self):
        got = request_policy.normalize({"default_permissions": perm.ALL, "quota_days": -5,
                                        "quota_movie_limit": True, "quota_tv_limit": "x"})
        self.assertEqual(got["default_permissions"], perm.ALL & ~perm.ADMIN)
        self.assertEqual((got["quota_days"], got["quota_movie_limit"], got["quota_tv_limit"]), (0, 0, 0))
        self.assertEqual(request_policy.normalize(None), request_policy.DEFAULTS)

    def test_policy_row_is_hidden_from_integration_config_list(self):
        self.set_policy(quota_days=3)
        res = self.login("pa_admin").get("/api/v1/integrations/config")
        self.assertEqual(res.status_code, 200)
        names = {c["service_name"] for c in res.json()["configs"]}
        self.assertIn("radarr", names)
        self.assertNotIn(request_policy.POLICY_SERVICE, names)

    def test_policy_invalid_json_falls_back_to_defaults(self):
        async def run():
            async with AsyncSessionLocal() as db:
                db.add(IntegrationConfig(service_name=request_policy.POLICY_SERVICE, api_url="",
                                         api_key_encrypted="", extra_json="{not json"))
                await db.commit()
                return await request_policy.get_policy(db)
        self.assertEqual(asyncio.run(run()), request_policy.DEFAULTS)

    def test_enforce_quota_ignores_users_without_id(self):
        async def run():
            async with AsyncSessionLocal() as db:
                await request_policy.save_policy(db, {"quota_movie_limit": 1})
                await request_policy.enforce_quota(db, {"role": "user"}, "movie")
        asyncio.run(run())


class TestPermissionEditing(_Base):
    def put(self, actor, target, body):
        return self.login(actor).put(f"/api/v1/admin/users/{self.user(target).id}/permissions", json=body)

    def test_admin_can_set_permissions_and_quotas(self):
        res = self.put("pa_admin", "pa_target", {"permissions": perm.ADD | perm.AUTO_APPROVE | perm.TRANSCODE,
                                                 "quota_movie": 4})
        self.assertEqual(res.status_code, 200)
        t = self.user("pa_target")
        self.assertEqual((t.permissions, t.quota_movie, t.quota_tv), (perm.ADD | perm.AUTO_APPROVE | perm.TRANSCODE, 4, None))
        # explicit null clears an override; omitted fields are untouched
        self.put("pa_admin", "pa_target", {"quota_movie": None})
        t = self.user("pa_target")
        self.assertIsNone(t.quota_movie)
        self.assertEqual(t.permissions, perm.ADD | perm.AUTO_APPROVE | perm.TRANSCODE)
        got = self.login("pa_admin").get(f"/api/v1/admin/users/{t.id}/permissions").json()
        self.assertIn("transcode", got["names"])

    def test_granting_admin_bit_promotes_role_consistently(self):
        res = self.put("pa_admin", "pa_target", {"permissions": perm.ADD | perm.ADMIN, "role": "admin"})
        self.assertEqual(res.status_code, 200)
        t = self.user("pa_target")
        self.assertEqual((t.role, t.permissions), ("admin", perm.ALL))

    def test_admin_bit_without_admin_role_is_rejected_not_promoted(self):
        for body in ({"permissions": perm.ALL, "role": "user"}, {"permissions": perm.ALL},
                     {"permissions": perm.ADD | perm.ADMIN, "role": "user"}):
            res = self.put("pa_admin", "pa_target", body)
            self.assertEqual(res.status_code, 400, body)
            self.assertIn("Account type Admin", res.json()["detail"])
        t = self.user("pa_target")
        self.assertEqual((t.role, t.permissions), ("user", perm.ADD))

    def test_non_admin_with_admin_bit_and_user_role_is_still_403(self):
        res = self.put("pa_um", "pa_target", {"permissions": perm.ADD | perm.ADMIN, "role": "user"})
        self.assertEqual(res.status_code, 403)
        self.assertEqual(self.user("pa_target").role, "user")

    def test_non_admin_cannot_grant_admin_or_manage_users(self):
        for bits in (perm.ADD | perm.ADMIN, perm.ADD | perm.MANAGE_USERS, perm.ALL):
            self.assertEqual(self.put("pa_um", "pa_target", {"permissions": bits}).status_code, 403, bits)
        t = self.user("pa_target")
        self.assertEqual((t.role, t.permissions), ("user", perm.ADD))

    def test_manage_users_alone_cannot_grant_admin_bit(self):
        # the narrowest case: only the ADMIN bit differs, from a holder of MANAGE_USERS
        res = self.put("pa_um", "pa_target", {"permissions": perm.ADD | perm.ADMIN})
        self.assertEqual(res.status_code, 403)
        self.assertEqual(self.user("pa_target").role, "user")

    def test_manage_users_cannot_grant_bits_they_lack(self):
        # pa_um holds ADD|MANAGE_USERS|TRANSCODE; MANAGE_REQUESTS is not theirs to give
        self.assertEqual(self.put("pa_um", "pa_target", {"permissions": perm.ADD | perm.MANAGE_REQUESTS}).status_code, 403)
        # ...but a bit they do hold is fine
        self.assertEqual(self.put("pa_um", "pa_target", {"permissions": perm.ADD | perm.TRANSCODE}).status_code, 200)
        self.assertEqual(self.user("pa_target").permissions, perm.ADD | perm.TRANSCODE)
        # and they may not strip a bit they lack either
        self.set_perms("pa_target", perm.ADD | perm.MANAGE_REQUESTS)
        self.assertEqual(self.put("pa_um", "pa_target", {"permissions": perm.ADD}).status_code, 403)

    def test_manage_users_cannot_touch_admins(self):
        self.assertEqual(self.put("pa_um", "pa_admin", {"permissions": 1}).status_code, 403)
        self.assertEqual(self.put("pa_um", "pa_admin", {"quota_movie": 1}).status_code, 403)
        self.assertEqual(self.user("pa_admin").permissions, perm.ALL)

    def test_cannot_edit_self_even_as_admin(self):
        self.assertEqual(self.put("pa_admin", "pa_admin", {"quota_movie": 1}).status_code, 403)
        self.assertEqual(self.put("pa_um", "pa_um", {"permissions": perm.ALL}).status_code, 403)
        self.assertEqual(self.put("pa_target", "pa_target", {"permissions": perm.ALL}).status_code, 403)

    def test_manage_requests_user_cannot_change_permissions(self):
        self.assertEqual(self.put("pa_mgr", "pa_target", {"permissions": perm.ADD | perm.AUTO_APPROVE}).status_code, 403)
        self.assertEqual(self.put("pa_auto", "pa_target", {"quota_movie": 99}).status_code, 403)
        self.assertEqual(self.user("pa_target").permissions, perm.ADD)

    def test_unauthenticated_is_401(self):
        c = TestClient(app)
        uid = self.user("pa_target").id
        self.assertEqual(c.put(f"/api/v1/admin/users/{uid}/permissions", json={"permissions": 127}).status_code, 401)
        self.assertEqual(c.get(f"/api/v1/admin/users/{uid}/permissions").status_code, 401)
        self.assertEqual(c.get("/api/v1/admin/users/request-policy").status_code, 401)
        self.assertEqual(c.put("/api/v1/admin/users/request-policy", json={}).status_code, 401)

    def test_validation(self):
        self.assertEqual(self.put("pa_admin", "pa_target", {"permissions": 1 << 10}).status_code, 400)
        self.assertEqual(self.put("pa_admin", "pa_target", {"permissions": -1}).status_code, 400)
        self.assertEqual(self.put("pa_admin", "pa_target", {"quota_tv": -1}).status_code, 400)
        self.assertEqual(self.put("pa_admin", "pa_admin2", {"permissions": 1}).status_code, 400)  # admins keep everything
        self.assertEqual(self.put("pa_admin", "pa_admin2", {"quota_tv": 3}).status_code, 200)
        missing = self.login("pa_admin").put("/api/v1/admin/users/nope/permissions", json={})
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(self.login("pa_admin").get("/api/v1/admin/users/nope/permissions").status_code, 404)

    def test_view_rules(self):
        me = self.user("pa_target")
        self.assertEqual(self.login("pa_target").get(f"/api/v1/admin/users/{me.id}/permissions").status_code, 200)
        other = self.user("pa_other").id
        self.assertEqual(self.login("pa_target").get(f"/api/v1/admin/users/{other}/permissions").status_code, 403)
        self.assertEqual(self.login("pa_um").get(f"/api/v1/admin/users/{other}/permissions").status_code, 200)

    def test_request_policy_endpoints(self):
        admin = self.login("pa_admin")
        self.assertEqual(admin.get("/api/v1/admin/users/request-policy").json()["default_permissions"], perm.DEFAULT_NEW_USER)
        ok = admin.put("/api/v1/admin/users/request-policy",
                       json={"default_permissions": perm.ADD, "quota_movie_limit": 5, "quota_days": 30})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual((ok.json()["default_permissions"], ok.json()["quota_movie_limit"], ok.json()["quota_days"]),
                         (perm.ADD, 5, 30))
        self.assertEqual(admin.put("/api/v1/admin/users/request-policy", json={"quota_tv_limit": 2}).json()["quota_movie_limit"], 5)
        self.assertEqual(admin.put("/api/v1/admin/users/request-policy", json={"default_permissions": perm.ADMIN}).status_code, 400)
        self.assertEqual(admin.put("/api/v1/admin/users/request-policy", json={"default_permissions": 1 << 9}).status_code, 400)
        self.assertEqual(admin.put("/api/v1/admin/users/request-policy", json={"quota_days": -1}).status_code, 400)
        # readable by MANAGE_USERS, writable only by admins, hidden from others
        self.assertEqual(self.login("pa_um").get("/api/v1/admin/users/request-policy").status_code, 200)
        self.assertEqual(self.login("pa_um").put("/api/v1/admin/users/request-policy", json={"quota_days": 1}).status_code, 403)
        self.assertEqual(self.login("pa_auto").get("/api/v1/admin/users/request-policy").status_code, 403)

    def test_new_users_get_default_permissions_from_policy(self):
        self.set_policy(default_permissions=perm.ADD)
        admin = self.login("pa_admin")
        body = {"username": "pa_new", "password": "pw12345!-long", "first_name": "A", "last_name": "B", "email": "a@b.co"}
        try:
            self.assertEqual(admin.post("/api/v1/admin/users", json=body).status_code, 200)
            self.assertEqual(self.user("pa_new").permissions, perm.ADD)
            body.update(username="pa_new_adm", role="admin")
            self.assertEqual(admin.post("/api/v1/admin/users", json=body).status_code, 200)
            self.assertEqual(self.user("pa_new_adm").permissions, perm.ALL)
        finally:
            async def cleanup():
                async with AsyncSessionLocal() as db:
                    await db.execute(delete(User).where(User.username.in_(("pa_new", "pa_new_adm"))))
                    await db.commit()
            asyncio.run(cleanup())

    def test_promoting_role_sets_all_permissions(self):
        uid = self.user("pa_target").id
        admin = self.login("pa_admin")
        self.assertEqual(admin.put(f"/api/v1/admin/users/{uid}/role", json={"role": "admin"}).status_code, 200)
        self.assertEqual(self.user("pa_target").permissions, perm.ALL)

    def test_promoting_via_update_user_sets_all_permissions(self):
        uid = self.user("pa_other").id
        body = {"first_name": "A", "last_name": "B", "email": "a@b.co", "role": "admin"}
        self.assertEqual(self.login("pa_admin").put(f"/api/v1/admin/users/{uid}", json=body).status_code, 200)
        self.assertEqual(self.user("pa_other").permissions, perm.ALL)

    def test_user_list_and_me_expose_effective_permissions(self):
        users = {u["username"]: u for u in self.login("pa_admin").get("/api/v1/admin/users").json()["users"]}
        self.assertEqual(users["pa_admin"]["permissions"], perm.ALL)
        self.assertEqual(users["pa_pending"]["permissions"], perm.ADD)
        me = self.login("pa_pending")
        app.dependency_overrides.pop(get_current_active_user, None)
        from media_manager.web.api.auth import get_current_user_optional
        u = self.user("pa_auto")
        app.dependency_overrides[get_current_user_optional] = lambda: u
        self.assertEqual(TestClient(app).get("/api/v1/auth/me").json()["user"]["permissions"], perm.ADD | perm.AUTO_APPROVE)


class TestJwtCannotCarryPermissions(_Base):
    def test_forged_claims_are_ignored_and_permissions_read_from_db(self):
        u = self.user("pa_pending")
        token = create_access_token({"sub": u.id, "username": u.username, "role": "admin",
                                     "permissions": perm.ALL, "tv": 0})
        c = TestClient(app)
        h = {"Authorization": f"Bearer {token}"}
        self.assertEqual(c.get("/api/v1/requests", headers=h).status_code, 403)
        self.assertEqual(c.put(f"/api/v1/admin/users/{self.user('pa_target').id}/permissions",
                               json={"permissions": 127}, headers=h).status_code, 403)
        self.assertEqual(c.get("/api/v1/auth/me", headers=h).json()["user"]["permissions"], perm.ADD)
        # a DB change applies to the very same token on the next request
        self.set_perms("pa_pending", perm.ADD | perm.MANAGE_REQUESTS)
        self.assertEqual(c.get("/api/v1/requests", headers=h).status_code, 200)
        self.set_perms("pa_pending", perm.ADD)
        self.assertEqual(c.get("/api/v1/requests", headers=h).status_code, 403)


_LEGACY_DDL = [
    "CREATE TABLE users (id VARCHAR(36) PRIMARY KEY, username VARCHAR(64) NOT NULL, role VARCHAR(32) NOT NULL,"
    " is_active BOOLEAN NOT NULL, created_at DATETIME NOT NULL, token_version INTEGER NOT NULL DEFAULT 0,"
    " notify_on_available BOOLEAN NOT NULL DEFAULT 1)",
    "CREATE TABLE requests (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id VARCHAR(36) NOT NULL,"
    " media_type VARCHAR(16) NOT NULL, tmdb_id INTEGER, tvdb_id INTEGER, dedupe_key VARCHAR(300) NOT NULL,"
    " title VARCHAR(255) NOT NULL, year INTEGER, status VARCHAR(16) NOT NULL, requested_at DATETIME NOT NULL,"
    " decided_by VARCHAR(36), decided_at DATETIME, arr_id INTEGER)",
]


class TestMigration(unittest.TestCase):
    def _legacy_db(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        eng = create_engine(f"sqlite:///{path}")
        with eng.begin() as conn:
            for ddl in _LEGACY_DDL:
                conn.execute(text(ddl))
            for uid, name, role in (("u1", "alice", "user"), ("u2", "bob", "user"), ("a1", "root", "admin")):
                conn.execute(text("INSERT INTO users (id, username, role, is_active, created_at) "
                                  f"VALUES ('{uid}', '{name}', '{role}', 1, '2024-01-01')"))
        return path, eng

    def _perms(self, eng):
        with eng.connect() as conn:
            return dict(conn.execute(text("SELECT username, permissions FROM users")).all())

    def test_sync_migration_backfills_and_is_idempotent(self):
        from media_manager import database
        path, eng = self._legacy_db()
        try:
            with patch.object(database, "sync_engine", eng):
                database.init_db_schema_sync()
                first = self._perms(eng)
                # lowering a user afterwards must survive another startup
                with eng.begin() as conn:
                    conn.execute(text("UPDATE users SET permissions = 1 WHERE username = 'bob'"))
                database.init_db_schema_sync()
            self.assertEqual(first, {"alice": perm.ADD | perm.AUTO_APPROVE, "bob": perm.ADD | perm.AUTO_APPROVE,
                                     "root": perm.ALL})
            second = self._perms(eng)
            self.assertEqual(second["bob"], 1)
            self.assertEqual(second["root"], perm.ALL)
            with eng.connect() as conn:
                cols = {r[1] for r in conn.execute(text("PRAGMA table_info(requests)")).all()}
                ucols = {r[1] for r in conn.execute(text("PRAGMA table_info(users)")).all()}
            self.assertTrue({"payload_json", "decline_reason"} <= cols)
            self.assertTrue({"permissions", "quota_movie", "quota_tv"} <= ucols)
        finally:
            eng.dispose()
            os.unlink(path)

    def test_async_migration_backfills_and_is_idempotent(self):
        from sqlalchemy.ext.asyncio import create_async_engine
        from media_manager import database
        path, eng = self._legacy_db()
        aeng = create_async_engine(f"sqlite+aiosqlite:///{path}")

        async def run():
            with patch.object(database, "async_engine", aeng):
                await database.init_db_schema()
                await database.init_db_schema()
            await aeng.dispose()
        try:
            asyncio.run(run())
            self.assertEqual(self._perms(eng), {"alice": perm.ADD | perm.AUTO_APPROVE,
                                                "bob": perm.ADD | perm.AUTO_APPROVE, "root": perm.ALL})
        finally:
            eng.dispose()
            os.unlink(path)

    def test_backfill_failure_is_logged_not_raised(self):
        from media_manager import database
        with patch.object(database, "_admin_permissions_sql", side_effect=RuntimeError("x")), \
                patch.object(database, "_backfill_requests_from_logs") as later:
            with self.assertLogs("media_manager.database", level="WARNING") as sync_logs:
                database.init_db_schema_sync()
            self.assertTrue(any("Admin permissions backfill skipped" in m for m in sync_logs.output))
            later.assert_called()  # startup carried on to the next step
            later.reset_mock()
            with self.assertLogs("media_manager.database", level="WARNING") as async_logs:
                asyncio.run(database.init_db_schema())
            self.assertTrue(any("Admin permissions backfill skipped" in m for m in async_logs.output))
            later.assert_called()


if __name__ == "__main__":
    unittest.main()
