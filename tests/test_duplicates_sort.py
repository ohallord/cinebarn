"""Duplicates API: groups ranked by reclaimable bytes by default, ?sort= control."""
import unittest
from datetime import datetime, timedelta

from fastapi.testclient import TestClient

from media_manager.database import SyncSessionLocal
from media_manager.models import DuplicateGroup, MediaItem
from media_manager.web.app import app

SMALL = "_UT_Sort_Zeta_Small_"
BIG = "_UT_Sort_Alpha_Big_"


def _item(path, title, size, score, group_id):
    return MediaItem(path=path, storage_volume="/media/Movies", title=title, media_type="movie",
                     resolution="1080p", height=1080, width=1920, video_codec="h264",
                     audio_codec="AAC", audio_channels=2, bitrate=1, size_bytes=size,
                     quality_score=score, file_created_at=datetime.utcnow(), duplicate_group_id=group_id)


class TestDuplicatesSort(unittest.TestCase):
    def setUp(self):
        from media_manager.web.api.auth import get_current_user, get_admin_user
        from media_manager.web.api import inventory
        admin = {"username": "admin", "role": "admin"}
        app.dependency_overrides[get_current_user] = lambda: admin
        app.dependency_overrides[get_admin_user] = lambda: admin
        inventory.clear_duplicates_cache()
        self.client = TestClient(app)
        s = SyncSessionLocal()
        now = datetime.utcnow()
        # SMALL is the newest group but reclaims little; BIG is older and reclaims more.
        small = DuplicateGroup(group_key="_ut_sort_small", media_title=SMALL, season_episode="Movie",
                               total_count=2, updated_at=now)
        big = DuplicateGroup(group_key="_ut_sort_big", media_title=BIG, season_episode="Movie",
                             total_count=2, updated_at=now - timedelta(days=30))
        s.add_all([small, big])
        s.flush()
        s.add_all([
            _item("/media/Movies/_ut_sort_small_a.mkv", SMALL, 1_000, 900, small.id),
            _item("/media/Movies/Small (2020)/_ut_sort_small_b.mkv", SMALL, 500, 100, small.id),
            _item("/media/Movies/_ut_sort_big_a.mkv", BIG, 9_000_000, 900, big.id),
            _item("/media/Movies/Big (2020)/_ut_sort_big_b.mkv", BIG, 8_000_000, 100, big.id),
        ])
        s.commit()
        s.close()

    def tearDown(self):
        from media_manager.web.api import inventory
        app.dependency_overrides.clear()
        inventory.clear_duplicates_cache()
        s = SyncSessionLocal()
        s.query(MediaItem).filter(MediaItem.title.in_([SMALL, BIG])).delete(synchronize_session=False)
        s.query(DuplicateGroup).filter(DuplicateGroup.media_title.in_([SMALL, BIG])).delete(synchronize_session=False)
        s.commit()
        s.close()

    def _titles(self, **params):
        res = self.client.get("/api/v1/inventory/duplicates", params=params)
        self.assertEqual(res.status_code, 200, res.text)
        return [g["media_title"] for g in res.json()["groups"] if g["media_title"] in (SMALL, BIG)]

    def test_default_is_largest_reclaimable_first(self):
        self.assertEqual(self._titles(), [BIG, SMALL])

    def test_sort_reclaimable_explicit(self):
        self.assertEqual(self._titles(sort="reclaimable", force_refresh="true"), [BIG, SMALL])

    def test_sort_updated_is_newest_first(self):
        self.assertEqual(self._titles(sort="updated", force_refresh="true"), [SMALL, BIG])

    def test_sort_title_is_alphabetical(self):
        self.assertEqual(self._titles(sort="title", force_refresh="true"), [BIG, SMALL])

    def test_cached_response_honours_sort(self):
        self._titles(force_refresh="true")
        self.assertEqual(self._titles(sort="updated"), [SMALL, BIG])

    def test_bogus_sort_is_422(self):
        res = self.client.get("/api/v1/inventory/duplicates", params={"sort": "bogus"})
        self.assertEqual(res.status_code, 422)


if __name__ == "__main__":
    unittest.main()
