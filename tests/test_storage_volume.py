"""storage_volume must be the real volume of a file: indexing resolves it (no
"/media" default), deletion/purge safety checks the resolved volume, and
`fix-storage-volumes` backfills stale rows (dry run unless --apply)."""
import os
import tempfile
import unittest
from datetime import datetime
from unittest.mock import patch

from click.testing import CliRunner

import main
from media_manager.database import SyncSessionLocal
from media_manager.models import MediaItem
from media_manager.quality import item_volume_is_healthy, resolve_volume
from media_manager.scanner import process_file

ROOT = "/tmp/_sv_root_"


class TestResolveVolume(unittest.TestCase):
    def test_longest_configured_root_wins(self):
        roots = ["/vol/Tv", "/vol/Tv/Sub", "/vol/Movies"]
        self.assertEqual(resolve_volume("/vol/Tv/Sub/a/b.mkv", roots), "/vol/Tv/Sub")
        self.assertEqual(resolve_volume("/vol/Tv/x.mkv", roots), "/vol/Tv")

    def test_sibling_prefix_is_not_a_match(self):
        with patch("os.path.ismount", return_value=False):
            self.assertEqual(resolve_volume("/vol/disk2/x.mkv", ["/vol/Tv"]), "/")

    def test_falls_back_to_mount_point(self):
        with patch("os.path.ismount", side_effect=lambda p: p == "/vol/disk"):
            self.assertEqual(resolve_volume("/vol/disk/a/b/c.mkv", []), "/vol/disk")

    def test_never_defaults_to_media(self):
        self.assertNotEqual(resolve_volume("/vol/disk2/Shrinking - 3x01.mkv", []), "/media")


class TestItemVolumeHealth(unittest.TestCase):
    def test_ignores_stale_stored_volume(self):
        item = type("I", (), {"path": "/vol/disk2/a.mkv", "storage_volume": "/media"})()
        with patch("media_manager.quality.MEDIA_DIRECTORIES", ["/vol/disk2"]), \
             patch("media_manager.quality.volume_is_healthy", return_value=False) as healthy:
            self.assertFalse(item_volume_is_healthy(item))
        healthy.assert_called_once_with("/vol/disk2")


class TestProcessFileVolume(unittest.TestCase):
    def test_default_volume_is_resolved_not_media(self):
        d = tempfile.mkdtemp(prefix="_sv_pf_")
        path = os.path.join(d, "Example.Movie.2010.mkv")
        open(path, "wb").close()
        meta = {"resolution_label": "1080p", "video_codec": "h264", "audio_codec": "aac",
                "audio_channels": 2, "bit_rate": 1000, "size": 10, "height": 1080, "width": 1920}
        try:
            with patch("media_manager.quality.MEDIA_DIRECTORIES", [d]), \
                 patch("media_manager.scanner.get_video_metadata", return_value=meta):
                process_file(path)
            s = SyncSessionLocal()
            try:
                self.assertEqual(s.query(MediaItem).filter_by(path=path).one().storage_volume, d)
                s.query(MediaItem).filter_by(path=path).delete()
                s.commit()
            finally:
                s.close()
        finally:
            os.remove(path)
            os.rmdir(d)


class TestFixStorageVolumesCli(unittest.TestCase):
    def setUp(self):
        self.path = f"{ROOT}/Shrinking - 3x01.mkv"
        s = SyncSessionLocal()
        try:
            s.add(MediaItem(path=self.path, storage_volume="/media", title="_SvFix_", media_type="tv",
                            resolution="1080p", height=1080, width=1920, video_codec="h264",
                            audio_codec="aac", audio_channels=2, bitrate=1, size_bytes=1,
                            quality_score=1, file_created_at=datetime.utcnow()))
            s.commit()
        finally:
            s.close()

    def tearDown(self):
        s = SyncSessionLocal()
        try:
            s.query(MediaItem).filter_by(path=self.path).delete()
            s.commit()
        finally:
            s.close()

    def _volume(self):
        s = SyncSessionLocal()
        try:
            return s.query(MediaItem).filter_by(path=self.path).one().storage_volume
        finally:
            s.close()

    def test_dry_run_reports_and_writes_nothing_then_apply_writes(self):
        runner = CliRunner()
        with patch("media_manager.quality.MEDIA_DIRECTORIES", [ROOT]):
            out = runner.invoke(main.cli, ["fix-storage-volumes"])
            self.assertEqual(out.exit_code, 0, out.output)
            self.assertIn(f"/media -> {ROOT}", out.output)
            self.assertIn("dry run", out.output)
            self.assertEqual(self._volume(), "/media")

            out = runner.invoke(main.cli, ["fix-storage-volumes", "--apply"])
            self.assertEqual(out.exit_code, 0, out.output)
            self.assertIn("updated", out.output)
            self.assertEqual(self._volume(), ROOT)

            out = runner.invoke(main.cli, ["fix-storage-volumes", "--apply"])
            self.assertIn("0 rows updated", out.output)


if __name__ == "__main__":
    unittest.main()
