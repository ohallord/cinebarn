"""Delete-worse selection: multi-episode files are never deleted, and an
organized season-folder copy is kept over a loose volume-root file."""
import unittest
from types import SimpleNamespace

from media_manager.quality import (
    is_loose_file,
    is_multi_episode,
    plan_duplicate_group,
    render_dedupe_plan,
)


def _cand(path, score, size=100, volume="/mnt/TvShows", id=None):
    return SimpleNamespace(id=id or path, path=path, quality_score=score, size_bytes=size, storage_volume=volume)


class TestIsMultiEpisode(unittest.TestCase):
    def test_multi_episode_patterns(self):
        for name in (
            "/mnt/Tv/Ed, Edd n Eddy/Season 1/1x01-02 - Pilot.mkv",
            "/mnt/Tv/Show/Season 1/Show.S01E01-E02.mkv",
            "/mnt/Tv/Show/Season 1/Show.S01E01E02.1080p.mkv",
            "/mnt/Tv/Show/Season 1/Show - S01E01-02 - Two Parter.mkv",
        ):
            self.assertTrue(is_multi_episode(name), name)

    def test_single_episode_patterns(self):
        for name in (
            "/mnt/Tv/Shrinking/Season 3/3x01 - My Bad.mkv",
            "/mnt/Tv/Shrinking - 3x01 - My Bad WEBRip-1080p.mkv",
            "/mnt/Tv/Show/Season 1/Show.S01E05.1080p.WEB-DL.mkv",
        ):
            self.assertFalse(is_multi_episode(name), name)

    def test_empty_path(self):
        self.assertFalse(is_multi_episode(""))


class TestIsLooseFile(unittest.TestCase):
    def test_volume_root_is_loose(self):
        self.assertTrue(is_loose_file(_cand("/mnt/TvShows/Shrinking - 3x01.mkv", 1)))
        self.assertTrue(is_loose_file(_cand("/mnt/TvShows/x.mkv", 1, volume="/mnt/TvShows/")))

    def test_inside_folder_is_not_loose(self):
        self.assertFalse(is_loose_file(_cand("/mnt/TvShows/Shrinking/Season 3/3x01.mkv", 1)))

    def test_media_root_file_is_loose_even_with_wrong_storage_volume(self):
        # Live rows the mover indexed carry storage_volume="/media" even though
        # the file sits directly in a configured library root.
        from unittest.mock import patch
        with patch("media_manager.quality.MEDIA_DIRECTORIES", ["/mnt/TvLib/", "/mnt/MovieLib"]):
            self.assertTrue(is_loose_file(_cand("/mnt/TvLib/Shrinking - 3x01.mkv", 1, volume="/media")))
            self.assertTrue(is_loose_file(_cand("/mnt/MovieLib/Film-2020.mkv", 1, volume="/media")))
            self.assertFalse(is_loose_file(_cand("/mnt/TvLib/Shrinking/Season 3/3x01.mkv", 1, volume="/media")))

    def test_unknown_volume_uses_season_folder(self):
        self.assertFalse(is_loose_file(_cand("/x/Show/Season 1/a.mkv", 1, volume=None)))
        self.assertTrue(is_loose_file(_cand("/x/a.mkv", 1, volume=None)))


class TestPlanDuplicateGroup(unittest.TestCase):
    def test_highest_score_kept(self):
        a = _cand("/mnt/TvShows/S/Season 1/1x01.mkv", 900)
        b = _cand("/mnt/TvShows/S/Season 1/1x01 - lower.mkv", 100)
        plan = plan_duplicate_group([b, a])
        self.assertIs(plan["keep"], a)
        self.assertEqual(plan["delete"], [b])
        self.assertFalse(plan["loose_override"])

    def test_organized_copy_kept_over_higher_scoring_loose_file(self):
        loose = _cand("/mnt/TvShows/Shrinking - 3x01 - My Bad WEBRip-1080p.mkv", 900)
        organized = _cand("/mnt/TvShows/Shrinking/Season 3/3x01 - My Bad.mkv", 500)
        plan = plan_duplicate_group([loose, organized])
        self.assertIs(plan["keep"], organized)
        self.assertEqual(plan["delete"], [loose])
        self.assertTrue(plan["loose_override"])

    def test_multi_episode_file_never_deleted(self):
        single = _cand("/mnt/TvShows/Ed/Season 1/1x01 - Pilot.mkv", 900)
        multi = _cand("/mnt/TvShows/Ed/Season 1/1x01-02 - Pilot.mkv", 100)
        plan = plan_duplicate_group([single, multi])
        self.assertIs(plan["keep"], single)
        self.assertEqual(plan["delete"], [])
        self.assertEqual(plan["skipped_multi_episode"], [multi])

    def test_protected_item_never_deleted(self):
        a = _cand("/mnt/TvShows/S/Season 1/a.mkv", 900, id="a")
        b = _cand("/mnt/TvShows/S/Season 1/b.mkv", 100, id="b")
        plan = plan_duplicate_group([a, b], protected_ids={"b"})
        self.assertEqual(plan["delete"], [])
        self.assertEqual(plan["skipped_protected"], [b])

    def test_single_or_empty_group_deletes_nothing(self):
        self.assertIsNone(plan_duplicate_group([])["keep"])
        a = _cand("/a/b.mkv", 1)
        self.assertEqual(plan_duplicate_group([a])["delete"], [])

    def test_render_plan_totals(self):
        loose = _cand("/mnt/TvShows/Shrinking - 3x01.mkv", 900, size=2 * 1024 ** 3)
        organized = _cand("/mnt/TvShows/Shrinking/Season 3/3x01.mkv", 500)
        single = _cand("/mnt/TvShows/Ed/Season 1/1x01.mkv", 900)
        multi = _cand("/mnt/TvShows/Ed/Season 1/1x01-02.mkv", 100)
        text, totals = render_dedupe_plan([
            ("Shrinking", "S03E01", [loose, organized]),
            ("Ed", "S01E01", [single, multi]),
            ("Lonely", "S01E01", [single]),
        ])
        self.assertIn("KEEP   [500] /mnt/TvShows/Shrinking/Season 3/3x01.mkv", text)
        self.assertIn("DELETE [900] /mnt/TvShows/Shrinking - 3x01.mkv", text)
        self.assertIn("SKIP-MULTI-EPISODE", text)
        self.assertEqual(totals["groups"], 2)
        self.assertEqual(totals["delete_files"], 1)
        self.assertEqual(totals["delete_bytes"], 2 * 1024 ** 3)
        self.assertEqual(totals["skipped_multi_episode"], 1)
        self.assertEqual(totals["loose_keeper_overrides"], 1)
        self.assertIn("2.00 GB", text)


class TestDedupePreviewCli(unittest.TestCase):
    def setUp(self):
        from datetime import datetime
        from media_manager.database import SyncSessionLocal
        from media_manager.models import MediaItem, DuplicateGroup
        session = SyncSessionLocal()
        try:
            items = [
                MediaItem(path=p, storage_volume="/tmp/_dedupe_cli_vol_", title="_DedupeCli_", media_type="tv",
                          season=1, episode=1, resolution="1080p", height=1080, width=1920, video_codec="h264",
                          audio_codec="aac", audio_channels=2, bitrate=1, size_bytes=size, quality_score=score,
                          file_created_at=datetime.utcnow())
                for p, score, size in (
                    ("/tmp/_dedupe_cli_vol_/DedupeCli - 1x01.mkv", 900, 1024 ** 3),
                    ("/tmp/_dedupe_cli_vol_/DedupeCli/Season 1/1x01 - Pilot.mkv", 500, 5),
                )
            ]
            session.add_all(items)
            session.commit()
            group = DuplicateGroup(group_key="tv:_dedupecli_:S1E1", media_title="_DedupeCli_",
                                   season_episode="S01E01", best_media_id=items[0].id, total_count=2)
            session.add(group)
            session.commit()
            for i in items:
                i.duplicate_group_id = group.id
            session.commit()
            self.item_ids = [i.id for i in items]
            self.group_id = group.id
        finally:
            session.close()

    def tearDown(self):
        from media_manager.database import SyncSessionLocal
        from media_manager.models import MediaItem, DuplicateGroup
        session = SyncSessionLocal()
        try:
            session.query(MediaItem).filter(MediaItem.id.in_(self.item_ids)).delete(synchronize_session=False)
            session.query(DuplicateGroup).filter_by(id=self.group_id).delete(synchronize_session=False)
            session.commit()
        finally:
            session.close()

    def test_preview_prints_plan_and_deletes_nothing(self):
        import os
        import tempfile
        from click.testing import CliRunner
        import main
        from media_manager.database import SyncSessionLocal
        from media_manager.models import MediaItem
        runner = CliRunner()
        out = runner.invoke(main.cli, ["dedupe-preview"])
        self.assertEqual(out.exit_code, 0, out.output)
        self.assertIn("KEEP   [500] /tmp/_dedupe_cli_vol_/DedupeCli/Season 1/1x01 - Pilot.mkv", out.output)
        self.assertIn("DELETE [900] /tmp/_dedupe_cli_vol_/DedupeCli - 1x01.mkv", out.output)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "plan.txt")
            out = runner.invoke(main.cli, ["dedupe-preview", "--output", path])
            self.assertEqual(out.exit_code, 0, out.output)
            self.assertIn("Dedupe plan (dry run", out.output)
            with open(path) as f:
                self.assertIn("DELETE [900]", f.read())
        session = SyncSessionLocal()
        try:
            self.assertEqual(session.query(MediaItem).filter(MediaItem.id.in_(self.item_ids)).count(), 2)
        finally:
            session.close()

    def test_swap_lock_failure_still_plans(self):
        from unittest.mock import patch
        from media_manager.database import SyncSessionLocal
        from media_manager.quality import dedupe_plan_from_session
        session = SyncSessionLocal()
        try:
            with patch("media_manager.web.services.transcode_jobs.swap_locked_sync", side_effect=RuntimeError("x")):
                text, totals = dedupe_plan_from_session(session)
        finally:
            session.close()
        self.assertIn("_DedupeCli_", text)
        self.assertGreaterEqual(totals["delete_files"], 1)


if __name__ == "__main__":
    unittest.main()
