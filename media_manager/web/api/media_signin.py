"""Sign in with Jellyfin or Emby, and link/unlink such an account.

The user types their Jellyfin or Emby username and password; the portal has the configured
server check them (POST /Users/AuthenticateByName). The password is never stored or logged
and neither is the server's access token. Wrong passwords count against a per-IP and a
per-username limiter, and every answer takes at least a minimum time. See
web/services/media_signin.py for the account rules and web/api/plex_signin.py for the same
rules applied to Plex.
"""
import logging
import time
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from media_manager.database import get_async_db
from media_manager.integrations.media_auth import MediaAuthClient, MediaAuthError, MediaAuthInvalid
from media_manager.models import User
from media_manager.web.api import auth as auth_module
from media_manager.web.api.auth import get_current_active_user, issue_session, revoke_sessions
from media_manager.web.services import media_signin as svc, plex_signin, totp
from media_manager.web.services.auth import verify_password
from media_manager.web.services.rate_limit import SlidingWindowLimiter, enforce, pad_to_floor

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])
logger = logging.getLogger(__name__)

# Per process (per pod), like the other sign-in limiters.
_ip_limiter = SlidingWindowLimiter(30, 600)
_user_limiter = SlidingWindowLimiter(10, 600)
_unlink_user_limiter = SlidingWindowLimiter(5, 60)
_link_user_limiter = SlidingWindowLimiter(5, 60)


def reset_limiters() -> None:
    for lim in (_ip_limiter, _user_limiter, _unlink_user_limiter, _link_user_limiter):
        lim.reset()


class MediaCredentials(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=512)


class LinkRequest(MediaCredentials):
    """Linking also needs the current portal password, like unlinking."""
    portal_password: str = Field(min_length=1, max_length=512)


class UnlinkRequest(BaseModel):
    password: str


def _label(provider: str) -> str:
    return provider.capitalize()


async def _identify(db: AsyncSession, request: Request, provider: str, creds: MediaCredentials) -> dict:
    """The server's account for these credentials: 404 when sign-in is off, 429 over the limits,
    401 for a wrong password, 503 when the server cannot be reached (no local fallback)."""
    started = time.monotonic()
    try:
        enforce(_ip_limiter, request.client.host if request.client else "unknown")
        enforce(_user_limiter, f"{provider}:{creds.username.strip().lower()}")
        if not await svc.signin_enabled(db, provider):
            raise HTTPException(status_code=404, detail=f"{_label(provider)} sign-in is not available.")
        cfg = await svc.config(db, provider)
        try:
            account = await svc.auth_client(cfg).authenticate(creds.username, creds.password)
        except MediaAuthInvalid:
            logger.info("[MEDIA_SIGNIN] rejected %s credentials", provider)
            raise HTTPException(status_code=401, detail="Invalid username or password")
        except MediaAuthError:
            raise HTTPException(status_code=503, detail=f"The {_label(provider)} server is not reachable. Try again in a moment.")
        return account
    finally:
        await pad_to_floor(started, totp.PAD_SECONDS)


def _success_body(user: User) -> dict:
    return {
        "status": "success",
        "user": {"id": user.id, "username": user.username, "role": user.role,
                 "must_change_password": user.must_change_password},
        "auth_provider": user.auth_provider,
    }


def _make_login(provider: str):
    async def media_login(creds: MediaCredentials, request: Request, response: Response,
                          db: AsyncSession = Depends(get_async_db)):
        account = await _identify(db, request, provider, creds)
        external_id = account["id"]
        user = await svc.find_linked_user(db, provider, external_id)
        if user is not None and not svc.link_matches_server(user, account["server_id"]):
            # Made against another server (or before servers were recorded): not trusted. Never
            # falls through to auto-create, which would collide with this row.
            raise HTTPException(status_code=403, detail=(
                f"This {_label(provider)} link was made for a different server. Sign in with your "
                f"password and link your {_label(provider)} account again under Account > Security."))
        if user is None:
            if await svc.mode(db, provider) != "auto_create":
                raise HTTPException(status_code=403, detail=(
                    f"No portal account is linked to this {_label(provider)} account. Ask an admin, or sign in "
                    "with your password and link it under Account > Security."))
            user = await plex_signin.create_requester(db, external_id, account["name"], "", provider=provider)
            user.external_server_id = account["server_id"]
            await db.commit()
        if not user.is_active:
            raise HTTPException(status_code=403, detail="Account is disabled")

        # Same second factor as a password sign-in, whatever the external setting says.
        challenge = await auth_module.second_factor_challenge(db, user)
        if challenge is not None:
            return challenge
        if (await totp.get_policy(db))["require_totp_for_external"]:
            # Only reached by users with no second factor at all: the setting refuses them.
            raise HTTPException(status_code=403, detail=(
                f"Your administrator requires an authenticator app for {_label(provider)} sign-in. "
                "Sign in with your password and set one up first."))

        user.last_login_at = datetime.utcnow()
        await db.commit()
        body = _success_body(user)
        body["access_token"] = issue_session(user, request, response)
        body["totp_enrol_required"] = await totp.enrol_required(db, user)
        logger.info("[MEDIA_SIGNIN] %s signed in with %s", user.username, _label(provider))
        return body
    return media_login


def _make_link(provider: str):
    async def media_link(creds: LinkRequest, request: Request, user: User = Depends(get_current_active_user),
                         db: AsyncSession = Depends(get_async_db)):
        enforce(_link_user_limiter, user.id)
        if not user.password_hash:
            raise HTTPException(status_code=409, detail="This account has no password, so it cannot link a new account.")
        if not verify_password(user.password_hash, creds.portal_password):
            raise HTTPException(status_code=400, detail="Password is incorrect.")
        account = await _identify(db, request, provider, creds)
        external_id = account["id"]
        if user.auth_provider and user.auth_provider != provider:
            raise HTTPException(status_code=409, detail="This account is linked to another provider.")
        if user.external_id and user.external_id != external_id:
            raise HTTPException(status_code=409, detail=f"Unlink the current {_label(provider)} account first.")
        other = await svc.find_linked_user(db, provider, external_id)
        if other is not None and other.id != user.id:
            raise HTTPException(status_code=409, detail=f"That {_label(provider)} account is already linked to another user.")
        user.auth_provider = provider
        user.external_id = external_id
        user.external_server_id = account["server_id"]
        try:
            await db.commit()
        except Exception:
            await db.rollback()
            raise HTTPException(status_code=409, detail=f"That {_label(provider)} account is already linked to another user.")
        logger.info("[MEDIA_LINK] user %s linked a %s account", user.username, _label(provider))
        return {"status": "linked", "auth_provider": provider}
    return media_link


def _make_unlink(provider: str):
    async def media_unlink(req: UnlinkRequest, request: Request, response: Response,
                           user: User = Depends(get_current_active_user), db: AsyncSession = Depends(get_async_db)):
        """Needs the account password, so a hijacked session cannot quietly cut the link or swap it.
        Refused for an account with no password (it would lock the person out)."""
        enforce(_unlink_user_limiter, user.id)
        if user.auth_provider != provider:
            raise HTTPException(status_code=404, detail=f"No {_label(provider)} account is linked.")
        if not user.password_hash:
            raise HTTPException(status_code=409, detail=f"This account has no password. Ask an admin to set one before unlinking {_label(provider)}.")
        if not verify_password(user.password_hash, req.password):
            raise HTTPException(status_code=400, detail="Password is incorrect.")
        user.auth_provider = None
        user.external_id = None
        user.external_server_id = None
        revoke_sessions(user)
        await db.commit()
        issue_session(user, request, response)  # this browser stays signed in
        logger.info("[MEDIA_UNLINK] user %s unlinked their %s account", user.username, _label(provider))
        return {"status": "unlinked"}
    return media_unlink


for _p in svc.PROVIDERS:
    router.add_api_route(f"/{_p}/login", _make_login(_p), methods=["POST"], name=f"{_p}_login")
    router.add_api_route(f"/{_p}/link", _make_link(_p), methods=["POST"], name=f"{_p}_link")
    router.add_api_route(f"/{_p}/link", _make_unlink(_p), methods=["DELETE"], name=f"{_p}_unlink")
