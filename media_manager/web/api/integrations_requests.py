"""Per-user request mapping and /my-requests (split from integrations.py)."""
import re
import json
import time
import asyncio
from typing import List, Dict, Any, Tuple
from fastapi import Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from media_manager.database import get_async_db
from media_manager.models import IntegrationConfig, User, AppLogEvent
from media_manager.web.api.auth import admin_totp_blocked, get_current_active_user
from media_manager.web.services import request_status

import logging
from media_manager.web.api import integrations as _core

logger = logging.getLogger("media_manager.web.api.integrations")

router = _core.router

async def _get_request_user_mappings(db: AsyncSession) -> Tuple[Dict[int, str], Dict[int, str], Dict[str, str]]:
    """
    Returns (tmdb_to_username, tvdb_to_username, title_to_username) mappings from AppLogEvent entries.
    Cached for REQUEST_USER_MAPPINGS_CACHE_TTL_SECONDS - this is called from nearly every
    discovery endpoint (search/upcoming/calendar/trending/media-detail/metadata), and the
    full [MEDIA_REQUEST] event history only grows, so re-scanning/re-parsing it on every
    request gets more expensive over the app's lifetime for no benefit.
    """
    now = time.time()
    cached = _core.IN_MEMORY_REQUEST_USER_MAPPINGS_CACHE
    if cached and (now - cached.get("fetched_at", 0)) < _core.REQUEST_USER_MAPPINGS_CACHE_TTL_SECONDS:
        return cached["tmdb_map"], cached["tvdb_map"], cached["title_map"]

    res = await db.execute(select(AppLogEvent).where(AppLogEvent.event_tag == "[MEDIA_REQUEST]"))
    events = res.scalars().all()
    
    tmdb_map = {}
    tvdb_map = {}
    title_map = {}
    for ev in events:
        uname = None
        title = None
        if ev.context_json:
            try:
                data = json.loads(ev.context_json)
                uname = data.get("username")
                if uname:
                    if "tmdb_id" in data:
                        tmdb_map[int(data["tmdb_id"])] = uname
                    if "tvdb_id" in data:
                        tvdb_map[int(data["tvdb_id"])] = uname
                    if "title" in data:
                        title_map[data["title"].lower().strip()] = uname
            except Exception:
                pass
        
        # Fallback to regex parsing of the logs for backwards compatibility
        if not uname and ev.message:
            import re
            m = re.search(r"User '([^']+)' requested (movie|TV show) '([^']+)'", ev.message)
            if m:
                uname = m.group(1)
                title = m.group(3)
                title_map[title.lower().strip()] = uname
                
                m_id = re.search(r"\(TMDb:\s*(\d+)\)", ev.message)
                if m_id:
                    tmdb_map[int(m_id.group(1))] = uname
                m_id_tv = re.search(r"\(TVDb:\s*(\d+)\)", ev.message)
                if m_id_tv:
                    tvdb_map[int(m_id_tv.group(1))] = uname

    _core.IN_MEMORY_REQUEST_USER_MAPPINGS_CACHE.clear()
    _core.IN_MEMORY_REQUEST_USER_MAPPINGS_CACHE.update({
        "fetched_at": now, "tmdb_map": tmdb_map, "tvdb_map": tvdb_map, "title_map": title_map
    })
    return tmdb_map, tvdb_map, title_map


async def redact_requesters(db: AsyncSession, user, items: List[Dict[str, Any]]) -> None:
    """Who asked for a title is admin-only, apart from your own name. Mutates `items`,
    so pass response copies, never cached dicts."""
    def field(name):
        return user.get(name) if isinstance(user, dict) else getattr(user, name, None)

    hidden = [i for i in items if i.get("requested_by") and i["requested_by"] != field("username")]
    if not hidden:
        return
    if field("role") == "admin" and not await admin_totp_blocked(db, user):
        return
    for item in hidden:
        item["requested_by"] = None


@router.get("/my-requests")
async def get_my_requests(
    user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_async_db)
):
    """
    Lists the current user's own past media requests (from the requests table,
    seeded from old [MEDIA_REQUEST] log events) with a computed status: "available" (already downloaded/imported -
    checked against the local library and Radarr/Sonarr's own file-presence
    data), "downloading" (present in the Radarr/Sonarr download queue), or
    "requested" (neither yet - search still pending or hasn't matched).
    """
    username = getattr(user, "username", None) or (user.get("username") if isinstance(user, dict) else None)
    if not username:
        raise HTTPException(status_code=401, detail="Could not determine current user.")

    requests_list = await request_status.load_requests(db, username=username)
    if not requests_list:
        return {"count": 0, "requests": []}
    await request_status.apply_statuses(db, requests_list, _core.RadarrClient, _core.SonarrClient, _core.SHARED_HTTP_CLIENT)
    for r in requests_list:
        r.pop("username", None)
        r.pop("dedupe_key", None)
        r["requested_at"] = r["requested_at"].isoformat()

    tmdb_res = await db.execute(select(IntegrationConfig).where(IntegrationConfig.service_name == "tmdb"))
    tmdb_cfg = tmdb_res.scalar_one_or_none()

    # Enrich with the same poster/overview/cast/trailer detail the other
    # discovery pages (Coming Soon, Trending) show inline, rather than a bare
    # title+status list. Degrades gracefully (blank fields) if TMDb isn't
    # configured or a title has no tmdb_id (e.g. parsed from an older log
    # event that predates tmdb_id tracking).
    for r in requests_list:
        r.update({"overview": None, "poster_url": None, "backdrop_url": None, "rating": None, "genres": [], "cast": [], "trailer_url": None, "networks": [], "streaming_providers": []})

    if tmdb_cfg and tmdb_cfg.enabled and tmdb_cfg.api_key_encrypted:
        client = _core.TMDbClient(tmdb_cfg.api_url, tmdb_cfg.api_key_encrypted, http_client=_core.SHARED_HTTP_CLIENT)
        movie_ids = [r["tmdb_id"] for r in requests_list if r["media_type"] == "movie" and r["tmdb_id"]]
        tv_ids = [r["tmdb_id"] for r in requests_list if r["media_type"] == "tv" and r["tmdb_id"]]

        async def _fetch_movie(tid):
            return tid, await client.get_movie_details(tid)

        async def _fetch_tv(tid):
            return tid, await client.get_tv_details(tid)

        detail_pairs = await asyncio.gather(
            *[_fetch_movie(tid) for tid in movie_ids],
            *[_fetch_tv(tid) for tid in tv_ids]
        )
        details_map = {tid: d for tid, d in detail_pairs if d}

        cast_trailer_map: Dict[int, Dict[str, Any]] = {}
        if movie_ids:
            cast_trailer_map.update(await _core._get_cast_and_trailer(client, movie_ids, db, media_type="movie"))
        if tv_ids:
            cast_trailer_map.update(await _core._get_cast_and_trailer(client, tv_ids, db, media_type="tv"))

        providers_map: Dict[int, List[str]] = {}
        if movie_ids:
            providers_map.update(await _core._get_movie_watch_providers_batch(client, movie_ids))
        if tv_ids:
            providers_map.update(await _core._get_tv_watch_providers_batch(client, tv_ids))

        for r in requests_list:
            tid = r["tmdb_id"]
            details = details_map.get(tid) if tid else None
            if details:
                r["overview"] = details.get("overview")
                r["poster_url"] = f"https://image.tmdb.org/t/p/w500{details.get('poster_path')}" if details.get("poster_path") else None
                r["backdrop_url"] = f"https://image.tmdb.org/t/p/original{details.get('backdrop_path')}" if details.get("backdrop_path") else None
                r["rating"] = round(details.get("vote_average", 0.0), 1) if details.get("vote_average") else None
                r["genres"] = [g.get("name") for g in details.get("genres", []) if g.get("name")]
                if r["media_type"] == "tv":
                    r["networks"] = [n.get("name") for n in details.get("networks", []) if n.get("name")]
            cast_trailer = cast_trailer_map.get(tid, _core._EMPTY_CAST_TRAILER) if tid else _core._EMPTY_CAST_TRAILER
            r["cast"] = cast_trailer["cast"]
            r["trailer_url"] = cast_trailer["trailer_url"]
            r["streaming_providers"] = providers_map.get(tid, []) if tid else []

    return {"count": len(requests_list), "requests": requests_list}
