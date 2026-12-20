"""Feature flags: effective map for every signed-in user, admin-only update."""
from typing import Dict

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, StrictBool
from sqlalchemy.ext.asyncio import AsyncSession

from media_manager import features
from media_manager.database import get_async_db
from media_manager.models import User
from media_manager.web.api.auth import get_admin_user, get_current_active_user
from media_manager.web.api.setup_status import integration_connected

router = APIRouter(tags=["features"])


class UpdateFeaturesRequest(BaseModel):
    features: Dict[str, StrictBool]


async def _payload(db: AsyncSession) -> dict:
    return {
        "features": await features.effective(db),
        "forced_off": features.forced_off(),
        "catalog": features.KEYS,
        "tmdb_configured": await integration_connected(db, "tmdb"),
    }


@router.get("/api/v1/features")
async def get_features(
    user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_async_db),
):
    return await _payload(db)


@router.put("/api/v1/admin/features")
async def update_features(
    req: UpdateFeaturesRequest,
    admin: User = Depends(get_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Admin only. Unknown keys are 400; keys forced off by MM_DISABLED_FEATURES are 409."""
    unknown = sorted(set(req.features) - set(features.KEYS))
    if unknown:
        raise HTTPException(status_code=400, detail=f"Unknown feature(s): {', '.join(unknown)}")
    forced = sorted(set(req.features) & set(features.forced_off()))
    if forced:
        raise HTTPException(
            status_code=409,
            detail=f"Forced off by {features.ENV_VAR}: {', '.join(forced)}")
    await features.save_features(db, req.features)
    return await _payload(db)
