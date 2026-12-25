import os
import re
import hashlib
import io
import json
import time
import asyncio
import httpx
import logging
from datetime import datetime, timedelta
from typing import Optional, List, Dict, Any, Tuple
from urllib.parse import quote, unquote, urlparse
from PIL import Image
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel
from sqlalchemy import select, or_
from sqlalchemy.ext.asyncio import AsyncSession

from media_manager.database import get_async_db, AsyncSessionLocal
from media_manager.secrets_at_rest import UnreadableSecret
from media_manager.models import IntegrationConfig, User, MediaItem, ArtworkCache, MetadataCache, MonitoredDirectory, MovieCastCache, AppLogEvent, ServiceHeartbeat
from media_manager.web.api.auth import get_current_active_user, get_admin_user
from media_manager.integrations.radarr import RadarrClient
from media_manager.integrations.sonarr import SonarrClient
from media_manager.integrations.sabnzbd import SABnzbdClient
from media_manager.integrations.fanart import FanartClient
from media_manager.integrations.tmdb import TMDbClient
from media_manager.web.services import request_status
from media_manager.integrations.syncthing import SyncthingClient
logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/integrations",
    tags=["integrations"],
    dependencies=[Depends(get_current_active_user)],
)

# Set by web/app.py's lifespan to one pooled httpx.AsyncClient shared by every
# Radarr/Sonarr/SABnzbd/TMDb/Fanart/Syncthing client constructed below, instead of
# each opening a fresh client (and TCP/TLS handshake) per call. Stays None outside
# the running app (tests, standalone scripts), in which case each client falls back
# to its old per-call ephemeral client - see BaseHTTPClient.
SHARED_HTTP_CLIENT: Optional[httpx.AsyncClient] = None

# In-memory fast artwork cache for 0ms sub-millisecond responses
IN_MEMORY_ARTWORK_CACHE: Dict[str, Dict[str, Any]] = {}
IN_MEMORY_METADATA_CACHE: Dict[str, Dict[str, Any]] = {}

# Upcoming Movies feature caches. The discover list and Radarr's own library both
# change over time (unlike artwork/metadata, which are effectively permanent), so
# these are time-boxed rather than cached forever.
UPCOMING_DISCOVER_CACHE_TTL_SECONDS = 6 * 3600
RADARR_LIBRARY_CACHE_TTL_SECONDS = 120
SONARR_LIBRARY_CACHE_TTL_SECONDS = 120
IN_MEMORY_UPCOMING_DISCOVER_CACHE: Dict[Tuple[str, str], Dict[str, Any]] = {}
IN_MEMORY_UPCOMING_TV_DISCOVER_CACHE: Dict[Tuple[str, str], Dict[str, Any]] = {}
IN_MEMORY_RADARR_LIBRARY_CACHE: Dict[str, Any] = {}
IN_MEMORY_SONARR_LIBRARY_CACHE: Dict[str, Any] = {}
IN_MEMORY_CAST_CACHE: Dict[int, List[Dict[str, Any]]] = {}
IN_MEMORY_RELEASE_INFO_CACHE: Dict[int, List[Dict[str, Any]]] = {}
IN_MEMORY_TV_WATCH_PROVIDERS_CACHE: Dict[int, List[str]] = {}
IN_MEMORY_MOVIE_WATCH_PROVIDERS_CACHE: Dict[int, List[str]] = {}
IN_MEMORY_TV_NETWORKS_CACHE: Dict[int, List[str]] = {}
IN_MEMORY_TV_EXTERNAL_IDS_CACHE: Dict[int, Optional[int]] = {}
IN_MEMORY_TVDB_TO_TMDB_CACHE: Dict[int, Optional[int]] = {}

# Trending shifts daily, so it gets a much shorter TTL than the discover caches above.
TRENDING_CACHE_TTL_SECONDS = 3600
IN_MEMORY_TRENDING_CACHE: Dict[Tuple[str, str], Dict[str, Any]] = {}
DISCOVERY_RESULT_LIMIT = 40
# Ingress/nginx typically 504s around 60s. Per-call httpx timeouts do not always
# fire on stalled DNS, so batch TMDb fan-out must be time-boxed as a whole.
TMDB_BATCH_TIMEOUT_SECONDS = 12.0
TMDB_BATCH_CONCURRENCY = 8
TRENDING_ENRICH_TIMEOUT_SECONDS = 20.0
# Search hits Radarr/Sonarr then TMDb enrichment. Broad queries (e.g. "batman")
# can exceed ingress timeouts and return HTML 502/504, which the SPA used to
# JSON.parse. Keep the whole remote+enrich path under ~30s.
SEARCH_REMOTE_TIMEOUT_SECONDS = 12.0
SEARCH_LIBRARY_IDS_TIMEOUT_SECONDS = 8.0
SEARCH_ENRICH_TIMEOUT_SECONDS = 18.0

# Same short-lived pattern as RADARR/SONARR_LIBRARY_CACHE - needs to reflect a user's
# own just-submitted request fairly quickly, but doesn't need to be instant.
REQUEST_USER_MAPPINGS_CACHE_TTL_SECONDS = 120
IN_MEMORY_REQUEST_USER_MAPPINGS_CACHE: Dict[str, Any] = {}

def find_local_artwork(file_path: str) -> Dict[str, Optional[str]]:
    """
    Scans the directory of a local media file for local artwork image files (poster.jpg, backdrop.jpg, logo.png, etc.).
    """
    if not file_path or not os.path.exists(file_path):
        return {"poster": None, "background": None, "logo": None, "banner": None}

    file_dir = os.path.dirname(file_path) if os.path.isfile(file_path) else file_path
    parent_dir = os.path.dirname(file_dir)

    search_dirs = [file_dir]
    if parent_dir and parent_dir != file_dir and os.path.exists(parent_dir):
        search_dirs.append(parent_dir)

    found = {"poster": None, "background": None, "logo": None, "banner": None}

    poster_names = ["poster.jpg", "poster.png", "folder.jpg", "folder.png", "cover.jpg", "cover.png"]
    backdrop_names = ["backdrop.jpg", "backdrop.png", "fanart.jpg", "fanart.png", "background.jpg", "background.png"]
    logo_names = ["logo.png", "clearlogo.png", "clearart.png", "logo.jpg"]
    banner_names = ["banner.jpg", "banner.png"]

    basestem = os.path.splitext(os.path.basename(file_path))[0] if os.path.isfile(file_path) else ""

    for d in search_dirs:
        try:
            entries = os.listdir(d)
            entries_lower = {e.lower(): e for e in entries}

            if not found["poster"]:
                for p in poster_names:
                    if p.lower() in entries_lower:
                        found["poster"] = os.path.join(d, entries_lower[p.lower()])
                        break
                if not found["poster"] and basestem:
                    for ext in [".jpg", ".png", "-poster.jpg", "-poster.png"]:
                        cand = f"{basestem}{ext}".lower()
                        if cand in entries_lower:
                            found["poster"] = os.path.join(d, entries_lower[cand])
                            break

            if not found["background"]:
                for b in backdrop_names:
                    if b.lower() in entries_lower:
                        found["background"] = os.path.join(d, entries_lower[b.lower()])
                        break

            if not found["logo"]:
                for l in logo_names:
                    if l.lower() in entries_lower:
                        found["logo"] = os.path.join(d, entries_lower[l.lower()])
                        break

            if not found["banner"]:
                for bn in banner_names:
                    if bn.lower() in entries_lower:
                        found["banner"] = os.path.join(d, entries_lower[bn.lower()])
                        break
        except Exception:
            pass

    return found

class UpdateIntegrationRequest(BaseModel):
    api_url: str
    api_key: str
    enabled: Optional[bool] = True

@router.get("/config")
async def get_integration_configs(
    admin: User = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db)
):
    result = await db.execute(select(IntegrationConfig))
    # request_policy / feature_flags are internal settings rows, not integrations.
    configs = [c for c in result.scalars().all() if getattr(c, "service_name", None) not in ("request_policy", "feature_flags", "oidc")]
    return {
        "configs": [
            {
                "id": c.id,
                "service_name": c.service_name,
                "api_url": c.api_url,
                "api_key": c.api_key_encrypted,
                "key_unreadable": isinstance(c.api_key_encrypted, UnreadableSecret),
                "enabled": c.enabled,
                "status": c.status,
                "last_checked_at": c.last_checked_at.isoformat() + "Z" if c.last_checked_at else None
            }
            for c in configs
        ]
    }

@router.put("/config/{service_name}")
async def update_integration_config(
    service_name: str,
    req: UpdateIntegrationRequest,
    admin: User = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db)
):
    if service_name not in ["radarr", "sonarr", "sabnzbd", "fanart", "tmdb", "email", "syncthing"]:
        raise HTTPException(status_code=400, detail="Invalid service_name")

    default_url = "smtp.example.com:587:you@example.com:true" if service_name == "email" else ("https://api.themoviedb.org/3" if service_name == "tmdb" else ("https://webservice.fanart.tv/v3" if service_name == "fanart" else ("http://localhost:8384" if service_name == "syncthing" else "")))

    result = await db.execute(select(IntegrationConfig).where(IntegrationConfig.service_name == service_name))
    config = result.scalar_one_or_none()

    if not config:
        config = IntegrationConfig(
            service_name=service_name,
            api_url=req.api_url or default_url,
            api_key_encrypted=req.api_key,
            enabled=req.enabled,
            status="HEALTHY",
            last_checked_at=datetime.utcnow()
        )
        db.add(config)
    else:
        config.api_url = req.api_url or default_url
        config.api_key_encrypted = req.api_key
        config.enabled = req.enabled
        config.status = "HEALTHY"
        config.last_checked_at = datetime.utcnow()

    await db.commit()
    return {"message": f"{service_name} configuration updated successfully"}

@router.post("/test/{service_name}")
async def test_integration_connection(
    service_name: str,
    req: UpdateIntegrationRequest,
    admin: User = Depends(get_admin_user)
):
    """
    Tests connection to Radarr, Sonarr, SABnzbd, Fanart.tv, or TMDb and returns status.
    """
    if service_name == "radarr":
        client = RadarrClient(req.api_url, req.api_key, http_client=SHARED_HTTP_CLIENT)
        healthy = await client.get_status()
        profiles = await client.get_profiles() if healthy else []
        folders = await client.get_root_folders() if healthy else []
        return {
            "healthy": healthy,
            "service": "radarr",
            "profiles": [{"id": p.get("id"), "name": p.get("name")} for p in profiles],
            "root_folders": [{"id": f.get("id"), "path": f.get("path")} for f in folders]
        }
    elif service_name == "sonarr":
        client = SonarrClient(req.api_url, req.api_key, http_client=SHARED_HTTP_CLIENT)
        healthy = await client.get_status()
        profiles = await client.get_profiles() if healthy else []
        folders = await client.get_root_folders() if healthy else []
        return {
            "healthy": healthy,
            "service": "sonarr",
            "profiles": [{"id": p.get("id"), "name": p.get("name")} for p in profiles],
            "root_folders": [{"id": f.get("id"), "path": f.get("path")} for f in folders]
        }
    elif service_name == "sabnzbd":
        client = SABnzbdClient(req.api_url, req.api_key, http_client=SHARED_HTTP_CLIENT)
        healthy = await client.get_status()
        return {"healthy": healthy, "service": "sabnzbd"}
    elif service_name == "syncthing":
        client = SyncthingClient(req.api_url, req.api_key, http_client=SHARED_HTTP_CLIENT)
        healthy = await client.get_status()
        return {"healthy": healthy, "service": "syncthing"}
    elif service_name == "fanart":
        client = FanartClient(req.api_url or "https://webservice.fanart.tv/v3", req.api_key, http_client=SHARED_HTTP_CLIENT)
        healthy = await client.get_status()
        return {"healthy": healthy, "service": "fanart"}
    elif service_name == "tmdb":
        client = TMDbClient(req.api_url or "https://api.themoviedb.org/3", req.api_key, http_client=SHARED_HTTP_CLIENT)
        healthy = await client.get_status()
        return {"healthy": healthy, "service": "tmdb"}
    elif service_name == "email":
        from media_manager.web.services.email import parse_smtp_config, smtp_connect, smtp_login

        smtp_cfg = parse_smtp_config(req.api_url)
        if not smtp_cfg:
            return {"healthy": False, "service": "email", "error": "Invalid configuration format. Expected 'host:port:sender:use_tls'"}
        try:
            def connect_smtp():
                server = smtp_connect(smtp_cfg, timeout=5)
                sent = not req.api_key or smtp_login(server, smtp_cfg, req.api_key)
                server.quit()
                return sent

            loop = asyncio.get_event_loop()
            healthy = await loop.run_in_executor(None, connect_smtp)
            if not healthy:
                return {"healthy": False, "service": "email",
                        "error": "Enable TLS: the password is not sent over an unencrypted connection"}
            return {"healthy": healthy, "service": "email"}
        except Exception:
            logger.warning("SMTP connection test failed", exc_info=True)
            return {"healthy": False, "service": "email", "error": "SMTP connection failed"}
    else:
        raise HTTPException(status_code=400, detail="Invalid service")

class DirectoryCreate(BaseModel):
    path: str

@router.get("/directories")
async def list_monitored_directories(
    db: AsyncSession = Depends(get_async_db),
    user: User = Depends(get_admin_user)
):
    import shutil
    def get_disk_space(path: str):
        try:
            total, used, free = shutil.disk_usage(path)
            free_pct = (free / total) * 100 if total > 0 else 0
            return {
                "total": total,
                "used": used,
                "free": free,
                "free_percent": round(free_pct, 1),
                "error": None
            }
        except Exception as e:
            return {
                "total": 0,
                "used": 0,
                "free": 0,
                "free_percent": 0,
                "error": str(e)
            }

    result = await db.execute(select(MonitoredDirectory))
    dirs = result.scalars().all()
    if not dirs:
        from media_manager.config import MEDIA_DIRECTORIES
        dirs = []
        for d_path in MEDIA_DIRECTORIES:
            new_dir = MonitoredDirectory(path=d_path)
            db.add(new_dir)
            dirs.append(new_dir)
        try:
            await db.commit()
            result = await db.execute(select(MonitoredDirectory))
            dirs = result.scalars().all()
        except Exception:
            await db.rollback()
            spaces = await asyncio.gather(*[asyncio.to_thread(get_disk_space, d) for d in MEDIA_DIRECTORIES])
            return [{"id": "default", "path": d, "disk_space": s} for d, s in zip(MEDIA_DIRECTORIES, spaces)]

    spaces = await asyncio.gather(*[asyncio.to_thread(get_disk_space, d.path) for d in dirs])
    return [{"id": d.id, "path": d.path, "disk_space": s} for d, s in zip(dirs, spaces)]

@router.post("/directories")
async def add_monitored_directory(
    payload: DirectoryCreate,
    db: AsyncSession = Depends(get_async_db),
    admin: User = Depends(get_admin_user)
):
    path = payload.path.strip()
    if not path:
        raise HTTPException(status_code=400, detail="Path cannot be empty.")
    
    result = await db.execute(select(MonitoredDirectory).where(MonitoredDirectory.path == path))
    if result.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Directory is already monitored.")
    
    new_dir = MonitoredDirectory(path=path)
    db.add(new_dir)
    await db.commit()
    return {"success": True, "id": new_dir.id, "path": new_dir.path}

@router.delete("/directories/{dir_id}")
async def delete_monitored_directory(
    dir_id: str,
    db: AsyncSession = Depends(get_async_db),
    admin: User = Depends(get_admin_user)
):
    result = await db.execute(select(MonitoredDirectory).where(MonitoredDirectory.id == dir_id))
    directory = result.scalar_one_or_none()
    if not directory:
        # Check if dir_id is a default config path to allow deleting it by saving it to DB minus this path? 
        # Actually standard SQLite delete is fine.
        raise HTTPException(status_code=404, detail="Monitored directory not found.")
    
    await db.delete(directory)
    await db.commit()
    return {"success": True, "message": "Directory removed from monitor list."}


# Route handlers and helpers live in per-feature modules (pure move, same router).
# Re-exported here so `integrations.X` imports and mock.patch targets keep working.
# Import order fixes the route registration order. Each module reaches shared
# state and patchable names through `_core.<name>` at call time.
from media_manager.web.api.integrations_search_add import (  # noqa: E402,F401
    AddMediaRequest,
    search_media_local_and_remote,
    _resolve_add_defaults,
    _resolve_language_profile_id,
    _add_movie_via_radarr,
    _add_series_via_sonarr,
    add_media_to_arr,
    SearchTriggerRequest,
    trigger_media_search,
    AddByTmdbRequest,
    AddTvByTmdbRequest,
    add_movie_by_tmdb_id,
    add_tv_show_by_tmdb_id,
    get_add_options,
)
from media_manager.web.api.integrations_tmdb_helpers import (  # noqa: E402,F401
    _get_radarr_tmdb_ids,
    _get_sonarr_tvdb_ids,
    _EMPTY_CAST_TRAILER,
    _limit_discover_results,
    _bounded_id_fetches,
    _get_cast_and_trailer,
    _cached_id_batch,
    _get_release_info_batch,
    _get_tv_external_ids_batch,
    _get_tv_watch_providers_batch,
    _get_movie_watch_providers_batch,
    _get_tv_networks_batch,
    _safe_json_loads,
    _populate_media_details,
    _match_streaming_service,
)
from media_manager.web.api.integrations_upcoming import (  # noqa: E402,F401
    UPCOMING_MOVIES_MIN_POPULARITY,
    _parse_explicit_date_range,
    _resolve_upcoming_date_range,
    _cached_discover,
    _get_cached_discover_results,
    _get_cached_discover_tv_results,
    get_upcoming_movies,
    get_upcoming_tv,
)
from media_manager.web.api.integrations_downloads import (  # noqa: E402,F401
    get_syncthing_downloads,
    get_syncthing_history,
    get_sabnzbd_queue,
    _parse_arr_date,
    _normalize_arr_history,
    get_sabnzbd_history,
    _attach_missing_tv_tmdb_ids,
    get_combined_calendar,
    get_download_queue,
    QueueActionRequest,
    act_on_download_queue,
    get_watcher_status,
)
from media_manager.web.api.integrations_requests import (  # noqa: E402,F401
    _get_request_user_mappings,
    redact_requesters,
    get_my_requests,
)
from media_manager.web.api.integrations_discover import (  # noqa: E402,F401
    get_trending_media,
    get_media_detail_full,
    _none_async,
    _build_collection_summary,
)
from media_manager.web.api.integrations_artwork import (  # noqa: E402,F401
    CACHE_DIR,
    IN_MEMORY_THUMB_CACHE,
    _read_file_bytes,
    _resize_and_cache_thumbnail,
    ALLOWED_IMGPROXY_HOSTS,
    _allowed_media_roots,
    _resolved_allowed_image_path,
    _is_allowed_remote_image_url,
    image_proxy_cache,
    serve_local_art,
    _build_title_candidates,
    get_media_artwork,
    get_media_metadata,
    _get_media_metadata_impl,
    get_tv_episode_metadata,
)
