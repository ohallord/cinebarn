"""Upcoming movies / TV discovery endpoints (split from integrations.py)."""
import re
import json
import time
import asyncio
from datetime import datetime, timedelta
from typing import Optional, Dict, Any, Tuple
from fastapi import Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from media_manager.database import get_async_db, insert_missing
from media_manager.web.api.auth import get_current_active_user
from media_manager.models import User, IntegrationConfig, MediaItem, MetadataCache

import logging
from media_manager.web.api import integrations as _core

logger = logging.getLogger("media_manager.web.api.integrations")

router = _core.router

# Minimum TMDb popularity score for an upcoming release to be surfaced. Without this,
# theatrical discovery is dominated by obscure one-screen/festival titles (dozens per
# window with near-zero popularity) that bury the handful of releases people actually
# want to track. Chosen empirically: it comfortably keeps wide/notable releases while
# dropping the long tail of unpopular ones.
UPCOMING_MOVIES_MIN_POPULARITY = 5.0

def _parse_explicit_date_range(start_date: Optional[str], end_date: Optional[str]) -> Optional[Tuple[str, str]]:
    """
    Validates an explicit start_date/end_date pair (YYYY-MM-DD, start <= end) used by
    the Calendar view's month navigation, which needs an arbitrary month rather than a
    fixed lookahead-from-today window. Returns None if either is missing/invalid, so
    the caller can fall back to its own default window.
    """
    if isinstance(start_date, str) and isinstance(end_date, str) and start_date and end_date:
        try:
            parsed_start = datetime.strptime(start_date, "%Y-%m-%d").date()
            parsed_end = datetime.strptime(end_date, "%Y-%m-%d").date()
            if parsed_start <= parsed_end:
                return parsed_start.strftime("%Y-%m-%d"), parsed_end.strftime("%Y-%m-%d")
        except ValueError:
            pass
    return None

def _resolve_upcoming_date_range(days: int, start_date: Optional[str], end_date: Optional[str]) -> Tuple[str, str]:
    """
    Resolves the (start_date, end_date) window for the upcoming-movies/upcoming-tv
    endpoints: an explicit start_date/end_date pair takes precedence over `days` when
    valid, otherwise falls back to the usual "today + days" window.
    """
    explicit = _parse_explicit_date_range(start_date, end_date)
    if explicit:
        return explicit

    if days not in (30, 60, 90, 120):
        days = 30
    today = datetime.utcnow().date()
    return today.strftime("%Y-%m-%d"), (today + timedelta(days=days)).strftime("%Y-%m-%d")

async def _cached_discover(cache, start_date: str, end_date: str, load) -> Dict[str, Any]:
    """TTL cache of a discover call plus its genre map, keyed by the date window."""
    cache_key = (start_date, end_date)
    cached = cache.get(cache_key)
    now = time.time()
    if cached and (now - cached["fetched_at"]) < _core.UPCOMING_DISCOVER_CACHE_TTL_SECONDS:
        return cached
    raw_results, genre_map = await load()
    entry = {
        "fetched_at": now,
        "start_date": start_date,
        "end_date": end_date,
        "raw_results": raw_results,
        "genre_map": genre_map,
    }
    cache[cache_key] = entry
    return entry

async def _get_cached_discover_results(client: _core.TMDbClient, start_date: str, end_date: str) -> Dict[str, Any]:
    """
    Caches TMDb's discover/genre results per (start_date, end_date) window for
    UPCOMING_DISCOVER_CACHE_TTL_SECONDS so flipping between day-range tabs, revisiting
    a month in the Calendar view, or repeat page loads doesn't re-hit TMDb every time.
    """
    async def load():
        return await client.discover_upcoming_movies(start_date, end_date), await client.get_movie_genres()
    return await _cached_discover(_core.IN_MEMORY_UPCOMING_DISCOVER_CACHE, start_date, end_date, load)

async def _get_cached_discover_tv_results(client: _core.TMDbClient, start_date: str, end_date: str) -> Dict[str, Any]:
    """Same caching shape as _get_cached_discover_results, for TV series premieres."""
    async def load():
        return await client.discover_upcoming_tv(start_date, end_date), await client.get_tv_genres()
    return await _cached_discover(_core.IN_MEMORY_UPCOMING_TV_DISCOVER_CACHE, start_date, end_date, load)

@router.get("/upcoming-movies")
async def get_upcoming_movies(
    days: int = Query(30, description="Lookahead window: 30, 60, 90, or 120 days"),
    start_date: Optional[str] = Query(None, description="YYYY-MM-DD - overrides `days` with an explicit range (used by the Calendar view's month navigation)"),
    end_date: Optional[str] = Query(None, description="YYYY-MM-DD - paired with start_date"),
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(get_current_active_user)
):
    """
    Lists movies with a confirmed US release date (via TMDb's discover/movie and
    release_dates endpoints) in the next 30/60/90/120 days, prioritizing theatrical
    releases over streaming/digital ones, with top-5 cast headshots and a status
    flag against the local library and Radarr. Excludes movies whose only release
    in this window is a streaming/digital one if they already had a US theatrical
    release before the window started (e.g. a movie that opened in theaters months
    ago and is now just landing on a streaming service) - only that title's first
    US release is ever "coming soon". An explicit start_date/end_date pair (instead
    of days) lets the Calendar view request an arbitrary month directly rather than
    always being anchored to a "today + N days" lookahead window.
    """
    if days not in (30, 60, 90, 120):
        days = 30
    req_start_date, req_end_date = _resolve_upcoming_date_range(days, start_date, end_date)

    tmdb_res = await db.execute(select(IntegrationConfig).where(IntegrationConfig.service_name == "tmdb"))
    tmdb_cfg = tmdb_res.scalar_one_or_none()
    if not tmdb_cfg or not tmdb_cfg.enabled or not tmdb_cfg.api_key_encrypted:
        raise HTTPException(status_code=400, detail="TMDb is not configured. Add a TMDb API key in Admin settings first.")

    client = _core.TMDbClient(tmdb_cfg.api_url, tmdb_cfg.api_key_encrypted, http_client=_core.SHARED_HTTP_CLIENT)

    discover_cache = await _get_cached_discover_results(client, req_start_date, req_end_date)
    raw_results = discover_cache["raw_results"]
    genre_map = discover_cache["genre_map"]
    start_date = discover_cache["start_date"]
    end_date = discover_cache["end_date"]

    local_result = await db.execute(select(MediaItem.title).where(MediaItem.media_type == "movie"))
    local_titles = {t.lower().strip() for (t,) in local_result.all()}

    radarr_tmdb_ids = await _core._get_radarr_tmdb_ids(db)
    tmdb_req_map, tvdb_req_map, title_req_map = await _core._get_request_user_mappings(db)

    seen_ids = set()
    filtered = []
    for m in raw_results:
        tmdb_id = m.get("id")
        if not tmdb_id or tmdb_id in seen_ids:
            continue

        title = m.get("title")
        release_date = m.get("release_date")
        overview = m.get("overview")
        poster_path = m.get("poster_path")

        # Only surface entries with a confirmed release date, real metadata to show,
        # and enough popularity to not be buried under obscure one-screen releases.
        if not title or not release_date or not overview or not poster_path:
            continue
        if m.get("popularity", 0) < UPCOMING_MOVIES_MIN_POPULARITY:
            continue

        seen_ids.add(tmdb_id)
        filtered.append(m)

    filtered = _core._limit_discover_results(filtered)
    filtered_ids = [m["id"] for m in filtered]
    # _get_release_info_batch doesn't touch the shared AsyncSession, so it's safe to
    # run concurrently with _get_cast_and_trailer (only one of the two uses `db`).
    cast_trailer_map, release_info_map = await asyncio.gather(
        _core._get_cast_and_trailer(client, filtered_ids, db, include_bios=False),
        _core._get_release_info_batch(client, filtered_ids)
    )

    # Cache metadata in DB & memory
    upcoming_keys = [f"movie:{m['title'].lower().strip()}" for m in filtered if m.get("title")]
    existing_meta = {}
    if upcoming_keys:
        existing_meta_res = await db.execute(select(MetadataCache).where(MetadataCache.cache_key.in_(upcoming_keys)))
        existing_meta = {row.cache_key: row for row in existing_meta_res.scalars().all()}

    new_rows = []
    for m in filtered:
        tmdb_id = m["id"]
        title = m.get("title")
        title_clean = title.lower().strip()
        cache_key = f"movie:{title_clean}"
        cast_trailer = cast_trailer_map.get(tmdb_id, _core._EMPTY_CAST_TRAILER)
        cast_names = [c["name"] for c in cast_trailer.get("cast", [])]
        genres = [genre_map[gid] for gid in m.get("genre_ids", []) if gid in genre_map]
        poster_url = f"https://image.tmdb.org/t/p/w500{m.get('poster_path')}" if m.get('poster_path') else None
        backdrop_url = f"https://image.tmdb.org/t/p/original{m.get('backdrop_path')}" if m.get('backdrop_path') else None
        rating = round(m.get("vote_average", 0.0), 1) if m.get("vote_average") else None

        meta_dict = {
            "tmdb_id": tmdb_id,
            "title": title,
            "overview": m.get("overview"),
            "release_date": m.get("release_date"),
            "rating": rating,
            "vote_count": m.get("vote_count"),
            "genres": genres,
            "cast": cast_names,
            "runtime": None,
            "poster_path": poster_url,
            "backdrop_path": backdrop_url,
            "status": None,
            "source": "tmdb"
        }
        _core.IN_MEMORY_METADATA_CACHE[cache_key] = meta_dict

        if cache_key not in existing_meta:
            new_rows.append({
                "cache_key": cache_key,
                "title": title,
                "media_type": "movie",
                "tmdb_id": tmdb_id,
                "overview": m.get("overview"),
                "release_date": m.get("release_date"),
                "rating": rating,
                "vote_count": m.get("vote_count"),
                "genres_json": json.dumps(genres),
                "cast_json": json.dumps(cast_names),
                "runtime_minutes": None,
                "poster_path": poster_url,
                "backdrop_path": backdrop_url,
                "status": None,
                "source": "tmdb"
            })

    if new_rows:
        try:
            await insert_missing(db, MetadataCache, "cache_key", new_rows)
            await db.commit()
        except Exception as e:
            _core.logger.warning(f"Failed to save metadata cache for upcoming movies: {e}")
            await db.rollback()

    movies = []
    for m in filtered:
        tmdb_id = m["id"]
        title = m.get("title")
        title_clean = title.lower().strip()
        # Exact match only: substring containment (used by /search's local-title check)
        # produces massive false positives here against short local titles like "Up" or
        # "Ma" matching almost any longer upcoming title, which would wrongly hide
        # unowned movies behind an "Already In Library" badge.
        in_local_library = title_clean in local_titles
        in_radarr = tmdb_id in radarr_tmdb_ids

        if in_local_library:
            status = "in_library"
        elif in_radarr:
            status = "in_radarr"
        else:
            status = "not_added"

        cast_trailer = cast_trailer_map.get(tmdb_id, _core._EMPTY_CAST_TRAILER)

        # Determine watch providers / streaming services from TMDb release dates info
        releases = release_info_map.get(tmdb_id, [])
        
        # Determine the US release date of interest (prefer theatrical, and must be in/near the lookahead window)
        us_releases_in_window = []
        for r in releases:
            rtype = r.get("type")
            rdate_raw = r.get("release_date")
            if rtype in (2, 3, 4, 6) and rdate_raw:
                rdate = rdate_raw.split("T")[0]
                if start_date <= rdate <= end_date:
                    us_releases_in_window.append(r)
        
        selected_release = None
        if us_releases_in_window:
            # Sort: theatrical (2, 3) first, then by date
            us_releases_in_window.sort(key=lambda r: (0 if r.get("type") in (2, 3) else 1, r.get("release_date")))
            selected_release = us_releases_in_window[0]
        else:
            # Fallback 1: Earliest US release that is >= start_date
            future_releases = [
                r for r in releases 
                if r.get("type") in (2, 3, 4, 6) and r.get("release_date") and r.get("release_date").split("T")[0] >= start_date
            ]
            if future_releases:
                future_releases.sort(key=lambda r: (0 if r.get("type") in (2, 3) else 1, r.get("release_date")))
                selected_release = future_releases[0]
            else:
                # Fallback 2: Earliest US release overall
                all_us = [r for r in releases if r.get("type") in (2, 3, 4, 6) and r.get("release_date")]
                if all_us:
                    all_us.sort(key=lambda r: (0 if r.get("type") in (2, 3) else 1, r.get("release_date")))
                    selected_release = all_us[0]

        us_release_date = selected_release["release_date"].split("T")[0] if selected_release else None
        target_date_str = us_release_date or m.get("release_date")

        # Skip movies whose only reason for appearing in this window is a
        # digital/streaming (type 4/6) release when they already had a US
        # theatrical (type 2/3) release before this window started - that's a
        # movie moving to streaming after already opening in theaters (e.g. a
        # theatrical release from months ago now landing on Netflix), not a
        # new "coming soon" event. Applies unconditionally, including movies
        # already in the local library or Radarr - Coming Soon is for
        # discovering new releases, not a status tracker for existing adds.
        had_prior_theatrical_release = any(
            r.get("type") in (2, 3) and r.get("release_date") and r.get("release_date").split("T")[0] < start_date
            for r in releases
        )
        if had_prior_theatrical_release and selected_release and selected_release.get("type") in (4, 6):
            continue

        # Find if there is a digital or TV release in the US
        streaming_services = []
        is_streaming = False
        
        # 1. First scan for any release matching target date that is type 4 (Digital) or 6 (TV)
        for rel in releases:
            rdate_raw = rel.get("release_date")
            if not rdate_raw:
                continue
            rdate = rdate_raw.split("T")[0]
            rtype = rel.get("type")
            note = rel.get("note") or ""
            note_lower = note.lower()
            
            # If the release date matches or is very close, check its type
            if rdate == target_date_str:
                if rtype in (4, 6):
                    is_streaming = True
                    matched = _core._match_streaming_service(note_lower)

                    if matched:
                        streaming_services.extend(matched)
                    elif note:
                        # If there is a note, use it as a custom streaming location
                        streaming_services.append(note.strip())

        # 2. Fallback: if we didn't find a direct date match, but the movie has ANY type 4/6 release 
        # that has a known streaming service in its note, we can use it.
        if not is_streaming and not streaming_services:
            for rel in releases:
                rtype = rel.get("type")
                note = rel.get("note") or ""
                note_lower = note.lower()
                if rtype in (4, 6):
                    matched = _core._match_streaming_service(note_lower)

                    if matched:
                        streaming_services.extend(matched)
                        is_streaming = True
                        break

        # Remove duplicates
        streaming_services = list(dict.fromkeys(streaming_services))

        if is_streaming or streaming_services:
            release_medium = "Streaming"
            service_label = ", ".join(streaming_services) if streaming_services else "Digital Release"
            release_location = f"Streaming ({service_label})"
        else:
            release_medium = "Theater"
            release_location = "Theaters"

        movies.append({
            "tmdb_id": tmdb_id,
            "title": title,
            "release_date": target_date_str,
            "overview": m.get("overview"),
            "poster_url": f"https://image.tmdb.org/t/p/w500{m.get('poster_path')}",
            "backdrop_url": f"https://image.tmdb.org/t/p/original{m.get('backdrop_path')}" if m.get("backdrop_path") else None,
            "rating": round(m.get("vote_average", 0.0), 1) if m.get("vote_average") else None,
            "genres": [genre_map[gid] for gid in m.get("genre_ids", []) if gid in genre_map],
            "cast": cast_trailer["cast"],
            "trailer_url": cast_trailer["trailer_url"],
            "status": status,
            "requested_by": tmdb_req_map.get(tmdb_id) or title_req_map.get(title_clean),
            "release_medium": release_medium,
            "release_location": release_location
        })

    movies.sort(key=lambda x: (x["release_date"] or ""))
    await _core.redact_requesters(db, user, movies)

    return {
        "days": days,
        "start_date": start_date,
        "end_date": end_date,
        "count": len(movies),
        "movies": movies
    }

@router.get("/upcoming-tv")
async def get_upcoming_tv(
    days: int = Query(30, description="Lookahead window: 30, 60, 90, or 120 days"),
    start_date: Optional[str] = Query(None, description="YYYY-MM-DD - overrides `days` with an explicit range (used by the Calendar view's month navigation)"),
    end_date: Optional[str] = Query(None, description="YYYY-MM-DD - paired with start_date"),
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(get_current_active_user)
):
    """
    Lists TV series with a first US air date (via TMDb's discover/tv endpoint) in
    the next 30/60/90/120 days - new series premieres you don't already have in
    Sonarr or your local library. This is a different, complementary view from
    Calendar, which shows episode-level air dates for shows you already track in
    Sonarr. TV has no theatrical-release concept, so unlike /upcoming-movies there's
    no theater/streaming distinction or prior-release exclusion logic here - current
    streaming providers are shown informationally via TMDb's watch/providers data.
    An explicit start_date/end_date pair (instead of days) lets the Calendar view
    request an arbitrary month directly rather than always being anchored to a
    "today + N days" lookahead window.
    """
    if days not in (30, 60, 90, 120):
        days = 30
    req_start_date, req_end_date = _resolve_upcoming_date_range(days, start_date, end_date)

    tmdb_res = await db.execute(select(IntegrationConfig).where(IntegrationConfig.service_name == "tmdb"))
    tmdb_cfg = tmdb_res.scalar_one_or_none()
    if not tmdb_cfg or not tmdb_cfg.enabled or not tmdb_cfg.api_key_encrypted:
        raise HTTPException(status_code=400, detail="TMDb is not configured. Add a TMDb API key in Admin settings first.")

    client = _core.TMDbClient(tmdb_cfg.api_url, tmdb_cfg.api_key_encrypted, http_client=_core.SHARED_HTTP_CLIENT)

    discover_cache = await _get_cached_discover_tv_results(client, req_start_date, req_end_date)
    raw_results = discover_cache["raw_results"]
    genre_map = discover_cache["genre_map"]
    start_date = discover_cache["start_date"]
    end_date = discover_cache["end_date"]

    local_result = await db.execute(select(MediaItem.title).where(MediaItem.media_type == "tv"))
    local_titles = {t.lower().strip() for (t,) in local_result.all()}

    sonarr_tvdb_ids = await _core._get_sonarr_tvdb_ids(db)
    tmdb_req_map, tvdb_req_map, title_req_map = await _core._get_request_user_mappings(db)

    seen_ids = set()
    filtered = []
    for m in raw_results:
        tmdb_id = m.get("id")
        if not tmdb_id or tmdb_id in seen_ids:
            continue

        title = m.get("name")
        first_air_date = m.get("first_air_date")
        overview = m.get("overview")
        poster_path = m.get("poster_path")

        # Only surface entries with a confirmed air date, real metadata to show,
        # and enough popularity to not be buried under obscure/local-only titles.
        if not title or not first_air_date or not overview or not poster_path:
            continue
        if m.get("popularity", 0) < UPCOMING_MOVIES_MIN_POPULARITY:
            continue

        seen_ids.add(tmdb_id)
        filtered.append(m)

    filtered = _core._limit_discover_results(filtered)
    filtered_ids = [m["id"] for m in filtered]
    cast_trailer_map, external_ids_map, providers_map, networks_map = await asyncio.gather(
        _core._get_cast_and_trailer(client, filtered_ids, db, media_type="tv", include_bios=False),
        _core._get_tv_external_ids_batch(client, filtered_ids),
        _core._get_tv_watch_providers_batch(client, filtered_ids),
        _core._get_tv_networks_batch(client, filtered_ids),
    )

    # Cache metadata in DB & memory, same shape as movies (media_type="tv")
    upcoming_keys = [f"tv:{m['name'].lower().strip()}" for m in filtered if m.get("name")]
    existing_meta = {}
    if upcoming_keys:
        existing_meta_res = await db.execute(select(MetadataCache).where(MetadataCache.cache_key.in_(upcoming_keys)))
        existing_meta = {row.cache_key: row for row in existing_meta_res.scalars().all()}

    new_rows = []
    for m in filtered:
        tmdb_id = m["id"]
        title = m.get("name")
        title_clean = title.lower().strip()
        cache_key = f"tv:{title_clean}"
        cast_trailer = cast_trailer_map.get(tmdb_id, _core._EMPTY_CAST_TRAILER)
        cast_names = [c["name"] for c in cast_trailer.get("cast", [])]
        genres = [genre_map[gid] for gid in m.get("genre_ids", []) if gid in genre_map]
        poster_url = f"https://image.tmdb.org/t/p/w500{m.get('poster_path')}" if m.get('poster_path') else None
        backdrop_url = f"https://image.tmdb.org/t/p/original{m.get('backdrop_path')}" if m.get('backdrop_path') else None
        rating = round(m.get("vote_average", 0.0), 1) if m.get("vote_average") else None

        if cache_key not in existing_meta:
            new_rows.append({
                "cache_key": cache_key,
                "title": title,
                "media_type": "tv",
                "tmdb_id": tmdb_id,
                "overview": m.get("overview"),
                "release_date": m.get("first_air_date"),
                "rating": rating,
                "vote_count": m.get("vote_count"),
                "genres_json": json.dumps(genres),
                "cast_json": json.dumps(cast_names),
                "runtime_minutes": None,
                "poster_path": poster_url,
                "backdrop_path": backdrop_url,
                "status": None,
                "source": "tmdb"
            })

    if new_rows:
        try:
            await insert_missing(db, MetadataCache, "cache_key", new_rows)
            await db.commit()
        except Exception as e:
            _core.logger.warning(f"Failed to save metadata cache for upcoming TV: {e}")
            await db.rollback()

    shows = []
    for m in filtered:
        tmdb_id = m["id"]
        title = m.get("name")
        title_clean = title.lower().strip()
        in_local_library = title_clean in local_titles
        tvdb_id = external_ids_map.get(tmdb_id)
        in_sonarr = bool(tvdb_id) and tvdb_id in sonarr_tvdb_ids

        if in_local_library:
            status = "in_library"
        elif in_sonarr:
            status = "in_sonarr"
        else:
            status = "not_added"

        cast_trailer = cast_trailer_map.get(tmdb_id, _core._EMPTY_CAST_TRAILER)
        providers = providers_map.get(tmdb_id, [])
        networks = networks_map.get(tmdb_id, [])
        requested_by = (tvdb_req_map.get(tvdb_id) if tvdb_id else None) or title_req_map.get(title_clean)

        shows.append({
            "tmdb_id": tmdb_id,
            "tvdb_id": tvdb_id,
            "title": title,
            "release_date": m.get("first_air_date"),
            "overview": m.get("overview"),
            "poster_url": f"https://image.tmdb.org/t/p/w500{m.get('poster_path')}",
            "backdrop_url": f"https://image.tmdb.org/t/p/original{m.get('backdrop_path')}" if m.get("backdrop_path") else None,
            "rating": round(m.get("vote_average", 0.0), 1) if m.get("vote_average") else None,
            "genres": [genre_map[gid] for gid in m.get("genre_ids", []) if gid in genre_map],
            "cast": cast_trailer["cast"],
            "trailer_url": cast_trailer["trailer_url"],
            "status": status,
            "requested_by": requested_by,
            "streaming_providers": providers,
            "networks": networks
        })

    shows.sort(key=lambda x: (x["release_date"] or ""))
    await _core.redact_requesters(db, user, shows)

    return {
        "days": days,
        "start_date": start_date,
        "end_date": end_date,
        "count": len(shows),
        "shows": shows
    }
