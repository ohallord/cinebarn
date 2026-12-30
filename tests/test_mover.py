import os
import tempfile
import unittest
from datetime import datetime
from unittest.mock import patch

from media_manager.mover import move_if_better
from media_manager.database import SyncSessionLocal
from media_manager.models import MediaItem, FileMoveLog
from media_manager.quality import calculate_quality_score

GOOD_METADATA = {
    "resolution_label": "1080p", "height": 1080, "width": 1920,
    "video_codec": "h264", "audio_codec": "AC3", "audio_channels": 6,
    "bit_rate": 5_000_000,
}


class _MoverTestBase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.dest_dir = os.path.join(self.tmpdir.name, "dest")
        self.seeded_ids = []

    def tearDown(self):
        self.tmpdir.cleanup()
        if self.seeded_ids:
            session = SyncSessionLocal()
            try:
                session.query(MediaItem).filter(MediaItem.id.in_(self.seeded_ids)).delete(synchronize_session=False)
                session.commit()
            finally:
                session.close()
        session = SyncSessionLocal()
        try:
            session.query(FileMoveLog).filter(FileMoveLog.media_title.like("MoverTest%")).delete(synchronize_session=False)
            session.commit()
        finally:
            session.close()

    def _make_src(self, name="MoverTestMovie (2020).mkv", size=1000):
        src = os.path.join(self.tmpdir.name, name)
        with open(src, "wb") as f:
            f.write(b"0" * size)
        return src

    def _seed_existing(self, title, score, media_type="movie", season=None, episode=None, path=None):
        session = SyncSessionLocal()
        try:
            item = MediaItem(
                path=path or f"/tmp/_mover_seed_/{title}.mkv", storage_volume="/tmp",
                title=title, media_type=media_type, season=season, episode=episode,
                resolution="720p", height=720, width=1280,
                video_codec="h264", audio_codec="AAC", audio_channels=2,
                bitrate=1_000_000, size_bytes=1, quality_score=score,
                file_created_at=datetime.utcnow(),
            )
            session.add(item)
            session.commit()
            self.seeded_ids.append(item.id)
        finally:
            session.close()

class TestMoveIfBetter(_MoverTestBase):
    def test_source_missing_returns_false(self):
        result = move_if_better("/tmp/_mover_test_/does_not_exist.mkv", self.dest_dir)
        self.assertFalse(result)

    @patch("media_manager.mover.get_video_metadata", return_value={"resolution_label": "Unknown"})
    def test_bad_metadata_returns_false(self, mock_meta):
        src = self._make_src()
        result = move_if_better(src, self.dest_dir)
        self.assertFalse(result)

    @patch("media_manager.mover.process_file")
    @patch("media_manager.mover.get_video_metadata", return_value=GOOD_METADATA)
    def test_new_media_moves_successfully(self, mock_meta, mock_process_file):
        src = self._make_src()
        result = move_if_better(src, self.dest_dir, media_type="movie")
        self.assertTrue(result)
        dest_path = os.path.join(self.dest_dir, os.path.basename(src))
        self.assertTrue(os.path.exists(dest_path))
        # Source is truncated (copy-then-truncate), not removed.
        self.assertTrue(os.path.exists(src))
        self.assertEqual(os.path.getsize(src), 0)
        mock_process_file.assert_called_once_with(dest_path)

    @patch("media_manager.mover.process_file")
    @patch("media_manager.mover.get_video_metadata", return_value=GOOD_METADATA)
    def test_skips_when_existing_is_better(self, mock_meta, mock_process_file):
        self._seed_existing("MoverTestMovie", score=999999)
        src = self._make_src()
        result = move_if_better(src, self.dest_dir, media_type="movie")
        self.assertFalse(result)
        mock_process_file.assert_not_called()

        session = SyncSessionLocal()
        try:
            log = session.query(FileMoveLog).filter_by(source_path=src).first()
            self.assertIsNotNone(log)
            self.assertEqual(log.status, "SKIPPED_QUALITY")
        finally:
            session.close()

    @patch("media_manager.mover.process_file")
    @patch("media_manager.mover.get_video_metadata", return_value=GOOD_METADATA)
    def test_replaces_when_new_is_better(self, mock_meta, mock_process_file):
        self._seed_existing("MoverTestMovie", score=1)
        src = self._make_src()
        result = move_if_better(src, self.dest_dir, media_type="movie")
        self.assertTrue(result)
        mock_process_file.assert_called_once()

    @patch("media_manager.mover.process_file")
    @patch("media_manager.mover.shutil.copy2")
    @patch("media_manager.mover.get_video_metadata", return_value=GOOD_METADATA)
    def test_copy_verification_failure_logged(self, mock_meta, mock_copy2, mock_process_file):
        src = self._make_src()
        mock_copy2.return_value = None  # doesn't actually create the dest file
        result = move_if_better(src, self.dest_dir, media_type="movie")
        self.assertFalse(result)
        mock_process_file.assert_not_called()

        session = SyncSessionLocal()
        try:
            log = session.query(FileMoveLog).filter_by(source_path=src).first()
            self.assertIsNotNone(log)
            self.assertEqual(log.status, "FAILED")
        finally:
            session.close()

    @patch("media_manager.mover.get_video_metadata", side_effect=RuntimeError("boom"))
    def test_unexpected_exception_is_caught_and_rolled_back(self, mock_meta):
        src = self._make_src()
        result = move_if_better(src, self.dest_dir, media_type="movie")
        self.assertFalse(result)

    @patch("media_manager.mover.process_file")
    @patch("media_manager.mover.get_video_metadata", return_value=GOOD_METADATA)
    def test_tv_type_inferred_from_path(self, mock_meta, mock_process_file):
        src = os.path.join(self.tmpdir.name, "MoverTestShow.S01E01.mkv")
        with open(src, "wb") as f:
            f.write(b"0" * 1000)
        result = move_if_better(src, os.path.join(self.tmpdir.name, "tvshows_dest"), media_type=None)
        self.assertTrue(result)

    @patch("media_manager.mover.process_file")
    @patch("media_manager.mover.get_video_metadata", return_value=GOOD_METADATA)
    def test_letters_tv_inside_a_name_do_not_override_movie(self, mock_meta, mock_process_file):
        """Regression: a source under /tmp/x7kytv0i/ was compared with TV rows,
        so the better movie copy was missed and the new file moved anyway."""
        self._seed_existing("MoverTestMovie", score=999999)
        for folder in ("x7kytv0i", "MoverTestMovie.2020.HDTV", "tv"):
            for media_type in ("movie", None):
                if folder == "tv" and media_type is None:
                    continue
                with self.subTest(folder=folder, media_type=media_type):
                    os.makedirs(os.path.join(self.tmpdir.name, folder), exist_ok=True)
                    src = self._make_src(os.path.join(folder, "MoverTestMovie (2020).mkv"))
                    self.assertFalse(move_if_better(src, self.dest_dir, media_type=media_type))
                    self.assertEqual(os.path.getsize(src), 1000)
        mock_process_file.assert_not_called()


class TestMoveIfBetterTvSeries(_MoverTestBase):
    """TV files are matched on series + season/episode and land in the show's
    season folder (regression: loose root copies next to Show/Season N/)."""

    LOOSE = "MoverTestShow - 3x01 - My Bad WEBRip-1080p.mkv"

    def _organized_seed(self, score):
        path = os.path.join(self.dest_dir, "MoverTestShow", "Season 3", "3x01 - My Bad.mkv")
        # MediaItem.title for season-folder files is the EPISODE title.
        self._seed_existing("My Bad", score, media_type="tv", season=3, episode=1, path=path)
        return path

    @patch("media_manager.mover.process_file")
    @patch("media_manager.mover.get_video_metadata", return_value=GOOD_METADATA)
    def test_existing_organized_copy_matched_by_series_not_episode_title(self, mock_meta, mock_process_file):
        self._organized_seed(score=999999)
        src = self._make_src(self.LOOSE)
        self.assertFalse(move_if_better(src, self.dest_dir, media_type="tv"))
        self.assertFalse(os.path.exists(os.path.join(self.dest_dir, self.LOOSE)))
        mock_process_file.assert_not_called()

    @patch("media_manager.mover.process_file")
    @patch("media_manager.mover.get_video_metadata", return_value=GOOD_METADATA)
    def test_better_copy_goes_into_existing_season_folder(self, mock_meta, mock_process_file):
        seed = self._organized_seed(score=1)
        src = self._make_src(self.LOOSE)
        self.assertTrue(move_if_better(src, self.dest_dir, media_type="tv"))
        expected = os.path.join(os.path.dirname(seed), self.LOOSE)
        self.assertTrue(os.path.exists(expected))
        self.assertFalse(os.path.exists(os.path.join(self.dest_dir, self.LOOSE)))
        mock_process_file.assert_called_once_with(expected)

    @patch("media_manager.mover.process_file")
    @patch("media_manager.mover.get_video_metadata", return_value=GOOD_METADATA)
    def test_same_season_sibling_folder_reused(self, mock_meta, mock_process_file):
        sibling = os.path.join(self.dest_dir, "MoverTestShow", "Season 03", "3x02 - Other.mkv")
        self._seed_existing("Other", 1, media_type="tv", season=3, episode=2, path=sibling)
        src = self._make_src(self.LOOSE)
        self.assertTrue(move_if_better(src, self.dest_dir, media_type="tv"))
        self.assertTrue(os.path.exists(os.path.join(os.path.dirname(sibling), self.LOOSE)))

    @patch("media_manager.mover.process_file")
    @patch("media_manager.mover.get_video_metadata", return_value=GOOD_METADATA)
    def test_new_series_creates_show_and_season_folders(self, mock_meta, mock_process_file):
        src = self._make_src("MoverTestNewShow.S02E05.1080p.WEB-DL.mkv")
        self.assertTrue(move_if_better(src, self.dest_dir, media_type="tv"))
        expected = os.path.join(self.dest_dir, "MoverTestNewShow", "Season 2", os.path.basename(src))
        self.assertTrue(os.path.exists(expected))

    @patch("media_manager.mover.process_file")
    @patch("media_manager.mover.get_video_metadata", return_value=GOOD_METADATA)
    def test_existing_show_dir_on_disk_reused_case_insensitively(self, mock_meta, mock_process_file):
        os.makedirs(os.path.join(self.dest_dir, "movertest disk show"))
        src = self._make_src("MoverTest.Disk.Show.S01E02.1080p.mkv")
        self.assertTrue(move_if_better(src, self.dest_dir, media_type="tv"))
        expected = os.path.join(self.dest_dir, "movertest disk show", "Season 1", os.path.basename(src))
        self.assertTrue(os.path.exists(expected))

    @patch("media_manager.mover.process_file")
    @patch("media_manager.mover.get_video_metadata", return_value=GOOD_METADATA)
    def test_old_copy_is_never_deleted(self, mock_meta, mock_process_file):
        seed = self._organized_seed(score=1)
        os.makedirs(os.path.dirname(seed), exist_ok=True)
        with open(seed, "wb") as f:
            f.write(b"1")
        src = self._make_src(self.LOOSE)
        self.assertTrue(move_if_better(src, self.dest_dir, media_type="tv"))
        self.assertTrue(os.path.exists(seed))


class TestMoveIfBetterScoring(_MoverTestBase):
    """The new download is scored with its path, like library copies, but never
    gets credit for tags the existing copy lost when it was renamed."""

    def _seed(self, path, score, **fields):
        self._seed_existing("MoverTestScore", score, path=path)
        session = SyncSessionLocal()
        try:
            item = session.query(MediaItem).filter_by(path=path).one()
            for k, v in fields.items():
                setattr(item, k, v)
            session.commit()
        finally:
            session.close()

    def _score(self, path, audio="ac3"):
        return calculate_quality_score("1080p", 1080, audio, 6, 5_000_000, path=path, video_codec="h264")

    def _move(self, name, meta=None):
        src = self._make_src(name)
        with patch("media_manager.mover.process_file"), \
                patch("media_manager.mover.get_video_metadata", return_value=meta or GOOD_METADATA):
            return move_if_better(src, self.dest_dir, media_type="movie")

    def test_source_tag_counts_against_a_tagged_copy(self):
        old = "/tmp/_mover_seed_/MoverTestScore.1080p.HDTV.mkv"
        self._seed(old, self._score(old))
        dest = self._move("MoverTestScore (2020) 1080p BluRay.mkv")
        self.assertEqual(dest, os.path.join(self.dest_dir, "MoverTestScore (2020) 1080p BluRay.mkv"))

    def test_renamed_copy_is_not_beaten_by_a_tag_alone(self):
        old = "/tmp/_mover_seed_/MoverTestScore (2020).mkv"
        self._seed(old, self._score(old))
        for name in ("MoverTestScore (2020) BluRay.mkv", "MoverTestScore (2020) Remux.mkv",
                     "MoverTestScore (2020) HDR10.mkv", "MoverTestScore (2020) PROPER.mkv"):
            with self.subTest(name=name):
                self.assertFalse(self._move(name))

    def test_hdr_counts_when_existing_copy_was_probed_sdr(self):
        old = "/tmp/_mover_seed_/MoverTestScore (2020).mkv"
        self._seed(old, self._score(old), hdr_format="sdr")
        self.assertTrue(self._move("MoverTestScore (2020) HDR10.mkv"))

    def test_stale_row_is_reprobed_before_comparing_audio(self):
        old = os.path.join(self.tmpdir.name, "MoverTestScore.old.mkv")
        with open(old, "wb") as f:
            f.write(b"1")
        self._seed(old, self._score(old, "truehd"), audio_codec="truehd")
        atmos = dict(GOOD_METADATA, audio_codec="truehd atmos")
        # Both files are really Atmos: no upgrade, whatever the old row says.
        self.assertFalse(self._move("MoverTestScore (2020).mkv", meta=atmos))

    def test_stale_row_that_cannot_be_probed_gives_no_subtype_credit(self):
        old = "/tmp/_mover_seed_/MoverTestScore.gone.mkv"
        self._seed(old, self._score(old, "truehd"), audio_codec="truehd")
        atmos = dict(GOOD_METADATA, audio_codec="truehd atmos")
        self.assertFalse(self._move("MoverTestScore (2020).mkv", meta=atmos))

    def test_every_existing_copy_must_be_beaten(self):
        self._seed("/tmp/_mover_seed_/MoverTestScore.a.mkv", 1)
        self._seed("/tmp/_mover_seed_/MoverTestScore.b.mkv", 999999)
        self.assertFalse(self._move("MoverTestScore (2020).mkv"))


if __name__ == "__main__":
    unittest.main()
