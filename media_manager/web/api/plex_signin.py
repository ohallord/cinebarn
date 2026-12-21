"""Sign in with Plex (PIN flow) and link/unlink a Plex account.

POST /auth/plex/pin and GET /auth/plex/pin/{id} need no session (they are how you get one) and
are rate limited per IP. The user's Plex token is used once inside the poll and dropped; it is
never stored, logged or returned. See web/services/plex_signin.py for the account rules.
"""
import logging
import time
from datetime import datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from media_manager.database import get_async_db
from media_manager.integrations.plextv import PlexPinExpired, PlexTvError
from media_manager.models import User
from media_manager.web.api import auth as auth_module
from media_manager.web.api.auth import (
    cookie_secure, get_current_active_user, get_current_user_optional, issue_session, revoke_sessions,
)
from media_manager.web.services import plex_signin as svc, totp
from media_manager.web.services.auth import verify_password
from media_manager.web.services.rate_limit import SlidingWindowLimiter, enforce

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])
logger = logging.getLogger(__name__)

# Per process (per pod), like the other sign-in limiters. A poll every 2 s is 30 a minute.
_pin_start_ip_limiter = SlidingWindowLimiter(20, 600)
_pin_poll_ip_limiter = SlidingWindowLimiter(120, 60)
_pin_poll_pin_limiter = SlidingWindowLimiter(60, 60)
_unlink_user_limiter = SlidingWindowLimiter(5, 60)
_link_user_limiter = SlidingWindowLimiter(5, 60)


def reset_limiters() -> None:
    for lim in (_pin_start_ip_limiter, _pin_poll_ip_limiter, _pin_poll_pin_limiter, _unlink_user_limiter, _link_user_limiter):
        lim.reset()


def _ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _clear_pin_cookie(response: Response) -> None:
    response.delete_cookie(svc.COOKIE, path=svc.COOKIE_PATH)


@router.get("/providers")
async def providers(db: AsyncSession = Depends(get_async_db)):
    """What the sign-in card may offer. Reveals only which sign-in buttons should show."""
    from media_manager.web.services import media_signin
    from media_manager.web.services import oidc_signin
    oidc_on = await oidc_signin.signin_enabled(db)
    return {"plex": await svc.signin_enabled(db),
            **{p: await media_signin.signin_enabled(db, p) for p in media_signin.PROVIDERS},
            "oidc": oidc_on, "oidc_name": (await oidc_signin.display_name(db)) if oidc_on else ""}


class PinRequest(BaseModel):
    purpose: Literal["login", "link"] = "login"
    # Linking needs the current portal password (checked when the PIN is started).
    password: Optional[str] = Field(default=None, max_length=512)


@router.post("/plex/pin")
async def plex_pin_start(req: Optional[PinRequest], request: Request, response: Response,
                         user: Optional[User] = Depends(get_current_user_optional),
                         db: AsyncSession = Depends(get_async_db)):
    enforce(_pin_start_ip_limiter, _ip(request))
    req = req or PinRequest()
    if not await svc.signin_enabled(db):
        raise HTTPException(status_code=404, detail="Plex sign-in is not available.")
    if req.purpose == "link" and user is None:
        raise HTTPException(status_code=401, detail="Sign in first to link a Plex account.")
    if req.purpose == "link":
        enforce(_link_user_limiter, user.id)
        if not user.password_hash:
            raise HTTPException(status_code=409, detail="This account has no password, so it cannot link a new account.")
        if not req.password or not verify_password(user.password_hash, req.password):
            raise HTTPException(status_code=400, detail="Password is incorrect.")
    tv = svc.tv_client()
    try:
        pin = await tv.create_pin()
    except PlexTvError:
        raise HTTPException(status_code=503, detail="plex.tv is not reachable. Try again in a moment.")
    response.set_cookie(
        key=svc.COOKIE, value=svc.make_pin_cookie(pin["id"], pin["code"], req.purpose, user.id if req.purpose == "link" else None),
        max_age=svc.PIN_TTL_SECONDS, httponly=True, samesite="lax", secure=cookie_secure(request),
        path=svc.COOKIE_PATH,
    )
    return {"pin_id": pin["id"], "auth_url": tv.auth_url(pin["code"]), "expires_in": svc.PIN_TTL_SECONDS}


def _success_body(user: User) -> dict:
    return {
        "status": "success",
        "user": {"id": user.id, "username": user.username, "role": user.role,
                 "must_change_password": user.must_change_password},
        "auth_provider": user.auth_provider,
    }


async def _identify(db: AsyncSession, token: str) -> dict:
    """The Plex account behind `token`, after checking it can reach the configured server.
    502 for plex.tv trouble, 403 when the account has no access."""
    tv = svc.tv_client()
    try:
        account = await tv.get_account(token)
        servers = await tv.get_server_ids(token)
    except PlexTvError:
        raise HTTPException(status_code=503, detail="plex.tv is not reachable. Try again in a moment.")
    if not account["id"]:
        raise HTTPException(status_code=502, detail="Plex did not return an account id.")
    machine = await svc.server_machine_id(db)
    if not machine:
        raise HTTPException(status_code=503, detail="The Plex server is not reachable.")
    if machine not in servers:
        raise HTTPException(status_code=403, detail="That Plex account does not have access to this server.")
    return account


@router.get("/plex/pin/{pin_id}")
async def plex_pin_poll(pin_id: int, request: Request, response: Response,
                        user: Optional[User] = Depends(get_current_user_optional),
                        db: AsyncSession = Depends(get_async_db)):
    enforce(_pin_poll_ip_limiter, _ip(request))
    enforce(_pin_poll_pin_limiter, str(pin_id))
    cookie = svc.read_pin_cookie(request.cookies.get(svc.COOKIE))
    if cookie is None or cookie[0] != pin_id:
        raise HTTPException(status_code=400, detail="Start the Plex sign-in again.")
    _pid, code, purpose, owner_id = cookie
    if not await svc.signin_enabled(db):
        raise HTTPException(status_code=404, detail="Plex sign-in is not available.")
    if purpose == "link" and (user is None or user.id != owner_id):
        raise HTTPException(status_code=403, detail="This Plex link was started by a different session.")

    tv = svc.tv_client()
    try:
        token = await tv.get_pin_token(pin_id, code)
    except PlexPinExpired:
        _clear_pin_cookie(response)
        raise HTTPException(status_code=410, detail="The Plex sign-in expired. Try again.")
    except PlexTvError:
        raise HTTPException(status_code=503, detail="plex.tv is not reachable. Try again in a moment.")
    if token is None:
        return {"status": "pending"}

    # One use: the cookie goes first, so a second poll cannot repeat this.
    _clear_pin_cookie(response)
    try:
        account = await _identify(db, token)
    finally:
        await tv.delete_pin(pin_id)
        token = None  # never kept past this request
    external_id = account["id"]

    if purpose == "link":
        return await _link(db, user, external_id)
    return await _login(request, response, db, external_id, account)


async def _link(db: AsyncSession, user: User, external_id: str) -> dict:
    if user.auth_provider and user.auth_provider != svc.PROVIDER:
        raise HTTPException(status_code=409, detail="This account is linked to another provider.")
    if user.external_id and user.external_id != external_id:
        raise HTTPException(status_code=409, detail="Unlink the current Plex account first.")
    other = await svc.find_linked_user(db, external_id)
    if other is not None and other.id != user.id:
        raise HTTPException(status_code=409, detail="That Plex account is already linked to another user.")
    user.auth_provider = svc.PROVIDER
    user.external_id = external_id
    try:
        await db.commit()
    except Exception:
        await db.rollback()
        raise HTTPException(status_code=409, detail="That Plex account is already linked to another user.")
    logger.info("[PLEX_LINK] user %s linked a Plex account", user.username)
    return {"status": "linked", "auth_provider": svc.PROVIDER}


async def _login(request: Request, response: Response, db: AsyncSession, external_id: str, account: dict) -> dict:
    user = await svc.find_linked_user(db, external_id)
    if user is None:
        if (await totp.get_policy(db))["plex_signin_mode"] != "auto_create":
            raise HTTPException(status_code=403, detail="No portal account is linked to this Plex account. Ask an admin, "
                                                        "or sign in with your password and link it under Account > Security.")
        user = await svc.create_requester(db, external_id, account["username"], account["email"])
    if not user.is_active:
        raise HTTPException(status_code=403, detail="Account is disabled")

    # Same second factor as a password sign-in, whatever the external setting says.
    challenge = await auth_module.second_factor_challenge(db, user)
    if challenge is not None:
        return challenge
    if (await totp.get_policy(db))["require_totp_for_external"]:
        # Only reached by users with no second factor at all: the setting refuses them.
        raise HTTPException(status_code=403, detail="Your administrator requires an authenticator app for Plex "
                                                    "sign-in. Sign in with your password and set one up first.")

    user.last_login_at = datetime.utcnow()
    await db.commit()
    body = _success_body(user)
    body["access_token"] = issue_session(user, request, response)
    body["totp_enrol_required"] = await totp.enrol_required(db, user)
    logger.info("[PLEX_SIGNIN] %s signed in with Plex", user.username)
    return body


class UnlinkRequest(BaseModel):
    password: str


@router.delete("/plex/link")
async def plex_unlink(req: UnlinkRequest, request: Request, response: Response,
                      user: User = Depends(get_current_active_user), db: AsyncSession = Depends(get_async_db)):
    """Needs the account password, so a hijacked session cannot quietly cut the link or swap it.
    Refused for an account with no password (it would lock the person out)."""
    enforce(_unlink_user_limiter, user.id)
    if user.auth_provider != svc.PROVIDER:
        raise HTTPException(status_code=404, detail="No Plex account is linked.")
    if not user.password_hash:
        raise HTTPException(status_code=409, detail="This account has no password. Ask an admin to set one before unlinking Plex.")
    if not verify_password(user.password_hash, req.password):
        raise HTTPException(status_code=400, detail="Password is incorrect.")
    user.auth_provider = None
    user.external_id = None
    user.external_server_id = None
    revoke_sessions(user)
    await db.commit()
    issue_session(user, request, response)  # this browser stays signed in
    logger.info("[PLEX_UNLINK] user %s unlinked their Plex account", user.username)
    return {"status": "unlinked"}
