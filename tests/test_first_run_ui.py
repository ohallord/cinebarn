"""First-run checklist, friendlier empty states and the setup-status endpoint."""
import asyncio
import json
import os
import re
import shutil
import subprocess
import unittest

from fastapi.testclient import TestClient
from sqlalchemy import delete

from media_manager.database import AsyncSessionLocal
from media_manager.models import IntegrationConfig, MonitoredDirectory, ServiceHeartbeat, User
from media_manager.web.api.auth import get_current_active_user
from media_manager.web.app import app

STATIC = os.path.join(os.path.dirname(__file__), "..", "media_manager", "web", "static")


def _read(*parts):
    with open(os.path.join(STATIC, *parts), encoding="utf-8") as fh:
        return fh.read()


def _user(role):
    return User(id=f"fr-{role}", username=f"fr_{role}", role=role, is_active=True,
                must_change_password=False, two_factor_method="none", two_factor_enabled=False)


class TestSetupStatusApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.loop = asyncio.new_event_loop()

    @classmethod
    def tearDownClass(cls):
        cls.loop.close()

    def _run(self, coro):
        return self.loop.run_until_complete(coro)

    def _wipe(self):
        async def go():
            async with AsyncSessionLocal() as s:
                await s.execute(delete(IntegrationConfig).where(
                    IntegrationConfig.service_name.in_(["radarr", "sonarr", "tmdb", "sabnzbd", "request_policy"])))
                await s.execute(delete(MonitoredDirectory))
                await s.execute(delete(ServiceHeartbeat))
                await s.commit()
        self._run(go())

    def setUp(self):
        self.client = TestClient(app)
        self._wipe()

    def tearDown(self):
        app.dependency_overrides.clear()
        self._wipe()

    def test_empty_db_is_all_false_or_zero(self):
        app.dependency_overrides[get_current_active_user] = lambda: _user("admin")
        res = self.client.get("/api/v1/admin/setup-status")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        for key in ("radarr", "sonarr", "tmdb", "sabnzbd", "request_policy", "watcher_seen", "complete"):
            self.assertIs(body[key], False, key)
        self.assertEqual(body["library_paths"], 0)
        self.assertIsInstance(body["users"], int)

    def test_seeded_radarr_and_path_are_true(self):
        async def seed():
            async with AsyncSessionLocal() as s:
                s.add(IntegrationConfig(service_name="radarr", api_url="http://r.invalid", api_key_encrypted="k",
                                        enabled=True, status="HEALTHY"))
                s.add(MonitoredDirectory(path="/media/movies"))
                await s.commit()
        self._run(seed())
        app.dependency_overrides[get_current_active_user] = lambda: _user("admin")
        body = self.client.get("/api/v1/admin/setup-status").json()
        self.assertIs(body["radarr"], True)
        self.assertIs(body["sonarr"], False)
        self.assertEqual(body["library_paths"], 1)
        self.assertIs(body["complete"], False)

    def test_plain_user_gets_403(self):
        app.dependency_overrides[get_current_active_user] = lambda: _user("user")
        self.assertEqual(self.client.get("/api/v1/admin/setup-status").status_code, 403)

    def test_features_payload_reports_tmdb_for_any_user(self):
        app.dependency_overrides[get_current_active_user] = lambda: _user("user")
        res = self.client.get("/api/v1/features")
        self.assertEqual(res.status_code, 200)
        self.assertIs(res.json()["tmdb_configured"], False)


class TestFirstRunStaticUi(unittest.TestCase):
    def setUp(self):
        self.integ = _read("js", "admin_integrations.js")
        self.inv = _read("js", "inventory.js")
        self.html = _read("index.html")

    def test_not_configured_enum_is_mapped_not_rendered(self):
        self.assertRegex(self.integ, r"NOT_CONFIGURED\s*:\s*'Not connected'")
        self.assertIn("function statusLabel(", self.integ)
        row = self.integ[self.integ.index("function integrationRow("):]
        row = row[:row.index("\nwindow.toggleIntegration = ")]
        self.assertNotIn(">${status}<", row)
        self.assertIn("statusLabel(status)", row)
        self.assertIn("Connect", row)

    def test_errno_text_is_mapped_in_paths_js(self):
        self.assertIn("function friendlyDirError(", self.integ)
        self.assertIn("Errno", self.integ)
        self.assertIn("doesn't exist on the server", self.integ)
        self.assertIn("friendlyDirError(ds.error)", self.integ)
        self.assertNotRegex(self.integ, r"escapeHtml\(ds\.error\)")

    def test_empty_library_message_depends_on_active_query(self):
        self.assertIn("function hasActiveInventoryQuery(", self.inv)
        for m in re.finditer(r"No media items found matching query", self.inv):
            before = self.inv[max(0, m.start() - 400):m.start()]
            self.assertIn("hasActiveInventoryQuery()", before)
        self.assertIn("Ask an admin", self.inv)
        self.assertIn("renderFirstRunChecklist", self.inv)

    def test_empty_library_message_checks_whole_library_not_one_tab(self):
        body = self.inv[self.inv.index("function renderEmptyLibrary("):self.inv.index("window.loadInventory = ")]
        self.assertIn("/api/v1/inventory/counts", body)
        self.assertIn("'TV shows' : 'movies'", body)
        self.assertIn("here yet", body)
        # the "library is empty" text sits after the whole-library total check
        self.assertLess(body.index("total > 0"), body.index("The library is empty"))

    def test_dismissed_card_text_points_to_setup(self):
        body = self.inv[self.inv.index("function renderEmptyLibrary("):self.inv.index("window.loadInventory = ")]
        self.assertIn("isSetupCardDismissed", body)
        self.assertIn('<a href="#admin">Setup</a>', body)

    def test_checklist_dismissal_stores_done_keys_and_reappears(self):
        js = _read("js", "setup_checklist.js")
        self.assertNotIn("setItem(DISMISS_KEY, '1')", js)
        self.assertIn("JSON.stringify(", js)
        self.assertIn("function isDismissedFor(", js)
        self.assertIn("saved.every(k => now.includes(k))", js)
        self.assertIn("window.isSetupCardDismissed", js)

    def test_no_site_specific_default_paths_in_public_assets(self):
        blobs = [self.html]
        js_dir = os.path.join(STATIC, "js")
        blobs += [_read("js", n) for n in os.listdir(js_dir) if n.endswith(".js")]
        for blob in blobs:
            for needle in ("Movies" + "12tb", "TvShows" + "12tb"):
                self.assertNotIn(needle, blob)
        self.assertIn("/media/movies", self.html)
        self.assertNotIn("/mnt/Movies3/", self.html)

    def test_calendar_and_downloads_empty_states_link_to_setup(self):
        cal = _read("js", "calendar.js")
        self.assertIn("Not connected to Radarr or Sonarr", cal)
        self.assertNotIn("No upcoming releases found in Radarr or Sonarr", cal)
        dl = _read("js", "downloads.js")
        self.assertIn("SABnzbd isn't connected", dl)
        self.assertNotIn("SABnzbd not configured or unreachable", dl)
        self.assertIn("#admin", cal)
        self.assertIn("#admin", dl)

    def test_watcher_card_hidden_until_a_heartbeat_arrives(self):
        card = re.search(r'<div[^>]*id="admin-watcher-card"[^>]*>', self.html)
        self.assertIsNotNone(card)
        self.assertIn("hidden", card.group(0))
        utils = _read("js", "utils.js")
        self.assertIn("admin-watcher-card", utils)
        self.assertIn("last_beat_at", utils[utils.index("window.refreshWatcherHeartbeat"):])

    def test_checklist_card_dismiss_key_and_hosts(self):
        js = _read("js", "setup_checklist.js")
        self.assertIn("mm_setup_card_dismissed", js)
        self.assertIn("/api/v1/admin/setup-status", js)
        self.assertIn("escapeHtml", js)
        self.assertIn('id="setup-checklist-library"', self.html)
        self.assertIn('id="setup-checklist-admin"', self.html)
        self.assertIn("/static/js/setup_checklist.js", self.html)

    def test_tmdb_tabs_hidden_for_non_admins_when_unset(self):
        auth = _read("js", "auth.js")
        self.assertIn("applyTmdbNav", auth)
        self.assertIn("tmdb_configured", auth)
        for nav in ("nav-upcoming", "nav-trending"):
            self.assertIn(nav, auth)
        # Calendar reads Radarr/Sonarr only, so it stays visible without TMDb.
        fn = auth[auth.index("window.applyTmdbNav"):auth.index("window.FEATURE_VIEWS")]
        self.assertNotIn("nav-calendar", fn)
        self.assertNotIn("tmdb", _read("js", "calendar.js").lower().replace("tmdb_id", ""))
        self.assertIn("Connect TMDb", _read("js", "utils.js"))
        for name in ("trending.js", "upcoming_movies.js", "upcoming_tv.js"):
            self.assertIn("renderTmdbNotConnected", _read("js", name))


class TestTranscodeStepper(unittest.TestCase):
    def setUp(self):
        self.js = _read("js", "transcode.js")

    def test_steps_come_from_a_pure_function_based_on_data(self):
        self.assertIn("function transcodeStepStates(", self.js)
        self.assertIn("total_items", self.js)

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_empty_library_marks_nothing_done(self):
        start = self.js.index("function transcodeStepStates(")
        end = self.js.index("\nfunction ", start + 10)
        fn = self.js[start:end]
        script = fn + """
const empty = transcodeStepStates({coverage: {total_items: 0, pending_items: 0}},
    {control: {mode: 'off'}}, {totals: {items: 0}});
const full = transcodeStepStates({coverage: {total_items: 10, pending_items: 0}},
    {control: {mode: 'pilot'}}, {totals: {items: 10}});
const unprobed = transcodeStepStates({coverage: {total_items: 10, pending_items: 4}},
    {control: {mode: 'off'}}, {totals: {items: 10}});
console.log(JSON.stringify([empty, full, unprobed]));
"""
        out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout
        empty, full, unprobed = json.loads(out)
        self.assertEqual([s["done"] for s in empty], [False, False, False, False])
        self.assertEqual([s["done"] for s in full], [True, True, True, False])
        self.assertEqual([s["done"] for s in unprobed], [False, False, False, False])


if __name__ == "__main__":
    unittest.main()
