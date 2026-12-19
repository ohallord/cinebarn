"""
Request policy: default permissions for new users and request quotas.

Stored as JSON in IntegrationConfig.extra_json under service_name
"request_policy" (the repo's existing generic-settings pattern), so there is
no new table. Absent row = defaults = no behaviour change.
"""
import json
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from media_manager import permissions as perm
from media_manager.models import IntegrationConfig, Request

logger = logging.getLogger(__name__)

POLICY_SERVICE = "request_policy"
DEFAULTS: Dict[str, int] = {
    "default_permissions": perm.DEFAULT_NEW_USER,
    "quota_movie_limit": 0,  # 0 = unlimited
    "quota_tv_limit": 0,
    "quota_days": 0,  # 0 = count all time
}


def _clean_int(value: Any, default: int, lo: int = 0, hi: int = 1_000_000) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return min(max(value, lo), hi)


def normalize(raw: Optional[dict]) -> Dict[str, int]:
    raw = raw if isinstance(raw, dict) else {}
    out = dict(DEFAULTS)
    out["default_permissions"] = _clean_int(
        raw.get("default_permissions"), DEFAULTS["default_permissions"], 0, perm.ALL) & ~perm.ADMIN
    for key in ("quota_movie_limit", "quota_tv_limit", "quota_days"):
        out[key] = _clean_int(raw.get(key), DEFAULTS[key])
    return out


async def get_policy(db: AsyncSession) -> Dict[str, int]:
    res = await db.execute(select(IntegrationConfig).where(IntegrationConfig.service_name == POLICY_SERVICE))
    cfg = res.scalar_one_or_none()
    raw = None
    extra = getattr(cfg, "extra_json", None) if cfg else None
    if isinstance(extra, str) and extra:
        try:
            raw = json.loads(extra)
        except ValueError:
            logger.warning("request_policy extra_json is not valid JSON; using defaults")
    return normalize(raw)


async def save_policy(db: AsyncSession, updates: Dict[str, int]) -> Dict[str, int]:
    """Merge `updates` into the stored policy and commit. Caller has authorised the change."""
    current = await get_policy(db)
    current.update(updates)
    clean = normalize(current)
    res = await db.execute(select(IntegrationConfig).where(IntegrationConfig.service_name == POLICY_SERVICE))
    cfg = res.scalar_one_or_none()
    if cfg is None:
        cfg = IntegrationConfig(service_name=POLICY_SERVICE, api_url="", api_key_encrypted="",
                                enabled=True, status="HEALTHY")
        db.add(cfg)
    cfg.extra_json = json.dumps(clean)
    await db.commit()
    return clean


def quota_limit_for(user: Any, media_type: str, policy: Dict[str, int]) -> int:
    """Per-user override wins (including 0 = unlimited), else the global limit."""
    attr = "quota_movie" if media_type == "movie" else "quota_tv"
    override = user.get(attr) if isinstance(user, dict) else getattr(user, attr, None)
    if isinstance(override, int) and not isinstance(override, bool) and override >= 0:
        return override
    return policy["quota_movie_limit" if media_type == "movie" else "quota_tv_limit"]


async def enforce_quota(db: AsyncSession, user: Any, media_type: str, inserted: bool = False) -> None:
    """
    Raise 429 when the user has used up their quota for `media_type`. Admins and
    MANAGE_REQUESTS holders are exempt. Counts the user's requests of any status
    except declined inside the rolling window (quota_days; 0 = all time).
    `inserted=True` is the post-insert re-check: the user's new row is already counted,
    so only strictly more than the limit is over.
    """
    if perm.has_permission(user, perm.MANAGE_REQUESTS):
        return
    policy = await get_policy(db)
    limit = quota_limit_for(user, media_type, policy)
    if limit <= 0:
        return
    user_id = user.get("id") if isinstance(user, dict) else getattr(user, "id", None)
    if not user_id:
        return
    stmt = select(func.count()).select_from(Request).where(
        Request.user_id == user_id, Request.media_type == media_type, Request.status != "declined")
    days = policy["quota_days"]
    if days > 0:
        stmt = stmt.where(Request.requested_at >= datetime.utcnow() - timedelta(days=days))
    used = (await db.execute(stmt)).scalar_one()
    if used > limit if inserted else used >= limit:
        window = f" in the last {days} day(s)" if days > 0 else ""
        kind = "movie" if media_type == "movie" else "TV"
        raise HTTPException(
            status_code=429,
            detail=f"Request limit reached: {used} of {limit} {kind} request(s){window}.")
