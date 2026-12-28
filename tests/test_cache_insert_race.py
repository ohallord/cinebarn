"""Two library files can share a title: concurrent lookups must not collide on the cache's unique key."""
import asyncio
import os
import unittest
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from media_manager.config import DB_PATH
from media_manager.models import ArtworkCache, MediaItem, MetadataCache, MovieCastCache, User
from media_manager.web.api import integrations as core
from media_manager.web.api import integrations_artwork as artwork_api


class _RacingSession(AsyncSession):
    """Holds each session after its first read of `table` until both have read it (both see a miss)."""

    def __init__(self, *args, table, seen, both, **kwargs):
        super().__init__(*args, **kwargs)
        self.table, self.seen, self.both, self.waited = table, seen, both, False

    async def execute(self, statement, *args, **kwargs):
        result = await super().execute(statement, *args, **kwargs)
        if not self.waited and str(statement).startswith("SELECT") and self.table in str(statement):
            self.waited = True
            self.seen.append(self)
            if len(self.seen) == 2:
                self.both.set()
            await asyncio.wait_for(self.both.wait(), 5)
        return result


class TestConcurrentCacheInsert(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{DB_PATH}", connect_args={"timeout": 10})
        self.title = f"Race {uuid.uuid4().hex[:8]}"
        self.key = f"movie:{self.title.lower()}"

    async def asyncTearDown(self):
        async with AsyncSession(self.engine) as db:
            await db.execute(delete(ArtworkCache).where(ArtworkCache.title == self.title))
            await db.execute(delete(MetadataCache).where(MetadataCache.title == self.title))
            await db.execute(delete(MovieCastCache).where(MovieCastCache.tmdb_id == 987654))
            await db.execute(delete(MediaItem).where(MediaItem.title == self.title))
            await db.execute(delete(User).where(User.username == self.title))
            await db.commit()
        await self.engine.dispose()
        core.IN_MEMORY_ARTWORK_CACHE.pop(self.key, None)
        core.IN_MEMORY_METADATA_CACHE.pop(self.key, None)
        core.IN_MEMORY_METADATA_CACHE.pop(f"episode:{self.title.lower()}:s1:e1", None)
        core.IN_MEMORY_CAST_CACHE.pop(987654, None)

    async def _race(self, table, call):
        seen, both = [], asyncio.Event()

        async def one():
            async with _RacingSession(self.engine, table=table, seen=seen, both=both,
                                      expire_on_commit=False) as db:
                return await call(db)

        with patch.object(core.logger, "warning") as warning:
            results = await asyncio.gather(one(), one(), return_exceptions=True)
        self.assertEqual([str(c) for c in warning.call_args_list], [])
        for result in results:
            if isinstance(result, BaseException):
                raise result
        return results

    async def _rows(self, model, column, value):
        async with AsyncSession(self.engine) as db:
            return (await db.execute(select(func.count()).select_from(model).where(column == value))).scalar_one()

    async def test_artwork_from_apis(self):
        await self._race("artwork_cache", lambda db: artwork_api.get_media_artwork(
            title=self.title, type="movie", tmdb_id=None, tvdb_id=None, db=db, user=None))
        self.assertEqual(await self._rows(ArtworkCache, ArtworkCache.cache_key, self.key), 1)

    async def test_artwork_from_local_disk_keeps_both_posters(self):
        async with AsyncSession(self.engine) as db:
            db.add(User(username=self.title, role="user"))
            db.add(MediaItem(
                path=f"/media/{self.title}/movie.mkv", storage_volume="v", title=self.title,
                media_type="movie", resolution="1080p", height=1080, width=1920, video_codec="h264",
                audio_codec="aac", audio_channels=2, bitrate=1, size_bytes=1, quality_score=1,
                file_created_at=func.now()))
            await db.commit()

        async def call(db):
            # the request's user is loaded by the same session, as the auth dependency does
            user = (await db.execute(select(User).where(User.username == self.title))).scalar_one()
            return await artwork_api.get_media_artwork(
                title=self.title, type="movie", tmdb_id=None, tvdb_id=None, db=db, user=user)

        art = {"poster": "/media/x/poster.jpg", "background": None, "logo": None, "banner": None}
        with patch.object(core, "find_local_artwork", return_value=art):
            results = await self._race("artwork_cache", call)
        self.assertTrue(all(r["artwork"]["poster"] for r in results))
        self.assertEqual(await self._rows(ArtworkCache, ArtworkCache.cache_key, self.key), 1)

    async def test_metadata(self):
        await self._race("metadata_cache", lambda db: artwork_api._get_media_metadata_impl(
            self.title, "movie", None, None, None, db))
        self.assertEqual(await self._rows(MetadataCache, MetadataCache.cache_key, self.key), 1)

    async def test_episode_metadata(self):
        await self._race("metadata_cache", lambda db: artwork_api.get_tv_episode_metadata(
            show_title=self.title, season=1, episode=1, db=db))
        key = f"episode:{self.title.lower()}:s1:e1"
        self.assertEqual(await self._rows(MetadataCache, MetadataCache.cache_key, key), 1)

    async def test_cast_and_trailer(self):
        client = MagicMock()
        client.get_movie_details = AsyncMock(return_value={"credits": {"cast": []}})
        client.extract_trailer_url = MagicMock(return_value=None)
        await self._race("movie_cast_cache", lambda db: core._get_cast_and_trailer(client, [987654], db))
        self.assertEqual(await self._rows(MovieCastCache, MovieCastCache.tmdb_id, 987654), 1)
