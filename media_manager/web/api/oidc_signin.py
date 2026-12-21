"""Sign in with OIDC (authorization code + PKCE), link/unlink, and the admin settings.

POST /auth/oidc/start needs no session for a sign-in (it is how you get one) and returns the
provider URL to send the browser to. GET /auth/oidc/callback is where the provider sends it back:
it checks the state against the signed flow cookie, trades the code, verifies the ID token and
leaves the verified subject in a short signed cookie, then redirects to the SPA. POST
/auth/oidc/complete maps the subject to a portal user and applies the same second factor as a
password sign-in. Nothing from the provider's token is stored or logged. See
web/services/oidc_signin.py for the account rules and web/api/plex_signin.py for the same rules
applied to Plex.
"""
import hashlib
import hmac
import json
import logging
import secrets
from datetime import datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from media_manager.database import get_async_db
from media_manager.integrations import oidc as oidc_lib
from media_manager.integrations.oidc import OIDCError, OIDCTokenInvalid, b64url
from media_manager.models import IntegrationConfig, User
from media_manager.web.api import auth as auth_module
from media_manager.web.api.auth import (
    cookie_secure, get_admin_user, get_current_active_user, get_current_user_optional, issue_session, revoke_sessions,
)
from media_manager.web.services import oidc_signin as svc, plex_signin, totp
from media_manager.web.services.auth import verify_password
from media_manager.web.services.rate_limit import SlidingWindowLimiter, enforce

router = APIRouter(prefix="/api/v1/auth/oidc", tags=["auth"])
admin_router = APIRouter(prefix="/api/v1/admin/oidc", tags=["admin"])
logger = logging.getLogger(__name__)

# Per process (per pod), like the other sign-in limiters.
_start_ip_limiter = SlidingWindowLimiter(20, 600)
_callback_ip_limiter = SlidingWindowLimiter(60, 600)
_complete_ip_limiter = SlidingWindowLimiter(60, 600)
_unlink_user_limiter = SlidingWindowLimiter(5, 60)
_link_user_limiter = SlidingWindowLimiter(5, 60)


def reset_limiters() -> None:
    for lim in (_start_ip_limiter, _callback_ip_limiter, _complete_ip_limiter, _unlink_user_limiter, _link_user_limiter):
        lim.reset()


def _ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _set_cookie(response: Response, request: Request, key: str, value: str, max_age: int) -> None:
    response.set_cookie(key=key, value=value, max_age=max_age, httponly=True, samesite="lax",
                        secure=cookie_secure(request), path=svc.COOKIE_PATH)


# ---- start -----------------------------------------------------------------

class StartRequest(BaseModel):
    purpose: Literal["login", "link"] = "login"
    # Linking needs the current portal password (checked when the flow starts).
    password: Optional[str] = Field(default=None, max_length=512)


@router.post("/start")
async def oidc_start(req: Optional[StartRequest], request: Request, response: Response,
                     user: Optional[User] = Depends(get_current_user_optional),
                     db: AsyncSession = Depends(get_async_db)):
    enforce(_start_ip_limiter, _ip(request))
    req = req or StartRequest()
    cfg = await svc.config(db) if await svc.signin_enabled(db, need_redirect=False) else None
    if cfg is None:
        raise HTTPException(status_code=404, detail="OIDC sign-in is not available.")
    if not cfg["redirect_uri"]:
        raise HTTPException(status_code=409, detail=(
            "OIDC sign-in needs a redirect URI. An admin must set it under Account > Security and register "
            "the same value at the provider."))
    if req.purpose == "link":
        if user is None:
            raise HTTPException(status_code=401, detail="Sign in first to link an account.")
        enforce(_link_user_limiter, user.id)
        if not user.password_hash:
            raise HTTPException(status_code=409, detail="This account has no password, so it cannot link a new account.")
        if not req.password or not verify_password(user.password_hash, req.password):
            raise HTTPException(status_code=400, detail="Password is incorrect.")
    state, nonce, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    challenge = b64url(hashlib.sha256(verifier.encode()).digest())
    uri = cfg["redirect_uri"]  # admin-pinned; nothing here comes from the request
    client = svc.client_for(cfg)
    try:
        auth_url = await client.authorization_url({
            "response_type": "code", "client_id": cfg["client_id"], "redirect_uri": uri,
            "scope": "openid profile", "state": state, "nonce": nonce,
            "code_challenge": challenge, "code_challenge_method": "S256"})
    except OIDCError:
        raise HTTPException(status_code=503, detail=f"{cfg['name']} is not reachable. Try again in a moment.")
    _set_cookie(response, request, svc.FLOW_COOKIE,
                svc.make_flow_cookie(state, nonce, verifier, uri, req.purpose,
                                     user.id if req.purpose == "link" else None, cfg["issuer"]),
                svc.FLOW_TTL_SECONDS)
    return {"auth_url": auth_url}


# ---- callback ----------------------------------------------------------------

def _back(request: Request, flag: str, flow_cleared: bool = True) -> RedirectResponse:
    """Send the browser back to the SPA. `flag` is one of a fixed set of words, never provider text."""
    res = RedirectResponse(f"/#oidc-{flag}", status_code=303)
    if flow_cleared:
        res.delete_cookie(svc.FLOW_COOKIE, path=svc.COOKIE_PATH)
    return res


@router.get("/callback")
async def oidc_callback(request: Request, code: Optional[str] = None, state: Optional[str] = None,
                        error: Optional[str] = None, db: AsyncSession = Depends(get_async_db)):
    enforce(_callback_ip_limiter, _ip(request))
    flow = svc.read_flow_cookie(request.cookies.get(svc.FLOW_COOKIE))
    # One use: whatever happens next, this flow cookie is gone.
    if flow is None or not state or not hmac.compare_digest(flow["state"].encode(), state.encode()):
        return _back(request, "state")
    if error or not code:
        return _back(request, "denied")
    cfg = await svc.config(db) if await svc.signin_enabled(db) else None
    if cfg is None:
        return _back(request, "unavailable")
    if flow["iss"] != svc.issuer_hash(cfg["issuer"]):
        return _back(request, "state")  # the admin changed the provider mid flow
    if not cfg["redirect_uri"] or not hmac.compare_digest(flow["redirect_uri"].encode(), cfg["redirect_uri"].encode()):
        return _back(request, "state")  # the redirect URI changed (or is unset) since the flow began
    client = svc.client_for(cfg)
    try:
        token = await client.exchange_code(code, cfg["redirect_uri"], flow["verifier"])
        claims = await client.verify_id_token(token, flow["nonce"])
    except OIDCTokenInvalid:
        logger.warning("[OIDC_SIGNIN] an ID token was refused")
        return _back(request, "token")
    except OIDCError:
        return _back(request, "unavailable")
    name = claims.get("preferred_username") if isinstance(claims.get("preferred_username"), str) else ""
    res = RedirectResponse("/#oidc-done", status_code=303)
    res.delete_cookie(svc.FLOW_COOKIE, path=svc.COOKIE_PATH)
    _set_cookie(res, request, svc.RESULT_COOKIE,
                svc.make_result_cookie(flow["purpose"], flow.get("user_id"), claims["sub"], cfg["issuer"], name),
                svc.RESULT_TTL_SECONDS)
    return res


# ---- complete ----------------------------------------------------------------

def _success_body(user: User) -> dict:
    return {
        "status": "success",
        "user": {"id": user.id, "username": user.username, "role": user.role,
                 "must_change_password": user.must_change_password},
        "auth_provider": user.auth_provider,
    }


@router.post("/complete")
async def oidc_complete(request: Request, response: Response,
                        user: Optional[User] = Depends(get_current_user_optional),
                        db: AsyncSession = Depends(get_async_db)):
    enforce(_complete_ip_limiter, _ip(request))
    result = svc.read_result_cookie(request.cookies.get(svc.RESULT_COOKIE))
    response.delete_cookie(svc.RESULT_COOKIE, path=svc.COOKIE_PATH)  # one use
    if result is None:
        raise HTTPException(status_code=400, detail="Start the sign-in again.")
    cfg = await svc.config(db) if await svc.signin_enabled(db) else None
    if cfg is None:
        raise HTTPException(status_code=404, detail="OIDC sign-in is not available.")
    if result["iss"] != svc.issuer_hash(cfg["issuer"]):
        raise HTTPException(status_code=400, detail="Start the sign-in again.")
    if result["purpose"] == "link":
        if user is None or user.id != result.get("user_id"):
            raise HTTPException(status_code=403, detail="This link was started by a different session.")
        return await _link(db, user, result)
    return await _login(request, response, db, cfg, result)


async def _link(db: AsyncSession, user: User, result: dict) -> dict:
    sub, iss = result["sub"], result["iss"]
    if user.auth_provider and user.auth_provider != svc.PROVIDER:
        raise HTTPException(status_code=409, detail="This account is linked to another provider.")
    if user.external_id and user.external_id != sub:
        raise HTTPException(status_code=409, detail="Unlink the current OIDC account first.")
    other = await svc.find_linked_user(db, sub)
    if other is not None and other.id != user.id:
        raise HTTPException(status_code=409, detail="That OIDC account is already linked to another user.")
    user.auth_provider = svc.PROVIDER
    user.external_id = sub
    user.external_server_id = iss
    try:
        await db.commit()
    except Exception:
        await db.rollback()
        raise HTTPException(status_code=409, detail="That OIDC account is already linked to another user.")
    logger.info("[OIDC_LINK] user %s linked an OIDC account", user.username)
    return {"status": "linked", "auth_provider": svc.PROVIDER}


async def _login(request: Request, response: Response, db: AsyncSession, cfg: dict, result: dict) -> dict:
    sub, iss = result["sub"], result["iss"]
    user = await svc.find_linked_user(db, sub)
    if user is not None and not svc.link_matches_issuer(user, iss):
        # Made for another issuer (or before issuers were recorded): not trusted. Never falls
        # through to auto-create, which would collide with this row.
        raise HTTPException(status_code=403, detail=(
            f"This {cfg['name']} link was made for a different provider. Sign in with your password and "
            f"link your {cfg['name']} account again under Account > Security."))
    if user is None:
        if await svc.mode(db) != "auto_create":
            raise HTTPException(status_code=403, detail=(
                f"No portal account is linked to this {cfg['name']} account. Ask an admin, or sign in "
                "with your password and link it under Account > Security."))
        # No email is taken from the provider: accounts are never matched or merged by email.
        user = await plex_signin.create_requester(db, sub, result.get("name") or "", "", provider=svc.PROVIDER)
        user.external_server_id = iss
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
            f"Your administrator requires an authenticator app for {cfg['name']} sign-in. "
            "Sign in with your password and set one up first."))

    user.last_login_at = datetime.utcnow()
    await db.commit()
    body = _success_body(user)
    body["access_token"] = issue_session(user, request, response)
    body["totp_enrol_required"] = await totp.enrol_required(db, user)
    logger.info("[OIDC_SIGNIN] %s signed in with OIDC", user.username)
    return body


class UnlinkRequest(BaseModel):
    password: str


@router.delete("/link")
async def oidc_unlink(req: UnlinkRequest, request: Request, response: Response,
                      user: User = Depends(get_current_active_user), db: AsyncSession = Depends(get_async_db)):
    """Needs the account password, so a hijacked session cannot quietly cut the link or swap it.
    Refused for an account with no password (it would lock the person out)."""
    enforce(_unlink_user_limiter, user.id)
    if user.auth_provider != svc.PROVIDER:
        raise HTTPException(status_code=404, detail="No OIDC account is linked.")
    if not user.password_hash:
        raise HTTPException(status_code=409, detail="This account has no password. Ask an admin to set one before unlinking.")
    if not verify_password(user.password_hash, req.password):
        raise HTTPException(status_code=400, detail="Password is incorrect.")
    user.auth_provider = None
    user.external_id = None
    user.external_server_id = None
    revoke_sessions(user)
    await db.commit()
    issue_session(user, request, response)  # this browser stays signed in
    logger.info("[OIDC_UNLINK] user %s unlinked their OIDC account", user.username)
    return {"status": "unlinked"}


# ---- admin settings ---------------------------------------------------------------

class OIDCSettings(BaseModel):
    issuer: str = Field(max_length=512)
    client_id: str = Field(min_length=1, max_length=256)
    # Blank keeps the stored secret.
    client_secret: str = Field(default="", max_length=1024)
    display_name: str = Field(default="", max_length=64)
    # The full callback URL, registered at the provider and the only one ever used.
    redirect_uri: str = Field(max_length=512)


def _settings_view(cfg: Optional[IntegrationConfig]) -> dict:
    extra = svc._extra(cfg) if cfg is not None else {}
    return {"issuer": cfg.api_url if cfg else "", "client_id": extra.get("client_id", ""),
            "display_name": svc.clean_name(extra.get("display_name")),
            "has_secret": bool(cfg and cfg.api_key_encrypted),  # never the secret itself
            "redirect_uri": extra.get("redirect_uri") if svc.valid_redirect_uri(extra.get("redirect_uri")) else ""}


@admin_router.get("")
async def get_settings(admin: User = Depends(get_admin_user), db: AsyncSession = Depends(get_async_db)):
    return _settings_view(await svc.config_row(db))


@admin_router.put("")
async def put_settings(req: OIDCSettings, admin: User = Depends(get_admin_user),
                       db: AsyncSession = Depends(get_async_db)):
    issuer = req.issuer.strip()
    if not svc.valid_issuer(issuer):
        raise HTTPException(status_code=400, detail="The issuer must be an https URL.")
    uri = req.redirect_uri.strip()
    if not svc.valid_redirect_uri(uri):
        raise HTTPException(status_code=400, detail=(
            f"The redirect URI must be this portal's callback URL: https://<your portal address>{svc.CALLBACK_PATH}"))
    cfg = await svc.config_row(db)
    secret = req.client_secret
    if not secret:
        stored = svc.decrypt_secret(cfg.api_key_encrypted) if cfg and cfg.api_key_encrypted else None
        if not stored:
            raise HTTPException(status_code=400, detail="Enter the client secret.")
        encrypted = cfg.api_key_encrypted
        secret = stored
    else:
        encrypted = svc.encrypt_secret(secret)
    # Prove the issuer answers discovery before saving (https only, no redirects).
    probe = svc.client_for({"issuer": issuer, "client_id": req.client_id.strip(), "client_secret": secret})
    oidc_lib.clear_cache()
    try:
        await probe.discovery()
    except OIDCError:
        raise HTTPException(status_code=400, detail="The issuer did not answer a valid discovery document over https.")
    extra = json.dumps({"client_id": req.client_id.strip(), "display_name": svc.clean_name(req.display_name),
                        "redirect_uri": uri})
    if cfg is None:
        cfg = IntegrationConfig(service_name=svc.PROVIDER, api_url=issuer, api_key_encrypted=encrypted,
                                enabled=True, status="HEALTHY", extra_json=extra)
        db.add(cfg)
    else:
        cfg.api_url, cfg.api_key_encrypted, cfg.extra_json, cfg.enabled = issuer, encrypted, extra, True
    await db.commit()
    logger.warning("[OIDC_CONFIG] %s updated the OIDC provider settings", admin.username)
    return _settings_view(cfg)
