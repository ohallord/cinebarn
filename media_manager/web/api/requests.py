"""Request approval queue: list, approve (replays the stored add) and decline."""
import json
import logging
from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from media_manager import permissions as perm
from media_manager.database import get_async_db
from media_manager.models import Request, User
from media_manager.web.api import integrations as _core  # noqa: F401  (loads the integrations modules)
from media_manager.web.api import integrations_search_add as sa
from media_manager.web.api.auth import require_permission
from media_manager.web.services.email import send_email_notification

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/requests", tags=["requests"])

STATUSES = ("pending", "approving", "approved", "declined", "available")
# An approval whose worker died mid-flight can be claimed again after this long.
APPROVING_STALE_MINUTES = 10


class DeclineRequest(BaseModel):
    reason: Optional[str] = Field(default=None, max_length=500)


def _details(r: Request) -> dict:
    """What approving would add: folder, profile and options, from the stored (server-validated) payload."""
    try:
        payload = json.loads(r.payload_json or "")
    except ValueError:
        return {}
    display = payload.get("display") if isinstance(payload, dict) else None
    return display if isinstance(display, dict) else {}


def _row_dict(r: Request, username: Optional[str]) -> dict:
    return {
        "details": _details(r),
        "id": r.id,
        "username": username,
        "media_type": r.media_type,
        "title": r.title,
        "year": r.year,
        "tmdb_id": r.tmdb_id,
        "tvdb_id": r.tvdb_id,
        "status": r.status,
        "requested_at": r.requested_at.isoformat() + "Z" if r.requested_at else None,
        "decided_by": r.decided_by,
        "decided_at": r.decided_at.isoformat() + "Z" if r.decided_at else None,
        "decline_reason": r.decline_reason,
        "arr_id": r.arr_id,
    }


@router.get("")
async def list_requests(
    status: Optional[str] = Query(None),
    limit: int = Query(200, ge=1, le=1000),
    user: User = Depends(require_permission(perm.MANAGE_REQUESTS)),
    db: AsyncSession = Depends(get_async_db),
):
    if status is not None and status not in STATUSES:
        raise HTTPException(status_code=400, detail=f"status must be one of {', '.join(STATUSES)}")
    stmt = select(Request, User.username).join(User, User.id == Request.user_id)
    if status:
        stmt = stmt.where(Request.status == status)
    res = await db.execute(stmt.order_by(Request.requested_at.desc()).limit(limit))
    return {"requests": [_row_dict(r, uname) for r, uname in res.all()]}


async def _load_row(db: AsyncSession, request_id: int, allowed=("pending",)):
    res = await db.execute(select(Request).where(Request.id == request_id))
    row = res.scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Request not found")
    if row.status not in allowed:
        raise HTTPException(status_code=409, detail=f"Request is already {row.status}")
    owner = (await db.execute(select(User).where(User.id == row.user_id))).scalar_one_or_none()
    if owner is None:
        raise HTTPException(status_code=404, detail="Requesting user no longer exists")
    return row, owner


async def _claim(db: AsyncSession, row: Request, admin, new_status: str, reason: Optional[str] = None,
                 allow_stale_approving: bool = False) -> None:
    """
    Atomic conditional UPDATE pending -> `new_status`, COMMITTED at once so no write lock is
    held afterwards. Two admins deciding at once: only one UPDATE matches, the other gets
    409. With allow_stale_approving, an 'approving' claim older than APPROVING_STALE_MINUTES
    (a crashed approval) can be taken over.
    """
    now = datetime.utcnow()
    cond = Request.status == "pending"
    if allow_stale_approving:
        cond = cond | ((Request.status == "approving")
                       & (Request.decided_at < now - timedelta(minutes=APPROVING_STALE_MINUTES)))
    res = await db.execute(
        update(Request).where(Request.id == row.id, cond)
        .values(status=new_status, decided_by=getattr(admin, "id", None), decided_at=now, decline_reason=reason))
    if res.rowcount != 1:
        await db.rollback()
        raise HTTPException(status_code=409, detail="Request is no longer pending")
    await db.commit()


async def _release(db: AsyncSession, row: Request) -> None:
    """Return a failed approval to the queue (guarded: only if still 'approving')."""
    row_id = row.id  # read before rollback expires the instance (lazy loads cannot run in async)
    await db.rollback()
    await db.execute(update(Request).where(Request.id == row_id, Request.status == "approving")
                     .values(status="pending", decided_by=None, decided_at=None))
    await db.commit()


async def _email_requester(owner: User, subject: str, body: str) -> None:
    """Best-effort: honours the email integration's enabled flag and the user's opt-out."""
    if not (owner.email and owner.is_active and getattr(owner, "notify_on_available", True)):
        return
    try:
        await send_email_notification(owner.email, subject, body)
    except Exception as e:
        logger.warning(f"[REQUESTS] Could not email {owner.username} about a request decision: {e}")


async def _replay(row: Request, owner: User, db: AsyncSession) -> dict:
    try:
        payload = json.loads(row.payload_json or "")
        endpoint = payload.pop("endpoint")
        payload.pop("display", None)
    except (ValueError, KeyError, AttributeError):
        raise HTTPException(status_code=422, detail="Request has no stored data to replay; decline it instead.")
    if endpoint == "add":
        return await sa._execute_add_media(sa.AddMediaRequest(**payload), owner, db, request_row_id=row.id)
    if endpoint == "add-by-tmdb":
        return await sa._execute_add_movie_by_tmdb(sa.AddByTmdbRequest(**payload), owner, db, request_row_id=row.id)
    if endpoint == "add-tv-by-tmdb":
        return await sa._execute_add_tv_by_tmdb(sa.AddTvByTmdbRequest(**payload), owner, db, request_row_id=row.id)
    raise HTTPException(status_code=422, detail="Unknown stored request type")


@router.post("/{request_id}/approve")
async def approve_request(
    request_id: int,
    admin: User = Depends(require_permission(perm.MANAGE_REQUESTS)),
    db: AsyncSession = Depends(get_async_db),
):
    row, owner = await _load_row(db, request_id, allowed=("pending", "approving"))
    if not owner.is_active or not perm.has_permission(owner, perm.ADD):
        raise HTTPException(status_code=409, detail="The requester is disabled or can no longer add titles; decline it instead.")
    # 1) claim + commit (releases the DB write lock); 2) talk to Radarr/Sonarr with no
    # write transaction open; 3) record the outcome, or return the request to the queue.
    await _claim(db, row, admin, "approving", allow_stale_approving=True)
    service = "Radarr" if row.media_type == "movie" else "Sonarr"
    try:
        res = await _replay(row, owner, db)
    except Exception:
        await _release(db, row)
        raise
    if not sa._add_succeeded(res, service):
        await _release(db, row)
        raise HTTPException(status_code=502, detail=f"{service} did not accept the request: {res.get('error', 'unknown error')}")
    arr_id = sa._arr_id(res)
    values = {"status": "approved"}
    if arr_id:
        values["arr_id"] = arr_id
    await db.execute(update(Request).where(Request.id == row.id, Request.status.in_(("approving", "approved")))
                     .values(**values))
    await db.commit()
    await db.refresh(row)
    await _email_requester(
        owner, f"Your request for {row.title} was approved",
        f"Hi {owner.first_name or owner.username},\n\nYour request for \"{row.title}\" was approved and has been added.\n")
    return {"success": True, "status": "approved", "request": _row_dict(row, owner.username)}


@router.post("/{request_id}/decline")
async def decline_request(
    request_id: int,
    req: Optional[DeclineRequest] = None,
    admin: User = Depends(require_permission(perm.MANAGE_REQUESTS)),
    db: AsyncSession = Depends(get_async_db),
):
    row, owner = await _load_row(db, request_id)
    reason = (req.reason.strip() if req and req.reason else None) or None
    await _claim(db, row, admin, "declined", reason)
    await db.refresh(row)
    body = f"Hi {owner.first_name or owner.username},\n\nYour request for \"{row.title}\" was declined."
    if reason:
        body += f"\nReason: {reason}"
    await _email_requester(owner, f"Your request for {row.title} was declined", body + "\n")
    return {"success": True, "status": "declined", "request": _row_dict(row, owner.username)}
