"""
Sign in with OIDC: configuration, the signed flow and result cookies, and account mapping.

- One provider. The admin sets the issuer URL, client id and client secret; they live in the
  `oidc` IntegrationConfig row (issuer in api_url, secret Fernet-encrypted in api_key_encrypted
  under a key derived from JWT_SECRET, client id and display name in extra_json). The secret is
  never returned to the browser or logged. The admin switch and mode live in `auth_policy`.
- The callback URL (`redirect_uri`, extra_json) is set by the admin and is the only value ever sent to
  the provider; it is never derived from the Host or X-Forwarded-* headers.
- The issuer URL, and so the discovery document and JWKS, come only from that row.
- Authorization code flow with PKCE (S256). `oidc_flow` holds state, nonce and the PKCE verifier
  (Fernet-encrypted, short lived, one use) so the callback must come from the browser that began it.
  After a good callback, `oidc_result` carries the verified subject to POST /oidc/complete.
- Accounts are matched on the `sub` claim (users.auth_provider='oidc' + users.external_id), never
  on an email or username. The link also records a hash of the issuer in users.external_server_id and
  signs in only while that equals the configured issuer's hash, so changing issuer breaks every link.
"""
import base64
import hashlib
import json
import logging
import re
import time
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from media_manager.config import JWT_SECRET
from media_manager.integrations.oidc import OIDCClient, is_https_url
from media_manager.models import IntegrationConfig, User
from media_manager.web.services import totp

logger = logging.getLogger(__name__)

PROVIDER = "oidc"
FLOW_COOKIE = "oidc_flow"
RESULT_COOKIE = "oidc_result"
COOKIE_PATH = "/api/v1/auth/oidc"
FLOW_TTL_SECONDS = 600
RESULT_TTL_SECONDS = 120
CALLBACK_PATH = "/api/v1/auth/oidc/callback"
DEFAULT_NAME = "OIDC"


def _fernet(info: bytes) -> Fernet:
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(JWT_SECRET.encode())
    return Fernet(base64.urlsafe_b64encode(key))


def encrypt_secret(secret: str) -> str:
    return _fernet(b"reelhouse-oidc-client-secret-v1").encrypt(secret.encode()).decode()


def decrypt_secret(token: str) -> Optional[str]:
    try:
        return _fernet(b"reelhouse-oidc-client-secret-v1").decrypt(token.encode()).decode()
    except (InvalidToken, ValueError):
        return None


def issuer_hash(issuer: str) -> str:
    return hashlib.sha256(issuer.encode()).hexdigest()


def clean_name(value) -> str:
    name = re.sub(r"[^\w .-]", "", value if isinstance(value, str) else "").strip()[:32]
    return name or DEFAULT_NAME


def valid_redirect_uri(uri) -> bool:
    """The callback URL the admin registers at the provider: exactly our callback path, no query,
    fragment or credentials, https (plain http only for localhost, for local testing)."""
    from urllib.parse import urlsplit
    if not isinstance(uri, str) or len(uri) > 512:
        return False
    try:
        parts = urlsplit(uri)
        parts.port  # noqa: B018 - raises on a bad port
    except ValueError:
        return False
    if not parts.hostname or parts.query or parts.fragment or parts.username or parts.password:
        return False
    if parts.path != CALLBACK_PATH:
        return False
    return parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in ("localhost", "127.0.0.1", "::1"))


def valid_issuer(issuer: str) -> bool:
    from urllib.parse import urlsplit
    return is_https_url(issuer) and not urlsplit(issuer).query


# ---- configuration -----------------------------------------------------------

async def config_row(db: AsyncSession) -> Optional[IntegrationConfig]:
    return (await db.execute(select(IntegrationConfig).where(IntegrationConfig.service_name == PROVIDER))).scalar_one_or_none()


def _extra(cfg: IntegrationConfig) -> dict:
    try:
        extra = json.loads(cfg.extra_json or "{}")
    except ValueError:
        extra = {}
    return extra if isinstance(extra, dict) else {}


async def config(db: AsyncSession) -> Optional[dict]:
    """{issuer, client_id, client_secret, name, redirect_uri} when the provider is usable, else None.
    redirect_uri is "" until the admin sets it; sign-in needs it (see signin_enabled)."""
    cfg = await config_row(db)
    if cfg is None or not cfg.enabled or not cfg.api_url or not cfg.api_key_encrypted:
        return None
    extra = _extra(cfg)
    client_id = extra.get("client_id")
    secret = decrypt_secret(cfg.api_key_encrypted)
    if not valid_issuer(cfg.api_url) or not isinstance(client_id, str) or not client_id or not secret:
        return None
    uri = extra.get("redirect_uri")
    return {"issuer": cfg.api_url, "client_id": client_id, "client_secret": secret, "name": clean_name(extra.get("display_name")),
            "redirect_uri": uri if valid_redirect_uri(uri) else ""}


async def configured(db: AsyncSession) -> bool:
    return await config(db) is not None


async def signin_enabled(db: AsyncSession, need_redirect: bool = True) -> bool:
    """On, configured, and the callback URL pinned. Without a redirect URI nothing is offered."""
    cfg = await config(db)
    return bool((await totp.get_policy(db))["oidc_signin_enabled"]) and cfg is not None and (bool(cfg["redirect_uri"]) or not need_redirect)


async def display_name(db: AsyncSession) -> str:
    cfg = await config(db)
    return cfg["name"] if cfg else DEFAULT_NAME


async def mode(db: AsyncSession) -> str:
    return (await totp.get_policy(db))["oidc_signin_mode"]


def client_for(cfg: dict) -> OIDCClient:
    from media_manager.web.api import integrations as integrations_module
    return OIDCClient(cfg["issuer"], cfg["client_id"], cfg["client_secret"],
                      http_client=getattr(integrations_module, "SHARED_HTTP_CLIENT", None))


# ---- signed cookies ---------------------------------------------------------------

def _seal(info: bytes, body: dict, ttl: int) -> str:
    body = dict(body, exp=int(time.time()) + ttl)
    return _fernet(info).encrypt(json.dumps(body).encode()).decode()


def _open(info: bytes, value: Optional[str]) -> Optional[dict]:
    try:
        body = json.loads(_fernet(info).decrypt((value or "").encode()).decode())
    except (InvalidToken, ValueError):
        return None
    if not isinstance(body, dict) or not isinstance(body.get("exp"), int) or body["exp"] < time.time():
        return None
    return body


def make_flow_cookie(state: str, nonce: str, verifier: str, redirect_uri: str, purpose: str,
                     user_id: Optional[str], issuer: str) -> str:
    return _seal(b"reelhouse-oidc-flow-cookie-v1", {
        "state": state, "nonce": nonce, "verifier": verifier, "redirect_uri": redirect_uri,
        "purpose": purpose, "user_id": user_id, "iss": issuer_hash(issuer)}, FLOW_TTL_SECONDS)


def read_flow_cookie(value: Optional[str]) -> Optional[dict]:
    body = _open(b"reelhouse-oidc-flow-cookie-v1", value)
    needed = ("state", "nonce", "verifier", "redirect_uri", "purpose", "iss")
    if body is None or not all(isinstance(body.get(k), str) for k in needed) or body["purpose"] not in ("login", "link"):
        return None
    return body


def make_result_cookie(purpose: str, user_id: Optional[str], sub: str, issuer: str, name: str) -> str:
    return _seal(b"reelhouse-oidc-result-cookie-v1", {
        "purpose": purpose, "user_id": user_id, "sub": sub, "iss": issuer_hash(issuer), "name": name}, RESULT_TTL_SECONDS)


def read_result_cookie(value: Optional[str]) -> Optional[dict]:
    body = _open(b"reelhouse-oidc-result-cookie-v1", value)
    if body is None or not all(isinstance(body.get(k), str) for k in ("purpose", "sub", "iss")) or body["purpose"] not in ("login", "link"):
        return None
    return body


# ---- account mapping --------------------------------------------------------

async def find_linked_user(db: AsyncSession, sub: str) -> Optional[User]:
    return (await db.execute(select(User).where(
        User.auth_provider == PROVIDER, User.external_id == sub))).scalar_one_or_none()


def link_matches_issuer(user: User, iss_hash: str) -> bool:
    return bool(user.external_server_id) and user.external_server_id == iss_hash
