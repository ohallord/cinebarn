"""
Switchable portal modules.

Core features (library, search/add, requests, users/auth, calendar/trending, disk
space, SMTP, logs, metadata sync, request notify, log retention) are always on. The
optional modules below can be turned off so a portal-only install does not carry them.

Resolution order, highest first:
  1. env MM_DISABLED_FEATURES=transcode,cleanup  (forces off; the admin cannot override it)
  2. the admin-editable setting (IntegrationConfig row "feature_flags", JSON in extra_json)
  3. default: on

A disabled module's routes answer 404 (require_feature) and its background loops do
nothing on their next tick, so toggling in the UI needs no restart.
"""
import json
import logging
import os
import time
from typing import Dict, List, Optional, Set

from fastapi import HTTPException
from sqlalchemy import select

logger = logging.getLogger(__name__)

FEATURES_SERVICE = "feature_flags"
ENV_VAR = "MM_DISABLED_FEATURES"

# key -> label, description, soft dependencies (documented only; never auto-enabled)
KEYS: Dict[str, Dict[str, object]] = {
    "transcode": {
        "label": "H.265 migration",
        "description": "H.265 queue API, worker endpoints, the H.265 page, the transcode scheduler and its notifications.",
        "depends": [],
    },
    "cleanup": {
        "label": "Cleanup",
        "description": "Cleanup wizard, duplicate ranking and deletion, empty-file redownload.",
        "depends": ["playback"],  # suggestions use play counts when available; they degrade without them
    },
    "playback": {
        "label": "Playback sync",
        "description": "Plex/Emby/Jellyfin play-count sync, its scheduler, and the Playback page.",
        "depends": [],
    },
    "downloads": {
        "label": "Downloads",
        "description": "Download queue page, SABnzbd/Syncthing views and the download-stack health alerts.",
        "depends": [],
    },
}

_CACHE_TTL_SECONDS = 5.0
_cache: Optional[tuple] = None  # (monotonic time, stored map)


def env_disabled() -> Set[str]:
    """Known keys listed in MM_DISABLED_FEATURES. Unknown names are ignored with a warning."""
    names = {n.strip().lower() for n in os.getenv(ENV_VAR, "").split(",") if n.strip()}
    unknown = names - set(KEYS)
    if unknown:
        logger.warning("%s names unknown feature(s): %s", ENV_VAR, ", ".join(sorted(unknown)))
    return names & set(KEYS)


def invalidate_cache() -> None:
    global _cache
    _cache = None


def _normalize(raw) -> Dict[str, bool]:
    raw = raw if isinstance(raw, dict) else {}
    return {k: raw[k] for k in KEYS if isinstance(raw.get(k), bool)}


async def _load_row(db):
    from media_manager.models import IntegrationConfig
    res = await db.execute(select(IntegrationConfig).where(IntegrationConfig.service_name == FEATURES_SERVICE))
    return res.scalar_one_or_none()


async def get_stored(db) -> Dict[str, bool]:
    cfg = await _load_row(db)
    extra = getattr(cfg, "extra_json", None) if cfg else None
    if isinstance(extra, str) and extra:
        try:
            return _normalize(json.loads(extra))
        except ValueError:
            logger.warning("feature_flags extra_json is not valid JSON; using defaults")
    return {}


async def save_features(db, updates: Dict[str, bool]) -> Dict[str, bool]:
    """Merge `updates` (known keys, bool values) into the stored setting and commit."""
    from media_manager.models import IntegrationConfig
    merged = await get_stored(db)
    merged.update(_normalize(updates))
    cfg = await _load_row(db)
    if cfg is None:
        cfg = IntegrationConfig(service_name=FEATURES_SERVICE, api_url="", api_key_encrypted="",
                                enabled=True, status="HEALTHY")
        db.add(cfg)
    cfg.extra_json = json.dumps(merged)
    await db.commit()
    invalidate_cache()
    return merged


async def _stored_cached(fresh: bool) -> Dict[str, bool]:
    global _cache
    now = time.monotonic()
    if not fresh and _cache is not None and now - _cache[0] < _CACHE_TTL_SECONDS:
        return _cache[1]
    from media_manager.database import AsyncSessionLocal
    try:
        async with AsyncSessionLocal() as db:
            stored = await get_stored(db)
    except Exception as e:  # an unreadable setting must not take the portal down: defaults apply
        logger.warning("Could not read feature flags (%s); using defaults", e)
        stored = {}
    _cache = (now, stored)
    return stored


def resolve(stored: Dict[str, bool]) -> Dict[str, bool]:
    forced = env_disabled()
    return {k: (k not in forced and stored.get(k, True)) for k in KEYS}


async def effective(db=None, fresh: bool = False) -> Dict[str, bool]:
    """The effective key -> enabled map (env > setting > default on)."""
    stored = await get_stored(db) if db is not None else await _stored_cached(fresh)
    return resolve(stored)


async def is_enabled(key: str, fresh: bool = False) -> bool:
    if key in env_disabled():
        return False
    return (await effective(fresh=fresh))[key]


def require_feature(key: str):
    """Router/route dependency: 404 when the module is switched off."""
    if key not in KEYS:
        raise ValueError(f"unknown feature {key!r}")

    async def _require_feature() -> None:
        if not await is_enabled(key):
            raise HTTPException(status_code=404, detail="Not found")

    _require_feature.__name__ = f"require_feature_{key}"
    return _require_feature


def forced_off() -> List[str]:
    return sorted(env_disabled())
