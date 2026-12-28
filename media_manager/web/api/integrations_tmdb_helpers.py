"""TMDb batch fetch, caching and enrichment helpers shared by discovery endpoints (split from integrations.py)."""
import json
import time
import asyncio
from typing import Optional, List, Dict, Any
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from media_manager.database import insert_missing
from media_manager.models import IntegrationConfig, MetadataCache, MovieCastCache

import logging
from media_manager.web.api import integrations as _core

logger = logging.getLogger("media_manager.web.api.integrations")

router = _core.router

async def _get_radarr_tmdb_ids(db: AsyncSession) -> set:
    """
    Caches the set of tmdbIds already present in Radarr for RADARR_LIBRARY_CACHE_TTL_SECONDS
    — short-lived since it needs to reflect the user's own recent adds fairly quickly.
    """
    now = time.time()
    cached = _core.IN_MEMORY_RADARR_LIBRARY_CACHE
    if cached and (now - cached.get("fetched_at", 0)) < _core.RADARR_LIBRARY_CACHE_TTL_SECONDS:
        return cached["tmdb_ids"]

    radarr_res = await db.execute(select(IntegrationConfig).where(IntegrationConfig.service_name == "radarr"))
    radarr_cfg = radarr_res.scalar_one_or_none()
    tmdb_ids = set()
    if radarr_cfg and radarr_cfg.enabled:
        radarr_client = _core.RadarrClient(radarr_cfg.api_url, radarr_cfg.api_key_encrypted, http_client=_core.SHARED_HTTP_CLIENT)
        radarr_movies = await radarr_client.get_movies()
        tmdb_ids = {m.get("tmdbId") for m in radarr_movies if m.get("tmdbId")}

    _core.IN_MEMORY_RADARR_LIBRARY_CACHE.clear()
    _core.IN_MEMORY_RADARR_LIBRARY_CACHE.update({"fetched_at": now, "tmdb_ids": tmdb_ids})
    return tmdb_ids

async def _get_sonarr_tvdb_ids(db: AsyncSession) -> set:
    """
    Caches the set of tvdbIds already present in Sonarr for SONARR_LIBRARY_CACHE_TTL_SECONDS.
    """
    now = time.time()
    cached = _core.IN_MEMORY_SONARR_LIBRARY_CACHE
    if cached and (now - cached.get("fetched_at", 0)) < _core.SONARR_LIBRARY_CACHE_TTL_SECONDS:
        return cached["tvdb_ids"]

    sonarr_res = await db.execute(select(IntegrationConfig).where(IntegrationConfig.service_name == "sonarr"))
    sonarr_cfg = sonarr_res.scalar_one_or_none()
    tvdb_ids = set()
    if sonarr_cfg and sonarr_cfg.enabled:
        sonarr_client = _core.SonarrClient(sonarr_cfg.api_url, sonarr_cfg.api_key_encrypted, http_client=_core.SHARED_HTTP_CLIENT)
        sonarr_series = await sonarr_client.get_series()
        tvdb_ids = {s.get("tvdbId") for s in sonarr_series if s.get("tvdbId")}

    _core.IN_MEMORY_SONARR_LIBRARY_CACHE.clear()
    _core.IN_MEMORY_SONARR_LIBRARY_CACHE.update({"fetched_at": now, "tvdb_ids": tvdb_ids})
    return tvdb_ids

_EMPTY_CAST_TRAILER = {"cast": [], "trailer_url": None}


def _limit_discover_results(filtered: List[Dict[str, Any]], limit: int = _core.DISCOVERY_RESULT_LIMIT) -> List[Dict[str, Any]]:
    ranked = sorted(filtered, key=lambda m: m.get("popularity") or 0, reverse=True)
    return ranked[:limit]


async def _bounded_id_fetches(
    missing_ids: List[int],
    fetch_one,
    *,
    timeout: Optional[float] = None,
    concurrency: Optional[int] = None,
    label: str = "TMDb batch",
) -> List[Any]:
    """Run per-id TMDb fetches with a concurrency cap and an overall deadline.

    On timeout, return whatever completed and skip the rest (empty/default at
    the caller) instead of hanging until the reverse proxy returns HTML 504.
    """
    if timeout is None:
        timeout = _core.TMDB_BATCH_TIMEOUT_SECONDS
    if concurrency is None:
        concurrency = _core.TMDB_BATCH_CONCURRENCY
    if not missing_ids:
        return []
    sem = asyncio.Semaphore(concurrency)

    async def bounded(tid: int):
        async with sem:
            return await fetch_one(tid)

    try:
        results = await asyncio.wait_for(
            asyncio.gather(*[bounded(tid) for tid in missing_ids], return_exceptions=True),
            timeout=timeout,
        )
    except asyncio.TimeoutError:
        _core.logger.warning(f"{label} timed out for {len(missing_ids)} ID(s); returning partial results")
        return []

    completed = []
    for item in results:
        if isinstance(item, BaseException):
            _core.logger.warning(f"{label} item failed: {item}")
            continue
        completed.append(item)
    return completed


async def _get_cast_and_trailer(client: _core.TMDbClient, tmdb_ids: List[int], db: AsyncSession, media_type: str = "movie", include_bios: bool = True) -> Dict[int, Dict[str, Any]]:
    """
    Returns {tmdb_id: {"cast": [{name, character, photo_url}, ...], "trailer_url": str|None}}
    (top 5 billed cast + best YouTube trailer link) for the given IDs. Checked in-memory
    first, then the persistent MovieCastCache table, and only hits TMDb (concurrently, for
    whatever's still missing) as a last resort — this data rarely changes once set, so
    it's cached indefinitely like the existing artwork/metadata caches.
    """
    result: Dict[int, Dict[str, Any]] = {}
    missing_ids = [tid for tid in tmdb_ids if tid not in _core.IN_MEMORY_CAST_CACHE]
    for tid in tmdb_ids:
        if tid in _core.IN_MEMORY_CAST_CACHE:
            result[tid] = _core.IN_MEMORY_CAST_CACHE[tid]

    if not missing_ids:
        return result

    db_res = await db.execute(select(MovieCastCache).where(MovieCastCache.tmdb_id.in_(missing_ids)))
    cached_rows = {row.tmdb_id: row for row in db_res.scalars().all()}
    still_missing = []
    for tid in missing_ids:
        row = cached_rows.get(tid)
        if row and row.cast_json is not None:
            entry = {"cast": json.loads(row.cast_json), "trailer_url": row.trailer_url}
            _core.IN_MEMORY_CAST_CACHE[tid] = entry
            result[tid] = entry
        else:
            still_missing.append(tid)

    if still_missing:
        try:
            if media_type == "movie":
                details_list = await asyncio.wait_for(
                    asyncio.gather(*[client.get_movie_details(tid) for tid in still_missing]), timeout=15.0
                )
            else:
                details_list = await asyncio.wait_for(
                    asyncio.gather(*[client.get_tv_details(tid) for tid in still_missing]), timeout=15.0
                )
        except asyncio.TimeoutError:
            # ponytail: each TMDb call declares its own 10s httpx timeout, but that
            # doesn't reliably fire if the stall is in DNS resolution rather than the
            # request itself - async cancellation can't kill a blocked resolver
            # thread, only stop waiting on it (observed live: concurrent /person/{id}
            # calls completing exactly ~30s apart under load instead of together).
            # Skip caching so this batch retries in full next request instead of
            # baking in a permanent "no cast/trailer" result. Real fix: a shared,
            # connection-pooled TMDbClient instead of a fresh httpx.AsyncClient per
            # call, or addressing the cluster DNS flakiness directly.
            _core.logger.warning(f"TMDb detail fetch timed out for {len(still_missing)} {media_type} ID(s); skipping cast/trailer for this batch")
            return result

        per_tid_cast: Dict[int, List[Dict[str, Any]]] = {}
        per_tid_trailer: Dict[int, Optional[str]] = {}
        bio_targets = []  # (cast_entry, person_id) pairs, fetched concurrently below
        for tid, details in zip(still_missing, details_list):
            cast = []
            if details:
                raw_cast = [c for c in details.get("credits", {}).get("cast", [])[:5] if c.get("name")]
                for c in raw_cast:
                    entry = {
                        "name": c.get("name"),
                        "character": c.get("character"),
                        "photo_url": f"https://image.tmdb.org/t/p/w185{c['profile_path']}" if c.get("profile_path") else None,
                        "bio": ""
                    }
                    cast.append(entry)
                    if include_bios and c.get("id"):
                        bio_targets.append((entry, c["id"]))
            per_tid_cast[tid] = cast
            per_tid_trailer[tid] = client.extract_trailer_url(details)

        if bio_targets:
            # This fan-out is up to 5x still_missing (5 cast members per title) -
            # the biggest batch in this function, and the one actually observed
            # stalling live. Bios are cosmetic tooltip text, so a timeout here just
            # leaves them blank rather than discarding the cast/trailer data above.
            try:
                person_details_list = await asyncio.wait_for(
                    asyncio.gather(*[client.get_person_details(person_id) for _, person_id in bio_targets]),
                    timeout=15.0
                )
                for (cast_entry, _), person_details in zip(bio_targets, person_details_list):
                    if person_details:
                        cast_entry["bio"] = person_details.get("biography") or ""
            except asyncio.TimeoutError:
                _core.logger.warning(f"TMDb person-bio fetch timed out for {len(bio_targets)} cast member(s); leaving bios blank")

        pending_rows: List[Dict[str, Any]] = []
        for tid in still_missing:
            cast = per_tid_cast[tid]
            trailer_url = per_tid_trailer[tid]
            entry = {"cast": cast, "trailer_url": trailer_url}
            _core.IN_MEMORY_CAST_CACHE[tid] = entry
            result[tid] = entry
            pending_rows.append({"tmdb_id": tid, "cast_json": json.dumps(cast), "trailer_url": trailer_url})
        if pending_rows:
            try:
                await insert_missing(db, MovieCastCache, "tmdb_id", pending_rows)
                await db.commit()
            except Exception as e:
                _core.logger.warning(f"Failed to persist cast/trailer cache batch: {e}")
                await db.rollback()

    return result

async def _cached_id_batch(cache, tmdb_ids, fetch, label):
    results = {tid: cache[tid] for tid in tmdb_ids if tid in cache}
    missing_ids = [tid for tid in tmdb_ids if tid not in cache]
    if missing_ids:
        for tid, value in await _core._bounded_id_fetches(missing_ids, fetch, label=label):
            cache[tid] = value
            results[tid] = value
    return results

async def _get_release_info_batch(client: _core.TMDbClient, tmdb_ids: List[int]) -> Dict[int, List[Dict[str, Any]]]:
    """
    Fetches release dates for a batch of TMDb IDs and returns a dictionary
    mapping tmdb_id to a list of release date entries (containing type, date, note).
    """
    async def fetch_releases(tid):
        try:
            async with client._client(timeout=8.0) as http_client:
                res = await http_client.get(
                    f"{client.api_url}/movie/{tid}/release_dates",
                    headers=client.headers,
                    params=client.params
                )
                if res.status_code == 200:
                    data = res.json()
                    for r in data.get("results", []):
                        if r.get("iso_3166_1") == "US":
                            return tid, r.get("release_dates", [])
        except Exception as e:
            _core.logger.warning(f"Error fetching release dates for movie {tid}: {e}")
        return tid, []

    return await _cached_id_batch(_core.IN_MEMORY_RELEASE_INFO_CACHE, tmdb_ids, fetch_releases, "TMDb release dates")

async def _get_tv_external_ids_batch(client: _core.TMDbClient, tmdb_ids: List[int]) -> Dict[int, Optional[int]]:
    """
    Fetches (and caches indefinitely, like release info) {tmdb_id: tvdb_id} for a
    batch of TV shows - needed to hand a TMDb-discovered show off to Sonarr, which
    is keyed by TVDB ID rather than TMDb ID.
    """
    async def fetch_one(tid):
        ext = await client.get_tv_external_ids(tid)
        return tid, (ext.get("tvdb_id") if ext else None)

    return await _cached_id_batch(_core.IN_MEMORY_TV_EXTERNAL_IDS_CACHE, tmdb_ids, fetch_one, "TMDb TV external IDs")

async def _get_tv_watch_providers_batch(client: _core.TMDbClient, tmdb_ids: List[int]) -> Dict[int, List[str]]:
    """
    Fetches (and caches indefinitely, like release info) current US streaming
    provider names for a batch of TV shows.
    """
    async def fetch_one(tid):
        return tid, await client.get_tv_watch_providers(tid)

    return await _cached_id_batch(_core.IN_MEMORY_TV_WATCH_PROVIDERS_CACHE, tmdb_ids, fetch_one, "TMDb TV watch providers")

async def _get_movie_watch_providers_batch(client: _core.TMDbClient, tmdb_ids: List[int]) -> Dict[int, List[str]]:
    """
    Fetches (and caches indefinitely, like _get_tv_watch_providers_batch) current US
    streaming provider names for a batch of movies.
    """
    async def fetch_one(tid):
        return tid, await client.get_movie_watch_providers(tid)

    return await _cached_id_batch(_core.IN_MEMORY_MOVIE_WATCH_PROVIDERS_CACHE, tmdb_ids, fetch_one, "TMDb movie watch providers")

async def _get_tv_networks_batch(client: _core.TMDbClient, tmdb_ids: List[int]) -> Dict[int, List[str]]:
    """
    Fetches (and caches indefinitely) each TV show's original broadcast/streaming
    network (e.g. "Apple TV+", "Netflix", "AMC") from TMDb's full details endpoint.
    Distinct from _get_tv_watch_providers_batch: that reflects *current* streaming
    subscription availability, which is correctly empty for a not-yet-aired show -
    this reflects the announced network, the useful "where's this airing" signal
    for not-yet-released titles (Coming Soon, upcoming Trending).
    """
    async def fetch_one(tid):
        details = await client.get_tv_details(tid)
        networks = [n.get("name") for n in (details or {}).get("networks", []) if n.get("name")]
        return tid, networks

    return await _cached_id_batch(_core.IN_MEMORY_TV_NETWORKS_CACHE, tmdb_ids, fetch_one, "TMDb TV networks")

def _safe_json_loads(raw: Any, default: Any = None) -> Any:
    """Parse a cache JSON text column; never raise on corrupt or already-decoded values."""
    if default is None:
        default = []
    if raw is None or raw == "":
        return default
    if isinstance(raw, (list, dict)):
        return raw
    if not isinstance(raw, str):
        return default
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError, ValueError):
        return default


async def _populate_media_details(items: List[Dict[str, Any]], db: AsyncSession):
    """
    Populates list of media dictionaries with their cached/TMDb metadata:
    genres, rating, poster/backdrop URLs, top-5 cast (with biography), and trailers.
    """
    tmdb_res = await db.execute(select(IntegrationConfig).where(IntegrationConfig.service_name == "tmdb"))
    tmdb_cfg = tmdb_res.scalar_one_or_none()
    tmdb_client = None
    if tmdb_cfg and tmdb_cfg.enabled and tmdb_cfg.api_key_encrypted:
        tmdb_client = _core.TMDbClient(tmdb_cfg.api_url, tmdb_cfg.api_key_encrypted, http_client=_core.SHARED_HTTP_CLIENT)

    if not items:
        return

    tmdb_req_map, tvdb_req_map, title_req_map = await _core._get_request_user_mappings(db)

    def get_type_and_title(it):
        mtype = it.get("media_type") or it.get("type") or "movie"
        mtype = mtype.lower()
        if mtype not in ["movie", "tv"]:
            mtype = "movie"
        title = it.get("title")
        if mtype == "tv" and it.get("path"):
            from media_manager.web.api.inventory import get_tv_show_name
            series_title = get_tv_show_name(it["path"])
            if series_title:
                title = series_title
        return mtype, title

    keys = []
    for it in items:
        mtype, mtitle = get_type_and_title(it)
        if mtitle:
            keys.append(f"{mtype}:{mtitle.lower().strip()}")

    cache_map = {}
    if keys:
        db_res = await db.execute(select(MetadataCache).where(MetadataCache.cache_key.in_(keys)))
        cache_map = {row.cache_key: row for row in db_res.scalars().all()}

    tmdb_ids_to_query = []
    for it in items:
        mtype, mtitle = get_type_and_title(it)
        if mtitle:
            ckey = f"{mtype}:{mtitle.lower().strip()}"
            if ckey in cache_map:
                tid = cache_map[ckey].tmdb_id
                if tid:
                    tmdb_ids_to_query.append(tid)

    cast_map = {}
    if tmdb_ids_to_query:
        cast_res = await db.execute(select(MovieCastCache).where(MovieCastCache.tmdb_id.in_(tmdb_ids_to_query)))
        cast_map = {row.tmdb_id: row for row in cast_res.scalars().all()}

    # Bounds the whole enrichment pass below, not each item's own httpx timeout: those
    # don't reliably fire if the stall is in DNS resolution rather than the request
    # itself (see _get_cast_and_trailer), so N cache-miss items in a row could
    # otherwise stack up well past any reasonable response time. Items reached after
    # the deadline just render without cast/metadata for this request.
    enrich_deadline = time.time() + 20.0

    for it in items:
        try:
            if time.time() > enrich_deadline:
                _core.logger.warning("_populate_media_details enrichment deadline hit with items still unenriched; returning partial results")
                break

            mtype, mtitle = get_type_and_title(it)
            if not mtitle:
                continue
            ckey = f"{mtype}:{mtitle.lower().strip()}"

            meta = None
            if ckey in _core.IN_MEMORY_METADATA_CACHE:
                meta = _core.IN_MEMORY_METADATA_CACHE[ckey]
            elif ckey in cache_map:
                row = cache_map[ckey]
                meta = {
                    "tmdb_id": row.tmdb_id,
                    "overview": row.overview,
                    "rating": row.rating,
                    "genres": _safe_json_loads(row.genres_json, []),
                    "poster_path": row.poster_path,
                    "backdrop_path": row.backdrop_path,
                }
                _core.IN_MEMORY_METADATA_CACHE[ckey] = meta
            elif tmdb_client:
                try:
                    meta_res = await asyncio.wait_for(
                        _core._get_media_metadata_impl(mtitle, mtype, None, None, None, db), timeout=15.0
                    )
                    meta = meta_res.get("metadata")
                except asyncio.TimeoutError:
                    _core.logger.warning(f"TMDb metadata fetch timed out for '{mtitle}'; skipping for this item")
                except Exception as e:
                    _core.logger.error(f"Error fetching metadata for {mtitle}: {e}")

            if meta:
                it["overview"] = meta.get("overview") or it.get("overview", "")
                it["poster_url"] = meta.get("poster_path")
                it["backdrop_url"] = meta.get("backdrop_path")
                it["rating"] = meta.get("rating")
                it["genres"] = meta.get("genres") or []
                it["tmdb_id"] = meta.get("tmdb_id")

            tid = it.get("tmdb_id")
            if tid:
                cast_trail = None
                if tid in _core.IN_MEMORY_CAST_CACHE:
                    cast_trail = _core.IN_MEMORY_CAST_CACHE[tid]
                elif tid in cast_map:
                    row = cast_map[tid]
                    cast_trail = {
                        "cast": _safe_json_loads(row.cast_json, []),
                        "trailer_url": row.trailer_url
                    }
                    _core.IN_MEMORY_CAST_CACHE[tid] = cast_trail
                elif tmdb_client:
                    try:
                        res = await _core._get_cast_and_trailer(tmdb_client, [tid], db, media_type=mtype)
                        cast_trail = res.get(tid)
                    except Exception as e:
                        _core.logger.error(f"Error fetching cast/trailer for tmdb_id {tid}: {e}")

                if cast_trail:
                    it["cast"] = cast_trail.get("cast") or []
                    it["trailer_url"] = cast_trail.get("trailer_url")
                    if meta:
                        meta["cast"] = cast_trail.get("cast") or []
                        meta["trailer_url"] = cast_trail.get("trailer_url")

                providers_cache = _core.IN_MEMORY_TV_WATCH_PROVIDERS_CACHE if mtype == "tv" else _core.IN_MEMORY_MOVIE_WATCH_PROVIDERS_CACHE
                if tid in providers_cache:
                    it["streaming_providers"] = providers_cache[tid]
                elif tmdb_client:
                    try:
                        providers = await (
                            tmdb_client.get_tv_watch_providers(tid) if mtype == "tv"
                            else tmdb_client.get_movie_watch_providers(tid)
                        )
                        providers_cache[tid] = providers
                        it["streaming_providers"] = providers
                    except Exception as e:
                        _core.logger.error(f"Error fetching watch providers for tmdb_id {tid}: {e}")

                if mtype == "tv":
                    if tid in _core.IN_MEMORY_TV_NETWORKS_CACHE:
                        it["networks"] = _core.IN_MEMORY_TV_NETWORKS_CACHE[tid]
                    elif tmdb_client:
                        try:
                            networks_map = await _get_tv_networks_batch(tmdb_client, [tid])
                            it["networks"] = networks_map.get(tid, [])
                        except Exception as e:
                            _core.logger.error(f"Error fetching networks for tmdb_id {tid}: {e}")

            # Resolve requested_by user mapping
            req_by = None
            tid = it.get("tmdb_id")
            if tid and tid in tmdb_req_map:
                req_by = tmdb_req_map[tid]
            elif mtitle:
                req_by = title_req_map.get(mtitle.lower().strip())
            it["requested_by"] = req_by
        except Exception as e:
            _core.logger.error(f"Error enriching inventory item {it.get('title')}: {e}")

def _match_streaming_service(note_lower: str) -> List[str]:
    """Best-effort mapping of a TMDb release note to a known streaming service name."""
    if "netflix" in note_lower:
        return ["Netflix"]
    if "apple tv" in note_lower or "apple+" in note_lower:
        return ["Apple TV+"]
    if "disney" in note_lower:
        return ["Disney+"]
    if "hulu" in note_lower:
        return ["Hulu"]
    if "paramount" in note_lower:
        return ["Paramount+"]
    if "hbo max" in note_lower or "max" == note_lower:
        return ["Max"]
    if "amazon" in note_lower or "prime video" in note_lower:
        return ["Amazon Prime Video"]
    if "peacock" in note_lower:
        return ["Peacock"]
    return []
