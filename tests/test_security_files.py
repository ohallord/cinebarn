"""Image proxy limits, symlink and path-traversal guards, and worker-supplied paths."""
import io
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient
from PIL import Image

from media_manager import filebot, mover
from media_manager.web.api import integrations as core, integrations_artwork as art
from media_manager.web.api.auth import get_current_user
from media_manager.web.app import app
from media_manager.web.services import transcode_jobs as jobs
from tests.test_api_integrations_sync_sab_calendar import fake_image_client


def _png():
    buf = io.BytesIO()
    Image.new("RGB", (20, 20), "red").save(buf, format="PNG")
    return buf.getvalue()


class TestImgProxy(unittest.TestCase):
    def setUp(self):
        app.dependency_overrides[get_current_user] = lambda: {"username": "a", "role": "admin"}
        self.addCleanup(app.dependency_overrides.clear)
        self.client = TestClient(app)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        for target, value in (("media_manager.config.MEDIA_DIRECTORIES", [self.dir]),
                              ("media_manager.config.SOURCE_DIRECTORIES", [])):
            p = patch(target, value)
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(core, "CACHE_DIR", self.dir)
        p.start()
        self.addCleanup(p.stop)
        core.IN_MEMORY_THUMB_CACHE.clear()

    def write(self, name, data):
        path = os.path.join(self.dir, name)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def get(self, url, extra=""):
        return self.client.get(f"/api/v1/integrations/imgproxy?url={url}{extra}")

    def test_non_image_extension_is_refused_even_through_a_symlink(self):
        secret = self.write("secret.env", _png())
        link = os.path.join(self.dir, "poster.png")
        os.symlink(secret, link)
        self.assertEqual(self.get(secret).status_code, 404)
        self.assertEqual(self.get(link).status_code, 404)

    def test_oversized_local_file_is_refused(self):
        path = self.write("big.png", _png())
        with patch.object(art, "MAX_IMAGE_BYTES", 10):
            self.assertEqual(self.get(path).status_code, 404)

    def test_oversized_remote_body_is_refused(self):
        with patch.object(art.httpx, "AsyncClient", return_value=fake_image_client(_png())), \
             patch.object(art, "MAX_IMAGE_BYTES", 10):
            self.assertEqual(self.get("https://image.tmdb.org/t/p/w500/a.png").status_code, 404)

    def test_sizes_are_snapped(self):
        for w, h in ((400, 600), (600, 300), (250, 380), (300, 150), (1200, 400), (400, 200), (400, 225), (350, 500)):
            self.assertEqual(art._snap_size(w, h), (w, h))
        self.assertEqual(art._snap_size(351, 2000), (400, 600))
        self.assertEqual(art._snap_size(2000, 50), (1200, 150))

    def test_caches_are_bounded(self):
        with patch.object(art, "MAX_THUMB_CACHE_ENTRIES", 3):
            for i in range(10):
                art._remember_thumb(str(i), b"x")
        self.assertEqual(list(core.IN_MEMORY_THUMB_CACHE), ["7", "8", "9"])
        for i in range(6):
            os.utime(self.write(f"{i}.jpg", b"x"), (i, i))
        art._prune_disk_cache(self.dir, max_files=2)
        self.assertEqual(sorted(os.listdir(self.dir)), ["4.jpg", "5.jpg"])

    def test_artwork_ids_must_be_integers(self):
        res = self.client.get("/api/v1/integrations/artwork?title=x&tmdb_id=../../etc")
        self.assertEqual(res.status_code, 422)


class TestSymlinkAndTraversal(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.realpath(tmp.name)
        self.watched = os.path.join(self.root, "watched")
        self.dest = os.path.join(self.root, "dest")
        os.makedirs(self.watched)
        self.victim = os.path.join(self.root, "victim.mkv")
        with open(self.victim, "wb") as f:
            f.write(b"keep me")

    def _move(self, src, **kw):
        meta = {"resolution_label": "1080p", "height": 1080, "video_codec": "h264", "audio_codec": "AC3"}
        with patch.object(mover, "get_video_metadata", return_value=meta), \
             patch.object(mover, "process_file"):
            return mover.move_if_better(src, self.dest, "movie", **kw)

    def assert_untouched(self):
        with open(self.victim, "rb") as f:
            self.assertEqual(f.read(), b"keep me")

    def test_symlinked_source_is_refused(self):
        link = os.path.join(self.watched, "Zz Sec Film (2001).mkv")
        os.symlink(self.victim, link)
        self.assertFalse(self._move(link))
        self.assert_untouched()

    def test_source_reached_through_a_linked_folder_is_refused(self):
        outside = os.path.join(self.root, "outside")
        os.makedirs(outside)
        os.rename(self.victim, os.path.join(outside, "victim.mkv"))
        self.victim = os.path.join(outside, "victim.mkv")
        os.symlink(outside, os.path.join(self.watched, "sub"))
        self.assertFalse(self._move(os.path.join(self.watched, "sub", "victim.mkv"), source_root=self.watched))
        self.assert_untouched()

    def test_truncate_does_not_follow_a_symlink(self):
        link = os.path.join(self.watched, "l.mkv")
        os.symlink(self.victim, link)
        with self.assertRaises(OSError):
            mover._truncate_no_follow(link)
        self.assert_untouched()

    def test_dot_series_names_are_rejected(self):
        for name in (".", ".."):
            with patch.object(mover, "tv_series_name", return_value=name):
                session = MagicMock()
                session.query.return_value.filter.return_value = []
                with self.assertRaises(ValueError):
                    mover._find_tv_existing(session, "x.mkv", "t", 1, 1, self.dest)
        path = os.path.join(self.watched, ".. - 1x02 - Title.mkv")
        with open(path, "wb") as f:
            f.write(b"v")
        self.assertIsNone(filebot.sonarr_series_title(path))
        self.assertEqual(filebot.file_sonarr_episode(path), [])
        self.assertTrue(os.path.exists(path))


class TestWorkerPaths(unittest.TestCase):
    job = SimpleNamespace(source_path="/media/Show/Ep.mp4", id="abcdef12-3456")

    def test_temp_path_must_be_the_workers_own(self):
        from media_manager.transcode import fsops
        temp = fsops.temp_path_for(fsops.output_path_for(self.job.source_path), self.job.id)
        jobs.check_worker_paths(self.job, None, None, temp)
        for bad in ("/etc/passwd", "/media/Show/Other.mp4", "/media/Show/.Ep.00000000.mm-partial"):
            with self.assertRaises(jobs.JobError, msg=bad):
                jobs.check_worker_paths(self.job, None, None, bad)

    def test_paths_the_worker_produces_are_accepted(self):
        from media_manager.transcode import fsops
        jobs.check_worker_paths(self.job, fsops.output_path_for(self.job.source_path),
                                fsops.backup_path_for(self.job.source_path))
        jobs.check_worker_paths(self.job, None, "/media/Show/Ep.mm-orig")
        jobs.check_worker_paths(self.job, None, None)

    def test_other_paths_are_rejected(self):
        for output, backup in (("/etc/passwd", None), ("/media/Show/Other.mkv", None),
                               (None, "/etc/x.mm-orig"), (None, "/media/Show/Ep.mp4"),
                               (None, "/media/Show/../x.mm-orig")):
            with self.assertRaises(jobs.JobError, msg=(output, backup)):
                jobs.check_worker_paths(self.job, output, backup)


class TestCacheDirFallback(unittest.TestCase):
    def test_no_writable_home_uses_a_private_temp_dir(self):
        with patch.object(art.os, "makedirs", side_effect=PermissionError(13, "denied")):
            path = art._make_cache_dir()
        self.addCleanup(os.rmdir, path)
        self.assertTrue(os.access(path, os.W_OK))


if __name__ == "__main__":
    unittest.main()
