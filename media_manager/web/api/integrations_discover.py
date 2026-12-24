"""Trending and media-detail endpoints (split from integrations.py)."""
import time
import asyncio
from typing import Optional, List, Dict, Any
from fastapi import Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from media_manager.database import get_async_db
from media_manager.web.api.auth import admin_totp_blocked, get_current_active_user
from media_manager.models import User, IntegrationConfig, MediaItem

import logging
from media_manager.web.api import integrations as _core

logger = logging.getLogger("media_manager.web.api.integrations")

router = _core.router

@router.get("/trending")
async def get_trending_media(
    media_type: str = Query("movie", description="movie or tv"),
    window: str = Query("week", description="day or week"),
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(get_current_active_user)
):
    """
    Lists currently-trending movies or TV shows via TMDb's /trending endpoint -
    popular right now, independent of release date. Distinct from Coming Soon,
    which is scoped to upcoming releases in a lookahead window.
    """
    if media_type not in ("movie", "tv"):
        media_type = "movie"
    if window not in ("day", "week"):
        window = "week"

    tmdb_res = await db.execute(select(IntegrationConfig).where(IntegrationConfig.service_name == "tmdb"))
    tmdb_cfg = tmdb_res.scalar_one_or_none()
    if not tmdb_cfg or not tmdb_cfg.enabled or not tmdb_cfg.api_key_encrypted:
        raise HTTPException(status_code=400, detail="TMDb is not configured. Add a TMDb API key in Admin settings first.")

    client = _core.TMDbClient(tmdb_cfg.api_url, tmdb_cfg.api_key_encrypted, http_client=_core.SHARED_HTTP_CLIENT)

    cache_key = (media_type, window)
    cached = _core.IN_MEMORY_TRENDING_CACHE.get(cache_key)
    now = time.time()
    if cached and (now - cached["fetched_at"]) < _core.TRENDING_CACHE_TTL_SECONDS:
        raw_results = cached["raw_results"]
        genre_map = cached["genre_map"]
    else:
        try:
            raw_results = await asyncio.wait_for(client.get_trending(media_type, window), timeout=15.0)
            genre_map = await asyncio.wait_for(
                client.get_movie_genres() if media_type == "movie" else client.get_tv_genres(),
                timeout=10.0,
            )
            _core.IN_MEMORY_TRENDING_CACHE[cache_key] = {
                "fetched_at": now, "raw_results": raw_results, "genre_map": genre_map
            }
        except asyncio.TimeoutError:
            _core.logger.warning("TMDb trending list/genres timed out")
            raw_results = []
            genre_map = {}

    seen_ids = set()
    filtered = []
    for m in raw_results:
        tmdb_id = m.get("id")
        title = m.get("title") if media_type == "movie" else m.get("name")
        overview = m.get("overview")
        poster_path = m.get("poster_path")
        if not tmdb_id or tmdb_id in seen_ids or not title or not overview or not poster_path:
            continue
        seen_ids.add(tmdb_id)
        filtered.append(m)

    filtered = _core._limit_discover_results(filtered)
    filtered_ids = [m["id"] for m in filtered]
    cast_trailer_map: Dict[int, Dict[str, Any]] = {}
    providers_map: Dict[int, List[str]] = {}
    networks_map: Dict[int, List[str]] = {}
    external_ids_map: Dict[int, Optional[int]] = {}
    try:
        if media_type == "movie":
            cast_trailer_map, providers_map = await asyncio.wait_for(
                asyncio.gather(
                    _core._get_cast_and_trailer(client, filtered_ids, db, media_type=media_type, include_bios=False),
                    _core._get_movie_watch_providers_batch(client, filtered_ids),
                ),
                timeout=_core.TRENDING_ENRICH_TIMEOUT_SECONDS,
            )
        else:
            cast_trailer_map, providers_map, networks_map, external_ids_map = await asyncio.wait_for(
                asyncio.gather(
                    _core._get_cast_and_trailer(client, filtered_ids, db, media_type=media_type, include_bios=False),
                    _core._get_tv_watch_providers_batch(client, filtered_ids),
                    _core._get_tv_networks_batch(client, filtered_ids),
                    _core._get_tv_external_ids_batch(client, filtered_ids),
                ),
                timeout=_core.TRENDING_ENRICH_TIMEOUT_SECONDS,
            )
    except asyncio.TimeoutError:
        _core.logger.warning(
            "Trending enrichment timed out for %s/%s (%s titles); returning titles without extra metadata",
            media_type, window, len(filtered_ids),
        )

    local_result = await db.execute(select(MediaItem.title).where(MediaItem.media_type == media_type))
    local_titles = {t.lower().strip() for (t,) in local_result.all()}

    radarr_tmdb_ids = set()
    sonarr_tvdb_ids = set()
    if media_type == "movie":
        radarr_tmdb_ids = await _core._get_radarr_tmdb_ids(db)
    else:
        sonarr_tvdb_ids = await _core._get_sonarr_tvdb_ids(db)

    tmdb_req_map, tvdb_req_map, title_req_map = await _core._get_request_user_mappings(db)

    items = []
    for m in filtered:
        tmdb_id = m["id"]
        title = m.get("title") if media_type == "movie" else m.get("name")
        title_clean = title.lower().strip()
        date_val = m.get("release_date") if media_type == "movie" else m.get("first_air_date")
        in_local_library = title_clean in local_titles

        if media_type == "movie":
            in_service = tmdb_id in radarr_tmdb_ids
            status = "in_library" if in_local_library else ("in_radarr" if in_service else "not_added")
            tvdb_id = None
            requested_by = tmdb_req_map.get(tmdb_id) or title_req_map.get(title_clean)
        else:
            tvdb_id = external_ids_map.get(tmdb_id)
            in_service = bool(tvdb_id) and tvdb_id in sonarr_tvdb_ids
            status = "in_library" if in_local_library else ("in_sonarr" if in_service else "not_added")
            requested_by = (tvdb_req_map.get(tvdb_id) if tvdb_id else None) or title_req_map.get(title_clean)

        cast_trailer = cast_trailer_map.get(tmdb_id, _core._EMPTY_CAST_TRAILER)

        items.append({
            "tmdb_id": tmdb_id,
            "tvdb_id": tvdb_id,
            "media_type": media_type,
            "title": title,
            "release_date": date_val,
            "overview": m.get("overview"),
            "poster_url": f"https://image.tmdb.org/t/p/w500{m.get('poster_path')}",
            "backdrop_url": f"https://image.tmdb.org/t/p/original{m.get('backdrop_path')}" if m.get("backdrop_path") else None,
            "rating": round(m.get("vote_average", 0.0), 1) if m.get("vote_average") else None,
            "genres": [genre_map[gid] for gid in m.get("genre_ids", []) if gid in genre_map],
            "cast": cast_trailer["cast"],
            "trailer_url": cast_trailer["trailer_url"],
            "status": status,
            "requested_by": requested_by,
            "streaming_providers": providers_map.get(tmdb_id, []),
            "networks": networks_map.get(tmdb_id, [])
        })

    await _core.redact_requesters(db, user, items)

    return {
        "media_type": media_type,
        "window": window,
        "count": len(items),
        "items": items
    }

@router.get("/media-detail")
async def get_media_detail_full(
    tmdb_id: int = Query(...),
    type: str = Query("movie", description="movie or tv"),
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(get_current_active_user)
):
    """
    Full detail view for a single title (overview, cast, trailer, watch
    providers) plus a deduped Similar+Recommended "more like this" list, each
    with its own in-library/in-arr status - powers the reusable title detail
    modal used across Search, Coming Soon, Trending, and Calendar.
    """
    if type not in ("movie", "tv"):
        type = "movie"

    tmdb_res = await db.execute(select(IntegrationConfig).where(IntegrationConfig.service_name == "tmdb"))
    tmdb_cfg = tmdb_res.scalar_one_or_none()
    if not tmdb_cfg or not tmdb_cfg.enabled or not tmdb_cfg.api_key_encrypted:
        raise HTTPException(status_code=400, detail="TMDb is not configured. Add a TMDb API key in Admin settings first.")

    client = _core.TMDbClient(tmdb_cfg.api_url, tmdb_cfg.api_key_encrypted, http_client=_core.SHARED_HTTP_CLIENT)

    details = await (client.get_movie_details(tmdb_id) if type == "movie" else client.get_tv_details(tmdb_id))
    if not details:
        raise HTTPException(status_code=404, detail="Could not find this title on TMDb.")

    title = details.get("title") if type == "movie" else details.get("name")
    if not title:
        raise HTTPException(status_code=404, detail="Could not find this title on TMDb.")

    collection_raw: Optional[Dict[str, Any]] = None
    if type == "movie":
        collection_ref = details.get("belongs_to_collection")
        collection_id = collection_ref.get("id") if isinstance(collection_ref, dict) else None
        recs, similar, providers, collection_raw = await asyncio.gather(
            client.get_movie_recommendations(tmdb_id),
            client.get_similar_movies(tmdb_id),
            client.get_movie_watch_providers(tmdb_id),
            client.get_collection(collection_id) if collection_id else _none_async(),
        )
        runtime = details.get("runtime")
    else:
        recs, similar, providers = await asyncio.gather(
            client.get_tv_recommendations(tmdb_id),
            client.get_similar_tv(tmdb_id),
            client.get_tv_watch_providers(tmdb_id)
        )
        episode_runtimes = details.get("episode_run_time") or []
        runtime = episode_runtimes[0] if episode_runtimes else None

    cast_trailer_map = await _core._get_cast_and_trailer(client, [tmdb_id], db, media_type=type)
    cast_trailer = cast_trailer_map.get(tmdb_id, _core._EMPTY_CAST_TRAILER)

    # Recommendations first (generally closer matches), then similar, deduped
    # by id and excluding the title itself.
    seen_ids = {tmdb_id}
    related_raw = []
    for item in list(recs) + list(similar):
        rid = item.get("id")
        if not rid or rid in seen_ids or not item.get("poster_path"):
            continue
        seen_ids.add(rid)
        related_raw.append(item)
    related_raw = related_raw[:12]
    related_ids = [item["id"] for item in related_raw]

    items_res = await db.execute(select(MediaItem).where(MediaItem.media_type == type))
    all_local = list(items_res.scalars().all())
    title_clean = title.lower().strip()
    if type == "movie":
        local_titles = {it.title.lower().strip() for it in all_local}
        matches = [it for it in all_local if it.title.lower().strip() == title_clean]
    else:
        from media_manager.web.api.inventory import get_tv_show_name
        local_titles = set()
        matches = []
        for it in all_local:
            show = (get_tv_show_name(it.path) or it.title or "").lower().strip()
            if show:
                local_titles.add(show)
            if show == title_clean:
                matches.append(it)
    matches.sort(key=lambda it: it.quality_score or 0, reverse=True)

    # Loaded against the full `matches` set (not the [:20]-capped local_files
    # below) so a large show's total isn't undercounted.
    from media_manager.web.services.playback_lookup import (
        isoformat as _pb_isoformat, load_stats_by_media_item, merge_stats, sources_with_plays
    )
    stats_by_item = await load_stats_by_media_item(db, [it.id for it in matches])

    local_files = []
    for it in matches[:20]:
        it_stats = stats_by_item.get(it.id, [])
        it_play_count, it_last_played = merge_stats(it_stats)
        local_files.append({
            "id": it.id,
            "path": it.path,
            "resolution": it.resolution,
            "quality_score": it.quality_score,
            "size_bytes": it.size_bytes,
            "season": it.season,
            "episode": it.episode,
            "video_codec": it.video_codec,
            "audio_codec": it.audio_codec,
            "play_count": it_play_count,
            "last_played_at": _pb_isoformat(it_last_played),
            "play_sources": sources_with_plays(it_stats),
        })

    playback_summary: Dict[str, Any] = {}
    if type == "movie":
        primary_stats = stats_by_item.get(matches[0].id, []) if matches else []
        primary_count, primary_last_played = merge_stats(primary_stats)
        playback_summary = {
            "play_count": primary_count,
            "last_played_at": _pb_isoformat(primary_last_played),
            "play_sources": sources_with_plays(primary_stats),
        }
    else:
        total_plays = 0
        never_played = 0
        overall_last_played = None
        overall_sources = set()
        for it in matches:
            stats = stats_by_item.get(it.id, [])
            play_count, last_played_at = merge_stats(stats)
            total_plays += play_count
            if play_count == 0:
                never_played += 1
            if last_played_at and (not overall_last_played or last_played_at > overall_last_played):
                overall_last_played = last_played_at
            overall_sources.update(sources_with_plays(stats))
        playback_summary = {
            "total_plays": total_plays,
            "episode_count": len(matches),
            "never_played_episode_count": never_played,
            "last_played_at": _pb_isoformat(overall_last_played),
            "play_sources": sorted(overall_sources),
        }

    radarr_tmdb_ids = set()
    sonarr_tvdb_ids = set()
    tvdb_id = None
    related_external_ids: Dict[int, Optional[int]] = {}
    if type == "movie":
        radarr_tmdb_ids = await _core._get_radarr_tmdb_ids(db)
    else:
        sonarr_tvdb_ids = await _core._get_sonarr_tvdb_ids(db)
        external_ids = await client.get_tv_external_ids(tmdb_id)
        tvdb_id = external_ids.get("tvdb_id") if external_ids else None
        related_external_ids = await _core._get_tv_external_ids_batch(client, related_ids)

    def compute_status(item_id: int, item_title: str, item_tvdb_id: Optional[int]) -> str:
        title_clean = item_title.lower().strip()
        if title_clean in local_titles:
            return "in_library"
        if type == "movie":
            return "in_radarr" if item_id in radarr_tmdb_ids else "not_added"
        return "in_sonarr" if (item_tvdb_id and item_tvdb_id in sonarr_tvdb_ids) else "not_added"

    tmdb_req_map, tvdb_req_map, title_req_map = await _core._get_request_user_mappings(db)
    title_clean = title.lower().strip()
    requested_by = (
        tmdb_req_map.get(tmdb_id) if type == "movie" else (tvdb_req_map.get(tvdb_id) if tvdb_id else None)
    ) or title_req_map.get(title_clean)

    related = []
    for item in related_raw:
        rid = item["id"]
        rtitle = item.get("title") if type == "movie" else item.get("name")
        if not rtitle:
            continue
        r_tvdb_id = related_external_ids.get(rid) if type == "tv" else None
        related.append({
            "tmdb_id": rid,
            "tvdb_id": r_tvdb_id,
            "title": rtitle,
            "poster_url": f"https://image.tmdb.org/t/p/w342{item.get('poster_path')}",
            "rating": round(item.get("vote_average", 0.0), 1) if item.get("vote_average") else None,
            "status": compute_status(rid, rtitle, r_tvdb_id)
        })

    collection = _build_collection_summary(
        collection_raw, tmdb_id, lambda pid, ptitle: compute_status(pid, ptitle, None)
    )

    role = user.get("role") if isinstance(user, dict) else getattr(user, "role", None)
    if role != "admin" or await admin_totp_blocked(db, user):
        # Host and technical detail is admin-only, as in the inventory list.
        for entry in local_files:
            for field in ("path", "video_codec", "audio_codec", "quality_score"):
                entry.pop(field, None)
    requester = {"requested_by": requested_by}
    await _core.redact_requesters(db, user, [requester])
    requested_by = requester["requested_by"]

    return {
        "tmdb_id": tmdb_id,
        "tvdb_id": tvdb_id,
        "type": type,
        "title": title,
        "release_date": details.get("release_date") if type == "movie" else details.get("first_air_date"),
        "overview": details.get("overview"),
        "poster_url": f"https://image.tmdb.org/t/p/w500{details.get('poster_path')}" if details.get("poster_path") else None,
        "backdrop_url": f"https://image.tmdb.org/t/p/original{details.get('backdrop_path')}" if details.get("backdrop_path") else None,
        "rating": round(details.get("vote_average", 0.0), 1) if details.get("vote_average") else None,
        "runtime": runtime,
        "genres": [g.get("name") for g in details.get("genres", []) if g.get("name")],
        "cast": cast_trailer["cast"],
        "trailer_url": cast_trailer["trailer_url"],
        "streaming_providers": providers,
        "networks": [n.get("name") for n in details.get("networks", []) if n.get("name")] if type == "tv" else [],
        "status": compute_status(tmdb_id, title, tvdb_id),
        "requested_by": requested_by,
        "related": related,
        "collection": collection,
        "local_files": local_files,
        "playback": playback_summary,
    }


async def _none_async() -> None:
    return None


def _build_collection_summary(
    collection_raw: Optional[Dict[str, Any]],
    current_tmdb_id: int,
    status_for,
) -> Optional[Dict[str, Any]]:
    """
    Shapes a TMDb /collection/{id} payload into "you own X of Y" progress for
    the title detail modal. Parts are ordered by release date (undated last);
    `status_for(tmdb_id, title)` is the caller's in_library/in_radarr/not_added
    resolver so ownership matches the rest of the modal.
    """
    if not isinstance(collection_raw, dict) or not collection_raw.get("id"):
        return None
    parts = []
    for part in collection_raw.get("parts") or []:
        pid = part.get("id")
        ptitle = part.get("title")
        if not pid or not ptitle:
            continue
        release_date = part.get("release_date") or ""
        parts.append({
            "tmdb_id": pid,
            "title": ptitle,
            "release_date": release_date or None,
            "year": release_date[:4] or None,
            "poster_url": f"https://image.tmdb.org/t/p/w342{part['poster_path']}" if part.get("poster_path") else None,
            "status": status_for(pid, ptitle),
            "is_current": pid == current_tmdb_id,
        })
    if not parts:
        return None
    parts.sort(key=lambda p: (p["release_date"] is None, p["release_date"] or ""))
    return {
        "id": collection_raw["id"],
        "name": collection_raw.get("name") or "Collection",
        "total": len(parts),
        "owned_count": sum(1 for p in parts if p["status"] == "in_library"),
        "added_count": sum(1 for p in parts if p["status"] in ("in_library", "in_radarr")),
        "parts": parts,
    }
