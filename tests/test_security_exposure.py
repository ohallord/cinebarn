"""Host, download-stack and requester details are not shown to non-admins."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from media_manager.database import get_async_db
from media_manager.web.api import integrations as integrations_module
from media_manager.web.api.auth import get_current_user
from media_manager.web.app import app
from tests.test_api_integrations import _fake_config, _make_upcoming_movies_db, _override_db_with_config


def _user(role="user", name="bob"):
    return SimpleNamespace(id="u-sec", username=name, role=role, must_change_password=False,
                           totp_enabled=False, is_active=True, permissions=0)


ADMIN_ONLY = [
    "/api/v1/playback/items",
    "/api/v1/integrations/directories",
    "/api/v1/integrations/syncthing/downloads",
    "/api/v1/integrations/syncthing/history",
    "/api/v1/integrations/sabnzbd/queue",
    "/api/v1/integrations/sabnzbd/history",
    "/api/v1/integrations/watcher-status",
]


class _Base(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.as_user(_user())
        self.addCleanup(app.dependency_overrides.clear)

    def as_user(self, user):
        app.dependency_overrides[get_current_user] = lambda: user


class TestAdminOnlyReads(_Base):
    def test_non_admin_gets_403(self):
        for path in ADMIN_ONLY:
            self.assertEqual(self.client.get(path).status_code, 403, path)

    def test_download_queue_is_redacted_for_non_admins(self):
        app.dependency_overrides[get_async_db] = _override_db_with_config(_fake_config("radarr"))
        record = {"id": 7, "title": "Rel.Name", "movie": {"title": "Film", "id": 3}, "size": 10, "sizeleft": 5,
                  "status": "downloading", "indexer": "secret-indexer", "downloadClient": "client",
                  "errorMessage": "/mnt/host/path", "protocol": "usenet"}
        with patch.object(integrations_module, "RadarrClient") as radarr, \
             patch.object(integrations_module, "SonarrClient") as sonarr:
            radarr.return_value.get_queue = AsyncMock(return_value=[record])
            sonarr.return_value.get_queue = AsyncMock(return_value=[])
            mine = self.client.get("/api/v1/integrations/download-queue").json()["queue"][0]
            self.as_user({"username": "admin", "role": "admin"})
            full = self.client.get("/api/v1/integrations/download-queue").json()["queue"][0]
        self.assertEqual((mine["title"], mine["progress_pct"], mine["status"]), ("Film", 50.0, "downloading"))
        for key in ("indexer", "download_client", "protocol", "error_message", "id", "movie_id"):
            self.assertNotIn(key, mine)
        self.assertEqual(full["indexer"], "secret-indexer")


class TestRequesterNames(_Base):
    def test_helper_blanks_other_peoples_names(self):
        import asyncio
        from media_manager.web.api.integrations_requests import redact_requesters
        items = [{"requested_by": "alice"}, {"requested_by": "bob"}, {}]
        asyncio.run(redact_requesters(None, _user(), items))
        self.assertEqual([i.get("requested_by") for i in items], [None, "bob", None])

    def test_metadata_cache_is_not_mutated_and_name_is_hidden(self):
        key = "movie:secfilm"
        integrations_module.IN_MEMORY_METADATA_CACHE[key] = {"tmdb_id": 5, "overview": "o"}
        self.addCleanup(integrations_module.IN_MEMORY_METADATA_CACHE.pop, key, None)
        with patch.object(integrations_module, "_get_request_user_mappings",
                          AsyncMock(return_value=({5: "alice"}, {}, {}))):
            theirs = self.client.get("/api/v1/integrations/metadata?title=secfilm").json()
            self.as_user(_user("admin"))
            admin = self.client.get("/api/v1/integrations/metadata?title=secfilm").json()
        self.assertIsNone(theirs["metadata"]["requested_by"])
        self.assertEqual(admin["metadata"]["requested_by"], "alice")


class TestMediaDetailRedaction(_Base):
    def test_non_admin_sees_no_path_codecs_score_or_requester(self):
        integrations_module.IN_MEMORY_CAST_CACHE.clear()
        app.dependency_overrides[get_async_db] = _make_upcoming_movies_db(
            tmdb_config=_fake_config("tmdb"), local_titles=["Main Movie"])
        with patch.object(integrations_module, "TMDbClient") as tmdb, \
             patch.object(integrations_module, "_get_request_user_mappings",
                          AsyncMock(return_value=({1: "alice"}, {}, {}))):
            c = tmdb.return_value
            c.get_movie_details = AsyncMock(return_value={
                "id": 1, "title": "Main Movie", "genres": [], "credits": {"cast": []}, "videos": {"results": []}})
            for name in ("get_movie_recommendations", "get_similar_movies", "get_movie_watch_providers"):
                setattr(c, name, AsyncMock(return_value=[]))
            data = self.client.get("/api/v1/integrations/media-detail?tmdb_id=1&type=movie").json()
        self.assertIsNone(data["requested_by"])
        self.assertEqual(len(data["local_files"]), 1)
        for key in ("path", "video_codec", "audio_codec", "quality_score", "storage_volume"):
            self.assertNotIn(key, data["local_files"][0])


if __name__ == "__main__":
    unittest.main()
