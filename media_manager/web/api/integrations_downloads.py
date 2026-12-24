"""Syncthing, SABnzbd, calendar and download-queue endpoints (split from integrations.py)."""
import os
import re
import time
import asyncio
from datetime import datetime, timedelta
from typing import Optional, List, Dict, Any
from media_manager.features import require_feature
from fastapi import Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from media_manager.database import get_async_db
from media_manager.models import IntegrationConfig, User, ServiceHeartbeat
from media_manager.web.api.auth import admin_totp_blocked, get_current_active_user, get_admin_user

import logging
from media_manager.web.api import integrations as _core

logger = logging.getLogger("media_manager.web.api.integrations")

router = _core.router
_DL = Depends(require_feature("downloads"))  # whole download stack is one switchable module
_ADMIN = Depends(get_admin_user)  # host paths, file names and device traffic
# What a non-admin needs to show progress on My Requests.
_PUBLIC_QUEUE_FIELDS = ("type", "title", "status", "progress_pct", "timeleft")

@router.get("/syncthing/downloads", dependencies=[_DL, _ADMIN])
async def get_syncthing_downloads(db: AsyncSession = Depends(get_async_db)):
    result = await db.execute(select(IntegrationConfig).where(IntegrationConfig.service_name == "syncthing"))
    config = result.scalar_one_or_none()

    if not config or not config.enabled:
        return {"enabled": False, "folders": [], "warning": "Syncthing not configured."}

    client = _core.SyncthingClient(config.api_url, config.api_key_encrypted, http_client=_core.SHARED_HTTP_CLIENT)
    folders = await client.get_folders()
    
    folder_details = []
    total_need_bytes = 0

    async def fetch_folder_status(f):
        fid = f.get("id")
        label = f.get("label") or fid
        path = f.get("path")
        
        status_data = await client.get_db_status(fid)
        need_data = await client.get_db_need(fid)
        
        state = status_data.get("state", "unknown")
        global_bytes = status_data.get("globalBytes", 0)
        need_bytes = status_data.get("needBytes", 0)
        
        completion = 100.0
        if global_bytes > 0:
            completion = round(((global_bytes - need_bytes) / global_bytes) * 100, 1)
            if completion < 0:
                completion = 0.0
            if completion > 100:
                completion = 100.0
                
        # Parse needed files (in progress/queued)
        needed_files = []
        # progress section
        for item in need_data.get("progress", []):
            needed_files.append({
                "name": item.get("name"),
                "size": item.get("size", 0),
                "status": "downloading"
            })
        for item in need_data.get("queued", []):
            needed_files.append({
                "name": item.get("name"),
                "size": item.get("size", 0),
                "status": "queued"
            })
            
        return {
            "id": fid,
            "label": label,
            "path": path,
            "state": state,
            "completion": completion,
            "global_bytes": global_bytes,
            "need_bytes": need_bytes,
            "needed_files": needed_files
        }

    if folders:
        folder_details = await asyncio.gather(*[fetch_folder_status(f) for f in folders])
        for fd in folder_details:
            total_need_bytes += fd["need_bytes"]

    # Also fetch connections to get global metrics or total bytes
    connections_data = await client.get_connections()
    total_in_bytes = 0
    total_out_bytes = 0
    connections = connections_data.get("connections", {})
    for device_id, conn in connections.items():
        total_in_bytes += conn.get("inBytesTotal", 0)
        total_out_bytes += conn.get("outBytesTotal", 0)

    return {
        "enabled": True,
        "total_need_bytes": total_need_bytes,
        "total_in_bytes": total_in_bytes,
        "total_out_bytes": total_out_bytes,
        "folders": folder_details
    }

@router.get("/syncthing/history", dependencies=[_DL, _ADMIN])
async def get_syncthing_history(
    days: int = Query(7, description="Number of days of history to fetch"),
    db: AsyncSession = Depends(get_async_db)
):
    result = await db.execute(select(IntegrationConfig).where(IntegrationConfig.service_name == "syncthing"))
    config = result.scalar_one_or_none()

    if not config or not config.enabled:
        return {"enabled": False, "history": [], "warning": "Syncthing not configured."}

    client = _core.SyncthingClient(config.api_url, config.api_key_encrypted, http_client=_core.SHARED_HTTP_CLIENT)
    events = await client.get_events(events="ItemFinished", limit=1000)

    now = datetime.utcnow()
    cutoff = now - timedelta(days=days)
    
    history_items = []
    for ev in events:
        try:
            event_time = datetime.fromisoformat(ev.get("time").replace("Z", "+00:00")).replace(tzinfo=None)
        except Exception:
            continue
            
        if event_time < cutoff:
            continue
            
        data = ev.get("data", {})
        item_path = data.get("item")
        action = data.get("action", "update")
        
        if action == "delete":
            continue
            
        history_items.append({
            "id": ev.get("id"),
            "time": event_time.isoformat() + "Z",
            "folder": data.get("folder"),
            "filename": os.path.basename(item_path) if item_path else "Unknown",
            "path": item_path,
            "status": "Failed" if data.get("error") else "Completed",
            "error": data.get("error")
        })
        
    history_items.sort(key=lambda x: x["time"], reverse=True)
    
    return {
        "enabled": True,
        "days": days,
        "history": history_items
    }

@router.get("/sabnzbd/queue", dependencies=[_DL, _ADMIN])
async def get_sabnzbd_queue(db: AsyncSession = Depends(get_async_db)):
    result = await db.execute(select(IntegrationConfig).where(IntegrationConfig.service_name == "sabnzbd"))
    config = result.scalar_one_or_none()

    if not config or not config.enabled:
        return {"speed": "0 MB/s", "queue": [], "warning": "SABnzbd not configured."}

    client = _core.SABnzbdClient(config.api_url, config.api_key_encrypted, http_client=_core.SHARED_HTTP_CLIENT)
    queue = await client.get_queue()

    slots = queue.get("slots", [])
    return {
        "speed": queue.get("speed", "0 B/s"),
        "size_remaining": queue.get("sizeleft", "0 MB"),
        "queue": [
            {
                "nzo_id": s.get("nzo_id"),
                "filename": s.get("filename"),
                "size": s.get("size"),
                "percentage": s.get("percentage"),
                "timeleft": s.get("timeleft")
            }
            for s in slots
        ]
    }

def user_role(user) -> Optional[str]:
    return user.get("role") if isinstance(user, dict) else getattr(user, "role", None)


def _parse_arr_date(date_str: Optional[str]) -> float:
    import re
    if not date_str:
        return 0.0
    try:
        # Python 3.10's fromisoformat only accepts 3 or 6 fractional digits,
        # but Sonarr/Radarr sometimes emit other widths (e.g. ".99791Z").
        normalized = re.sub(
            r'\.(\d+)',
            lambda m: '.' + m.group(1).ljust(6, '0')[:6],
            date_str.replace("Z", "+00:00")
        )
        return datetime.fromisoformat(normalized).timestamp()
    except Exception:
        return 0.0


def _normalize_arr_history(records: List[Dict[str, Any]], category: str) -> List[Dict[str, Any]]:
    """
    Converts Sonarr/Radarr history records into SABnzbd-history-shaped slots.
    Import events (downloadFolderImported) are the "completed" entries; Sonarr
    doesn't put size on that event (Radarr does), so fall back to the paired
    "grabbed" event's size, matched by downloadId.
    """
    grabbed_sizes: Dict[str, int] = {}
    for r in records:
        if r.get("eventType") == "grabbed":
            dl_id = r.get("downloadId")
            size = r.get("data", {}).get("size")
            if dl_id and size:
                grabbed_sizes[dl_id] = int(size)

    normalized = []
    for r in records:
        if r.get("eventType") != "downloadFolderImported":
            continue
        dl_id = r.get("downloadId")
        size_bytes = r.get("data", {}).get("size")
        size_bytes = int(size_bytes) if size_bytes else grabbed_sizes.get(dl_id, 0)
        normalized.append({
            "nzo_id": dl_id or f"{category}-history-{r.get('id')}",
            "name": r.get("sourceTitle"),
            "size": f"{round(size_bytes / (1024**3), 1)} GB" if size_bytes else "",
            "status": "Completed",
            "category": category,
            "completed": _core._parse_arr_date(r.get("date")),
            "bytes": size_bytes
        })
    return normalized


@router.get("/sabnzbd/history", dependencies=[_DL, _ADMIN])
async def get_sabnzbd_history(db: AsyncSession = Depends(get_async_db)):
    import time

    async def _load_config(service_name: str) -> Optional[IntegrationConfig]:
        res = await db.execute(select(IntegrationConfig).where(IntegrationConfig.service_name == service_name))
        return res.scalar_one_or_none()

    # These share the request-scoped AsyncSession, which SQLAlchemy does not allow to be
    # driven concurrently (asyncio.gather here previously raised IllegalStateChangeError /
    # "concurrent operations are not permitted" and leaked the underlying connection).
    sab_config = await _load_config("sabnzbd")
    sonarr_config = await _load_config("sonarr")
    radarr_config = await _load_config("radarr")

    async def _fetch_sab_slots() -> List[Dict[str, Any]]:
        if not sab_config or not sab_config.enabled:
            return []
        client = _core.SABnzbdClient(sab_config.api_url, sab_config.api_key_encrypted, http_client=_core.SHARED_HTTP_CLIENT)
        history = await client.get_history()
        return history.get("slots", [])

    async def _fetch_sonarr_slots() -> List[Dict[str, Any]]:
        if not sonarr_config or not sonarr_config.enabled:
            return []
        client = _core.SonarrClient(sonarr_config.api_url, sonarr_config.api_key_encrypted, http_client=_core.SHARED_HTTP_CLIENT)
        return _normalize_arr_history(await client.get_history(), "tv")

    async def _fetch_radarr_slots() -> List[Dict[str, Any]]:
        if not radarr_config or not radarr_config.enabled:
            return []
        client = _core.RadarrClient(radarr_config.api_url, radarr_config.api_key_encrypted, http_client=_core.SHARED_HTTP_CLIENT)
        return _normalize_arr_history(await client.get_history(), "movies")

    sab_slots, sonarr_slots, radarr_slots = await asyncio.gather(
        _fetch_sab_slots(), _fetch_sonarr_slots(), _fetch_radarr_slots()
    )

    if not sab_slots and not sonarr_slots and not radarr_slots:
        return {
            "slots": [],
            "stats": {
                "7d": {"count": 0, "size_gb": 0.0},
                "15d": {"count": 0, "size_gb": 0.0},
                "30d": {"count": 0, "size_gb": 0.0}
            }
        }

    now = time.time()

    stats = {
        "7d": {"count": 0, "size_bytes": 0},
        "15d": {"count": 0, "size_bytes": 0},
        "30d": {"count": 0, "size_bytes": 0}
    }

    processed_slots = []
    for s in sab_slots:
        processed_slots.append({
            "nzo_id": s.get("nzo_id"),
            "name": s.get("name"),
            "size": s.get("size"),
            "status": s.get("status"),
            "category": s.get("category"),
            "completed": float(s.get("completed") or 0),
            "bytes": int(s.get("bytes") or 0)
        })

    # SAB's own history is the richer source when it still has an entry (it hasn't
    # been cleaned up by Sonarr/Radarr's "remove completed downloads" yet) - only
    # add the Sonarr/Radarr version of a download if SAB no longer has it.
    known_nzo_ids = {s["nzo_id"] for s in processed_slots if s.get("nzo_id")}
    for s in sonarr_slots + radarr_slots:
        if s["nzo_id"] not in known_nzo_ids:
            processed_slots.append(s)
            known_nzo_ids.add(s["nzo_id"])

    processed_slots.sort(key=lambda s: s.get("completed") or 0, reverse=True)

    for s in processed_slots:
        completed_ts = s.get("completed") or 0
        bytes_val = s.get("bytes") or 0
        age_seconds = now - completed_ts

        if completed_ts > 0:
            if age_seconds <= 7 * 86400:
                stats["7d"]["count"] += 1
                stats["7d"]["size_bytes"] += bytes_val
            if age_seconds <= 15 * 86400:
                stats["15d"]["count"] += 1
                stats["15d"]["size_bytes"] += bytes_val
            if age_seconds <= 30 * 86400:
                stats["30d"]["count"] += 1
                stats["30d"]["size_bytes"] += bytes_val

    return {
        "slots": processed_slots,
        "stats": {
            "7d": {"count": stats["7d"]["count"], "size_gb": round(stats["7d"]["size_bytes"] / (1024**3), 2)},
            "15d": {"count": stats["15d"]["count"], "size_gb": round(stats["15d"]["size_bytes"] / (1024**3), 2)},
            "30d": {"count": stats["30d"]["count"], "size_gb": round(stats["30d"]["size_bytes"] / (1024**3), 2)}
        }
    }


async def _attach_missing_tv_tmdb_ids(client: _core.TMDbClient, events: List[Dict[str, Any]]) -> None:
    """Fill tmdb_id on Calendar TV rows when metadata cache missed but Sonarr has tvdb_id."""
    needed = []
    for ev in events:
        if ev.get("type") != "tv" or ev.get("tmdb_id") or not ev.get("tvdb_id"):
            continue
        tvdb_id = ev["tvdb_id"]
        if tvdb_id in _core.IN_MEMORY_TVDB_TO_TMDB_CACHE:
            ev["tmdb_id"] = _core.IN_MEMORY_TVDB_TO_TMDB_CACHE[tvdb_id]
        else:
            needed.append(ev)
    if not needed:
        return
    unique_tvdb = list({ev["tvdb_id"] for ev in needed})

    async def one(tvdb_id):
        tid = await client.find_tv_tmdb_id_by_tvdb(tvdb_id)
        return tvdb_id, tid

    fetched = await asyncio.gather(*[one(v) for v in unique_tvdb])
    for tvdb_id, tid in fetched:
        _core.IN_MEMORY_TVDB_TO_TMDB_CACHE[tvdb_id] = tid
    for ev in needed:
        ev["tmdb_id"] = _core.IN_MEMORY_TVDB_TO_TMDB_CACHE.get(ev["tvdb_id"])


@router.get("/calendar")
async def get_combined_calendar(
    start_date: Optional[str] = Query(None, description="YYYY-MM-DD - overrides the default -7/+23 day window (used by the Calendar view's month navigation)"),
    end_date: Optional[str] = Query(None, description="YYYY-MM-DD - paired with start_date"),
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(get_current_active_user)
):
    r_cfg_res = await db.execute(select(IntegrationConfig).where(IntegrationConfig.service_name == "radarr"))
    radarr_cfg = r_cfg_res.scalar_one_or_none()

    s_cfg_res = await db.execute(select(IntegrationConfig).where(IntegrationConfig.service_name == "sonarr"))
    sonarr_cfg = s_cfg_res.scalar_one_or_none()

    # An explicit start_date/end_date pair (the Calendar view's month grid, which
    # needs whatever month is currently navigated to) takes precedence over the
    # default -7/+23 day window (the List view's always-relevant-to-today range).
    resolved_range = _core._parse_explicit_date_range(start_date, end_date)
    if resolved_range:
        start_date, end_date = resolved_range
    else:
        today = datetime.utcnow()
        start_date = (today - timedelta(days=7)).strftime("%Y-%m-%d")
        end_date = (today + timedelta(days=23)).strftime("%Y-%m-%d")

    events = []
    
    # Query request user mappings
    tmdb_req_map, tvdb_req_map, title_req_map = await _core._get_request_user_mappings(db)

    if radarr_cfg and radarr_cfg.enabled:
        try:
            rc = _core.RadarrClient(radarr_cfg.api_url, radarr_cfg.api_key_encrypted, http_client=_core.SHARED_HTTP_CLIENT)
            movies = await rc.get_calendar(start_date, end_date)
            for m in movies:
                air_date = m.get("physicalRelease") or m.get("digitalRelease") or m.get("inCinemas")
                if air_date:
                    events.append({
                        "type": "movie",
                        "title": m.get("title"),
                        "subtitle": f"Release Year: {m.get('year')}",
                        "date": air_date[:10],
                        "has_file": m.get("hasFile", False),
                        "monitored": m.get("monitored", False),
                        "overview": m.get("overview", ""),
                        "tmdb_id": m.get("tmdbId"),
                        "requested_by": tmdb_req_map.get(m.get("tmdbId")) or title_req_map.get(m.get("title", "").lower().strip())
                    })
        except Exception as e:
            _core.logger.error(f"Error merging Radarr calendar: {e}")

    if sonarr_cfg and sonarr_cfg.enabled:
        try:
            sc = _core.SonarrClient(sonarr_cfg.api_url, sonarr_cfg.api_key_encrypted, http_client=_core.SHARED_HTTP_CLIENT)
            series_list = await sc.get_series()
            series_map = {s.get("id"): s.get("title") for s in series_list}
            series_tvdb_map = {s.get("id"): s.get("tvdbId") for s in series_list}
            series_network_map = {s.get("id"): s.get("network") for s in series_list}
            episodes = await sc.get_calendar(start_date, end_date)
            for ep in episodes:
                air_date = ep.get("airDate")
                series_id = ep.get("seriesId")
                series_title = series_map.get(series_id, "Unknown Show")
                tvdb_id = series_tvdb_map.get(series_id)
                if air_date:
                    se_num = f"S{ep.get('seasonNumber', 0):02d}E{ep.get('episodeNumber', 0):02d}"
                    events.append({
                        "type": "tv",
                        "title": series_title,
                        "subtitle": f"{se_num} — {ep.get('title', '')}",
                        "date": air_date,
                        "has_file": ep.get("hasFile", False),
                        "monitored": ep.get("monitored", False),
                        "overview": ep.get("overview", ""),
                        "network": series_network_map.get(series_id),
                        "tvdb_id": tvdb_id,
                        "requested_by": tvdb_req_map.get(tvdb_id) if tvdb_id is not None else title_req_map.get(series_title.lower().strip())
                    })
        except Exception as e:
            _core.logger.error(f"Error merging Sonarr calendar: {e}")

    tmdb_res = await db.execute(select(IntegrationConfig).where(IntegrationConfig.service_name == "tmdb"))
    tmdb_cfg = tmdb_res.scalar_one_or_none()
    tmdb_client = None
    if tmdb_cfg and tmdb_cfg.enabled and tmdb_cfg.api_key_encrypted:
        tmdb_client = _core.TMDbClient(tmdb_cfg.api_url, tmdb_cfg.api_key_encrypted, http_client=_core.SHARED_HTTP_CLIENT)

    if events:
        await _core._populate_media_details(events, db)
        if tmdb_client:
            await _attach_missing_tv_tmdb_ids(tmdb_client, events)

    events.sort(key=lambda x: x["date"])
    await _core.redact_requesters(db, user, events)
    return events

@router.get("/download-queue", dependencies=[_DL])
async def get_download_queue(
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(get_current_active_user)
):
    """
    Merges Radarr's and Sonarr's own download queues (grabbed releases still
    downloading or pending import) into one list - distinct from the SABnzbd
    queue (/sabnzbd/queue), which reflects the raw NZB job rather than which
    movie/episode it belongs to or its import status.
    """
    r_cfg_res = await db.execute(select(IntegrationConfig).where(IntegrationConfig.service_name == "radarr"))
    radarr_cfg = r_cfg_res.scalar_one_or_none()

    s_cfg_res = await db.execute(select(IntegrationConfig).where(IntegrationConfig.service_name == "sonarr"))
    sonarr_cfg = s_cfg_res.scalar_one_or_none()

    def normalize(rec: Dict[str, Any], item_type: str, title: str) -> Dict[str, Any]:
        size = rec.get("size") or 0
        sizeleft = rec.get("sizeleft") or 0
        progress_pct = round((1 - (sizeleft / size)) * 100, 1) if size else 0
        return {
            "id": rec.get("id"),
            "type": item_type,
            "title": title,
            "status": rec.get("status"),
            "tracked_status": rec.get("trackedDownloadStatus"),
            "size_bytes": size,
            "sizeleft_bytes": sizeleft,
            "progress_pct": progress_pct,
            "timeleft": rec.get("timeleft"),
            "quality": (rec.get("quality") or {}).get("quality", {}).get("name"),
            "indexer": rec.get("indexer"),
            "download_client": rec.get("downloadClient"),
            "protocol": rec.get("protocol"),
            "error_message": rec.get("errorMessage"),
            "movie_id": rec.get("movieId") or (rec.get("movie") or {}).get("id"),
            "series_id": rec.get("seriesId") or (rec.get("series") or {}).get("id"),
            "episode_id": rec.get("episodeId") or (rec.get("episode") or {}).get("id"),
        }

    queue = []

    if radarr_cfg and radarr_cfg.enabled:
        try:
            rc = _core.RadarrClient(radarr_cfg.api_url, radarr_cfg.api_key_encrypted, http_client=_core.SHARED_HTTP_CLIENT)
            for rec in await rc.get_queue():
                movie_title = (rec.get("movie") or {}).get("title") or rec.get("title") or "Unknown Movie"
                queue.append(normalize(rec, "movie", movie_title))
        except Exception as e:
            _core.logger.error(f"Error fetching Radarr queue: {e}")

    if sonarr_cfg and sonarr_cfg.enabled:
        try:
            sc = _core.SonarrClient(sonarr_cfg.api_url, sonarr_cfg.api_key_encrypted, http_client=_core.SHARED_HTTP_CLIENT)
            for rec in await sc.get_queue():
                series_title = (rec.get("series") or {}).get("title") or "Unknown Show"
                episode = rec.get("episode") or {}
                if episode.get("seasonNumber") is not None and episode.get("episodeNumber") is not None:
                    se_num = f"S{episode.get('seasonNumber', 0):02d}E{episode.get('episodeNumber', 0):02d}"
                    title = f"{series_title} - {se_num}"
                else:
                    title = series_title
                queue.append(normalize(rec, "tv", title))
        except Exception as e:
            _core.logger.error(f"Error fetching Sonarr queue: {e}")

    if user_role(user) != "admin" or await admin_totp_blocked(db, user):
        queue = [{k: row[k] for k in _PUBLIC_QUEUE_FIELDS} for row in queue]
    return {"count": len(queue), "queue": queue}


class QueueActionRequest(BaseModel):
    action: str  # remove | retry | search
    type: str  # movie | tv
    id: int
    movie_id: Optional[int] = None
    series_id: Optional[int] = None
    episode_id: Optional[int] = None


@router.post("/download-queue/action", dependencies=[_DL])
async def act_on_download_queue(
    req: QueueActionRequest,
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(get_admin_user)
):
    """Retry, remove, or search-now for a Radarr/Sonarr queue row (stuck grabs). Admin only:
    remove deletes the download from the client."""
    service = "radarr" if req.type == "movie" else "sonarr"
    result = await db.execute(select(IntegrationConfig).where(IntegrationConfig.service_name == service))
    config = result.scalar_one_or_none()
    if not config or not config.enabled:
        raise HTTPException(status_code=400, detail=f"{service.capitalize()} is not configured.")

    client = (
        _core.RadarrClient(config.api_url, config.api_key_encrypted, http_client=_core.SHARED_HTTP_CLIENT)
        if req.type == "movie"
        else _core.SonarrClient(config.api_url, config.api_key_encrypted, http_client=_core.SHARED_HTTP_CLIENT)
    )
    action = (req.action or "").lower()
    if action == "remove":
        ok = await client.delete_queue_item(req.id)
        if not ok:
            raise HTTPException(status_code=502, detail="Failed to remove queue item.")
        return {"success": True, "message": "Removed from queue."}
    if action == "retry":
        ok = await client.grab_queue_item(req.id)
        if not ok:
            raise HTTPException(status_code=502, detail="Failed to retry grab.")
        return {"success": True, "message": "Retry sent."}
    if action == "search":
        if req.type == "movie":
            movie_id = req.movie_id
            if not movie_id:
                raise HTTPException(status_code=400, detail="movie_id is required to search.")
            cmd = await client.trigger_command("MoviesSearch", movieIds=[movie_id])
        else:
            if req.episode_id:
                cmd = await client.trigger_command("EpisodeSearch", episodeIds=[req.episode_id])
            elif req.series_id:
                cmd = await client.trigger_command("SeriesSearch", seriesId=req.series_id)
            else:
                raise HTTPException(status_code=400, detail="series_id or episode_id is required to search.")
        if not (cmd.get("success") or cmd.get("id") or cmd.get("status") == "started"):
            raise HTTPException(status_code=502, detail=cmd.get("error") or "Search command failed.")
        return {"success": True, "message": "Search triggered."}
    raise HTTPException(status_code=400, detail="action must be remove, retry, or search.")


@router.get("/watcher-status", dependencies=[_ADMIN])
async def get_watcher_status(
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(get_current_active_user)
):
    """Whether media-manager-watcher.service has recently written a heartbeat to this DB."""
    from media_manager.heartbeat import STALE_AFTER_SECONDS, WATCHER_SERVICE
    res = await db.execute(select(ServiceHeartbeat).where(ServiceHeartbeat.service == WATCHER_SERVICE))
    row = res.scalar_one_or_none()
    if not row or not row.last_beat_at:
        return {
            "alive": False,
            "stale": True,
            "last_beat_at": None,
            "age_seconds": None,
            "pid": None,
            "hostname": None,
            "detail": "No heartbeat yet. The host watcher must POST to this portal (k3s uses /config/media.db; the watcher uses the checkout SQLite). Restart media-manager-watcher after this deploy.",
        }
    age = (datetime.utcnow() - row.last_beat_at).total_seconds()
    alive = age <= STALE_AFTER_SECONDS
    return {
        "alive": alive,
        "stale": not alive,
        "last_beat_at": row.last_beat_at.isoformat() + "Z",
        "age_seconds": int(age),
        "pid": row.pid,
        "hostname": row.hostname,
        "detail": None if alive else f"Last beat {int(age)}s ago (stale after {STALE_AFTER_SECONDS}s).",
    }
