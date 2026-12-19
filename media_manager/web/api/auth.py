import os
from datetime import datetime
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Response, Request, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from media_manager.database import get_async_db
from media_manager.models import User, PasskeyCredential
from media_manager.permissions import ALL as ALL_PERMISSIONS, effective_permissions, has_permission
from media_manager.config import INITIAL_ADMIN_USER, INITIAL_ADMIN_PASSWORD
from media_manager.web.services import auth_challenges
from media_manager.web.services.rate_limit import SlidingWindowLimiter, enforce, pad_to_floor
from media_manager.web.services.auth import (
    hash_password, verify_password, create_access_token, decode_access_token
)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])

class LoginRequest(BaseModel):
    username: str
    password: str

async def get_current_user_optional(request: Request, db: AsyncSession = Depends(get_async_db)) -> Optional[User]:
    token = request.cookies.get("access_token")
    if not token:
        auth_header = request.headers.get("Authorization")
        if auth_header and auth_header.startswith("Bearer "):
            token = auth_header.split(" ")[1]
    if not token:
        return None

    payload = decode_access_token(token)
    if not payload or "sub" not in payload:
        return None

    user_id = payload["sub"]
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if user is None or not user.is_active:
        return None
    # Tokens issued before the last password change are revoked.
    if payload.get("tv", 0) != (user.token_version or 0):
        return None
    return user


def cookie_secure(request: Request) -> bool:
    """Mark the cookie Secure when the browser reached us over HTTPS (directly or via the ingress)."""
    mode = (os.getenv("COOKIE_SECURE") or "auto").strip().lower()
    if mode in ("1", "true", "yes", "on"):
        return True
    if mode in ("0", "false", "no", "off"):
        return False
    proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return request.url.scheme == "https" or proto == "https"


def issue_session(user: User, request: Request, response: Response) -> str:
    """Create the JWT for `user` and set it as the session cookie."""
    token = create_access_token({
        "sub": user.id, "username": user.username, "role": user.role,
        "tv": user.token_version or 0,
    })
    response.set_cookie(
        key="access_token", value=token, httponly=True, samesite="lax",
        secure=cookie_secure(request),
    )
    return token


def revoke_sessions(user: User) -> None:
    """Invalidate every JWT issued to `user` so far."""
    user.token_version = (user.token_version or 0) + 1

async def get_current_user(user: Optional[User] = Depends(get_current_user_optional)) -> User:
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    return user

async def get_current_active_user(user: User = Depends(get_current_user)) -> User:
    """
    Same as get_current_user, but also enforces a pending forced password
    change server-side. Use this (not get_current_user) for every route
    except the ones a user must still be able to reach while
    must_change_password is set: /auth/change-password itself (the only way
    to clear the flag), /auth/me (so the frontend can even discover the
    flag is set), /auth/logout, and the unauthenticated recovery flows.
    Without this, the flag was purely a client-side UI prompt that any
    direct API call (or a user who just ignores the modal) could bypass
    entirely.
    """
    # getattr, not direct attribute access: some tests override get_current_user
    # with lightweight fakes (dicts, MagicMocks) that don't carry every User
    # field - treat those as "not pending a reset" rather than erroring.
    if getattr(user, "must_change_password", False):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Password change required before continuing"
        )
    return user

async def get_admin_user(user: User = Depends(get_current_active_user)) -> User:
    if user.role != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin access required")
    return user


def require_permission(flag: int):
    """
    Dependency factory: 403 unless the (DB-loaded) user holds `flag`. Admins hold
    every permission. Permissions are never read from the JWT.
    """
    async def _require_permission(user: User = Depends(get_current_active_user)) -> User:
        if not has_permission(user, flag):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You do not have permission to do this")
        return user
    return _require_permission

import secrets
import logging
import time

logger = logging.getLogger(__name__)

# One-time codes for 2FA login and password reset live in the database
# (web/services/auth_challenges.py), not in this process, so any portal replica can
# verify a code another replica issued.
CODE_TTL_SECONDS = auth_challenges.CODE_TTL_SECONDS
MAX_CODE_ATTEMPTS = auth_challenges.MAX_CODE_ATTEMPTS
MAX_CODES_PER_WINDOW = auth_challenges.MAX_CODES_PER_WINDOW

# forgot-password never answers faster than this, so the extra database work done for a
# known username (rate-limit row, challenge row, two commits) cannot be timed.
FORGOT_MIN_SECONDS = 0.3

# Per-process (per-pod) flood limiters in front of the code endpoints; the hard limits
# (5 guesses per code, 5 codes per user per 10 minutes) are in the database and shared.
# They sit well above those limits so honest retries are never blocked. The IP is the
# direct peer address (behind an ingress that is the ingress, hence the generous caps).
_forgot_ip_limiter = SlidingWindowLimiter(30, 600)
_forgot_user_limiter = SlidingWindowLimiter(10, 600)
_verify_ip_limiter = SlidingWindowLimiter(60, 60)
_verify_token_limiter = SlidingWindowLimiter(10, 60)


def reset_rate_limiters() -> None:
    for lim in (_forgot_ip_limiter, _forgot_user_limiter, _verify_ip_limiter, _verify_token_limiter):
        lim.reset()


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _limit_verify(request: Request, temp_token: str) -> None:
    enforce(_verify_ip_limiter, _client_ip(request))
    enforce(_verify_token_limiter, auth_challenges.hash_token(temp_token))

class Verify2FARequest(BaseModel):
    temp_token: str
    code: str

@router.post("/login")
async def login(req: LoginRequest, request: Request, response: Response, db: AsyncSession = Depends(get_async_db)):
    result = await db.execute(select(User).where(User.username == req.username))
    user = result.scalar_one_or_none()

    if (
        not user
        and INITIAL_ADMIN_PASSWORD
        and req.username == INITIAL_ADMIN_USER
        and secrets.compare_digest(req.password.encode(), INITIAL_ADMIN_PASSWORD.encode())
    ):
        # Bootstrap admin from env; the env password is a one-time credential,
        # so force a change on first login.
        user = User(
            username=INITIAL_ADMIN_USER,
            password_hash=hash_password(INITIAL_ADMIN_PASSWORD),
            role="admin",
            permissions=ALL_PERMISSIONS,
            is_active=True,
            must_change_password=True,
        )
        db.add(user)
        await db.commit()
        await db.refresh(user)

    if not user or not user.password_hash or not verify_password(user.password_hash, req.password):
        raise HTTPException(status_code=401, detail="Invalid username or password")
    if not user.is_active:
        raise HTTPException(status_code=403, detail="Account is disabled")

    if user.two_factor_enabled:
        if not await auth_challenges.issue_allowed(db, "2fa", user.id):
            raise HTTPException(status_code=429, detail="Too many verification codes requested. Try again in a few minutes.")
        temp_token, code = await auth_challenges.issue(db, "2fa", user.id)

        logging.info(f"[2FA_CODE] Verification code for user {user.username} sent via {user.two_factor_method}")
        
        if user.two_factor_method == "email" and user.email:
            from media_manager.web.services.email import send_email_notification
            import asyncio
            asyncio.create_task(send_email_notification(
                user.email,
                "Your 2FA Verification Code",
                f"Hello {user.username},\n\nYour two-factor verification code is: {code}\n\nThis code expires in {CODE_TTL_SECONDS // 60} minutes."
            ))

        return {
            "status": "requires_2fa",
            "two_factor_method": user.two_factor_method,
            "temp_token": temp_token
        }

    user.last_login_at = datetime.utcnow()
    await db.commit()

    token = issue_session(user, request, response)

    return {
        "status": "success",
        "user": {
            "id": user.id,
            "username": user.username,
            "role": user.role,
            "must_change_password": user.must_change_password
        },
        "access_token": token
    }

@router.post("/verify-2fa")
async def verify_2fa(req: Verify2FARequest, request: Request, response: Response, db: AsyncSession = Depends(get_async_db)):
    _limit_verify(request, req.temp_token)
    user_id = await auth_challenges.verify(
        db, "2fa", req.temp_token, req.code,
        "Invalid or expired session.", "Incorrect 2FA verification code.",
    )

    # Code is correct: it is single-use, so exactly one request (on any replica) wins it.
    if not await auth_challenges.consume(db, req.temp_token):
        raise HTTPException(status_code=400, detail="Invalid or expired session.")
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    
    if not user:
        raise HTTPException(status_code=404, detail="User account not found.")

    user.last_login_at = datetime.utcnow()
    await db.commit()

    token = issue_session(user, request, response)

    return {
        "status": "success",
        "user": {
            "id": user.id,
            "username": user.username,
            "role": user.role,
            "must_change_password": user.must_change_password
        },
        "access_token": token
    }

@router.post("/logout")
async def logout(response: Response):
    response.delete_cookie("access_token")
    return {"message": "Successfully logged out"}

@router.get("/me")
async def get_me(user: Optional[User] = Depends(get_current_user_optional)):
    if not user:
        return {"user": None}
    return {
        "user": {
            "id": user.id,
            "username": user.username,
            "role": user.role,
            "must_change_password": user.must_change_password,
            "notify_on_available": bool(getattr(user, "notify_on_available", True)),
            "has_email": bool(user.email),
            "permissions": effective_permissions(user),
        }
    }


class NotificationPrefsRequest(BaseModel):
    notify_on_available: bool


@router.put("/me/notifications")
async def update_my_notifications(
    req: NotificationPrefsRequest,
    user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_async_db)
):
    """The current user's own 'email me when my requests are ready' setting."""
    user.notify_on_available = req.notify_on_available
    await db.commit()
    return {"notify_on_available": user.notify_on_available, "has_email": bool(user.email)}

class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str

@router.post("/change-password")
async def change_password(
    req: ChangePasswordRequest,
    request: Request,
    response: Response,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_async_db)
):
    """
    Allows the currently logged in user to change their password.
    """
    if not user.password_hash or not verify_password(user.password_hash, req.current_password):
        raise HTTPException(status_code=400, detail="Current password is incorrect")

    if not req.new_password or len(req.new_password.strip()) < 4:
        raise HTTPException(status_code=400, detail="New password must be at least 4 characters long")

    user.password_hash = hash_password(req.new_password.strip())
    user.must_change_password = False
    revoke_sessions(user)
    await db.commit()
    # Keep this browser signed in; every other session is now revoked.
    issue_session(user, request, response)
    return {"message": "Password changed successfully"}

class ForgotPasswordRequest(BaseModel):
    username: str

class ResetPasswordSubmitRequest(BaseModel):
    temp_token: str
    code: str
    new_password: str

@router.post("/forgot-password")
async def forgot_password_request(
    req: ForgotPasswordRequest,
    request: Request,
    db: AsyncSession = Depends(get_async_db)
):
    enforce(_forgot_ip_limiter, _client_ip(request))
    enforce(_forgot_user_limiter, req.username.strip().lower())
    started = time.monotonic()
    try:
        return await _forgot_password(req, db)
    finally:
        await pad_to_floor(started, FORGOT_MIN_SECONDS)


async def _forgot_password(req: ForgotPasswordRequest, db: AsyncSession):
    # Unknown users and users without contact details get the same response as a
    # real request (a decoy temp_token that never verifies), so this endpoint is
    # not a username or contact-info oracle.
    result = await db.execute(select(User).where(User.username == req.username.strip()))
    user = result.scalar_one_or_none()
    generic = {"status": "requires_verification"}
    if not user:
        temp_token = auth_challenges.decoy_token()
        return {**generic, "temp_token": temp_token}

    method = user.two_factor_method if user.two_factor_method != "none" else "email"
    contact_value = user.email if method == "email" else user.phone
    if not contact_value:
        # Fall back to whichever one is configured
        if user.email:
            method = "email"
        elif user.phone:
            method = "phone"
        else:
            logger.info(f"[RESET_PASSWORD_CODE] User {user.username} has no email or phone; reset not possible")
            temp_token = auth_challenges.decoy_token()
            return {**generic, "temp_token": temp_token}

    if not await auth_challenges.issue_allowed(db, "reset", user.id):
        logger.warning(f"[RESET_PASSWORD_CODE] Rate limit hit for user {user.username}; no code sent")
        temp_token = auth_challenges.decoy_token()
        return {**generic, "temp_token": temp_token}
    temp_token, code = await auth_challenges.issue(db, "reset", user.id)

    logger.info(f"[RESET_PASSWORD_CODE] Verification code for user {user.username} sent via {method.upper()}")

    if method == "email" and user.email:
        from media_manager.web.services.email import send_email_notification
        import asyncio
        asyncio.create_task(send_email_notification(
            user.email,
            "Your Password Reset Code",
            f"Hello {user.username},\n\nYour password reset verification code is: {code}\n\nIf you did not request this, please ignore this message."
        ))

    return {**generic, "temp_token": temp_token}

@router.post("/reset-password")
async def reset_password_submit(
    req: ResetPasswordSubmitRequest,
    request: Request,
    db: AsyncSession = Depends(get_async_db)
):
    _limit_verify(request, req.temp_token)
    user_id = await auth_challenges.verify(
        db, "reset", req.temp_token, req.code,
        "Invalid or expired reset session.", "Incorrect verification code.",
    )

    if not req.new_password or len(req.new_password.strip()) < 4:
        raise HTTPException(status_code=400, detail="New password must be at least 4 characters long.")

    if not await auth_challenges.consume(db, req.temp_token):
        raise HTTPException(status_code=400, detail="Invalid or expired reset session.")
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User account not found.")

    user.password_hash = hash_password(req.new_password.strip())
    user.must_change_password = False
    revoke_sessions(user)
    await db.commit()
    return {"status": "success", "message": "Your password has been successfully reset."}
