"""
Sign in with Plex: configuration checks, the signed PIN cookie, and account mapping.

- Configuration: the Plex server URL and token are the existing `plex` IntegrationConfig row
  (no new secrets). The admin switch and mode live in the `auth_policy` settings row.
- The user's Plex token is used once, in memory, to read their account and the servers they
  can reach. It is never stored, logged or returned.
- Accounts are matched on Plex's numeric account id (users.auth_provider + users.external_id),
  never on a username.
- PIN cookie: `plex_pin` holds "<pin id>:<code>:<purpose>:<user id or ->:<expiry>" Fernet-encrypted
  (authenticated) under a key derived from JWT_SECRET, so the PIN code is not readable from the cookie. It ties a PIN to the browser that started it (a pin id alone is not enough to
  collect the sign-in) and keeps the flow stateless across replicas.
"""
import base64
import hashlib
import hmac
import logging
import re
import time
from typing import Optional, Tuple

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from media_manager.config import JWT_SECRET
from media_manager.integrations.plex import PlexClient
from media_manager.integrations.plextv import PlexTvClient
from media_manager.models import IntegrationConfig, User
from media_manager.web.services import request_policy, totp

logger = logging.getLogger(__name__)

PROVIDER = "plex"
COOKIE = "plex_pin"
COOKIE_PATH = "/api/v1/auth/plex"
PIN_TTL_SECONDS = 900


def client_identifier() -> str:
    """A stable per-install id for plex.tv, derived from JWT_SECRET so there is nothing new to store."""
    return hmac.new(JWT_SECRET.encode(), b"plex-client-identifier", hashlib.sha256).hexdigest()[:32]


def tv_client() -> PlexTvClient:
    from media_manager.web.api import integrations as integrations_module
    return PlexTvClient(client_identifier(), http_client=getattr(integrations_module, "SHARED_HTTP_CLIENT", None))


async def plex_config(db: AsyncSession) -> Optional[IntegrationConfig]:
    cfg = (await db.execute(select(IntegrationConfig).where(IntegrationConfig.service_name == PROVIDER))).scalar_one_or_none()
    if cfg is None or not cfg.enabled or not cfg.api_url or not cfg.api_key_encrypted:
        return None
    return cfg


async def plex_configured(db: AsyncSession) -> bool:
    return await plex_config(db) is not None


async def signin_enabled(db: AsyncSession) -> bool:
    return bool((await totp.get_policy(db))["plex_signin_enabled"]) and await plex_configured(db)


async def server_machine_id(db: AsyncSession) -> Optional[str]:
    from media_manager.web.api import integrations as integrations_module
    cfg = await plex_config(db)
    if cfg is None:
        return None
    return await PlexClient(cfg.api_url, cfg.api_key_encrypted,
                            http_client=getattr(integrations_module, "SHARED_HTTP_CLIENT", None)).get_machine_identifier()


# ---- PIN cookie -------------------------------------------------------------

def _fernet() -> Fernet:
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"reelhouse-plex-pin-cookie-v1"
               ).derive(JWT_SECRET.encode())
    return Fernet(base64.urlsafe_b64encode(key))


def make_pin_cookie(pin_id: int, code: str, purpose: str, user_id: Optional[str]) -> str:
    body = f"{int(pin_id)}:{code}:{purpose}:{user_id or '-'}:{int(time.time()) + PIN_TTL_SECONDS}"
    return _fernet().encrypt(body.encode()).decode()


def read_pin_cookie(value: Optional[str]) -> Optional[Tuple[int, str, str, Optional[str]]]:
    """(pin id, code, purpose, user id) for a genuine, unexpired cookie, else None."""
    try:
        parts = _fernet().decrypt((value or "").encode()).decode().split(":")
    except (InvalidToken, ValueError):
        return None
    if len(parts) != 5:
        return None
    try:
        pin_id, expiry = int(parts[0]), int(parts[4])
    except ValueError:
        return None
    if expiry < time.time() or parts[2] not in ("login", "link"):
        return None
    return pin_id, parts[1], parts[2], (None if parts[3] == "-" else parts[3])


# ---- account mapping --------------------------------------------------------

async def find_linked_user(db: AsyncSession, external_id: str) -> Optional[User]:
    return (await db.execute(select(User).where(
        User.auth_provider == PROVIDER, User.external_id == external_id))).scalar_one_or_none()


def _username_base(plex_username: str, external_id: str, provider: str = PROVIDER) -> str:
    base = re.sub(r"[^A-Za-z0-9._-]", "", plex_username or "")[:48]
    return base or f"{provider}{external_id}"[:48]


async def create_requester(db: AsyncSession, external_id: str, plex_username: str, email: str,
                           provider: str = PROVIDER) -> User:
    """A new requester (never an admin) with the request policy's default permissions and no
    password. Never reuses an existing username. Two racing sign-ins end with one row."""
    policy = await request_policy.get_policy(db)
    base = _username_base(plex_username, external_id, provider)
    for n in range(1, 50):
        name = base if n == 1 else f"{base}-{n}"
        if (await db.execute(select(User.id).where(User.username == name))).first():
            continue
        user = User(username=name, password_hash=None, role="user", is_active=True,
                    email=(email or None), permissions=policy["default_permissions"],
                    auth_provider=provider, external_id=external_id, must_change_password=False)
        db.add(user)
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            existing = (await db.execute(select(User).where(
                User.auth_provider == provider, User.external_id == external_id))).scalar_one_or_none()
            if existing is not None:
                return existing
            continue
        await db.refresh(user)
        logger.info("[PLEX_SIGNIN] created requester %s from a %s sign-in", user.username, provider)
        return user
    raise RuntimeError("could not pick a free username")
