"""First-run checklist data: what an admin has and has not set up yet.

Computed from local tables only (no external service is called).
"""
from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from media_manager.database import get_async_db
from media_manager.heartbeat import WATCHER_SERVICE
from media_manager.models import IntegrationConfig, MonitoredDirectory, ServiceHeartbeat, User
from media_manager.web.api.auth import get_admin_user
from media_manager.web.services.request_policy import POLICY_SERVICE

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])


def _connected(cfg) -> bool:
    return bool(cfg and cfg.enabled and (cfg.api_key_encrypted or "").strip())


async def integration_connected(db: AsyncSession, service_name: str) -> bool:
    res = await db.execute(select(IntegrationConfig).where(IntegrationConfig.service_name == service_name))
    return _connected(res.scalar_one_or_none())


@router.get("/setup-status")
async def get_setup_status(
    admin: User = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    radarr = await integration_connected(db, "radarr")
    sonarr = await integration_connected(db, "sonarr")
    tmdb = await integration_connected(db, "tmdb")
    sabnzbd = await integration_connected(db, "sabnzbd")
    library_paths = (await db.execute(select(func.count(MonitoredDirectory.id)))).scalar() or 0
    users = (await db.execute(select(func.count(User.id)))).scalar() or 0
    # The request policy row only exists once an admin has saved the policy.
    pol = await db.execute(select(IntegrationConfig.id).where(IntegrationConfig.service_name == POLICY_SERVICE))
    request_policy = pol.first() is not None
    beat = await db.execute(select(ServiceHeartbeat.service).where(ServiceHeartbeat.service == WATCHER_SERVICE))
    return {
        "radarr": radarr,
        "sonarr": sonarr,
        "tmdb": tmdb,
        "sabnzbd": sabnzbd,
        "library_paths": library_paths,
        "users": users,
        "request_policy": request_policy,
        "watcher_seen": beat.first() is not None,
        # "Create a user" counts once someone besides the first admin exists.
        "complete": bool(radarr and sonarr and library_paths > 0 and users > 1 and request_policy),
    }
