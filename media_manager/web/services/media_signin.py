"""
Sign in with Jellyfin or Emby: configuration checks and account mapping.

- The server URL is the existing `jellyfin` / `emby` IntegrationConfig row (admin-set). It is
  never taken from a request, so a caller cannot point the portal at another host.
- The admin switch and mode live in the `auth_policy` settings row, per provider.
- The user's media-server password is checked once by the server and dropped. Nothing about it
  (or the access token the server issues) is stored or logged.
- Accounts are matched on the server's stable user id (users.auth_provider + users.external_id),
  never on a username.
- A link is also bound to the ServerId of the server that vouched for it (users.external_server_id).
  It signs in only while that equals the configured server's ServerId; NULL never matches, so
  the user relinks (after an admin points the integration at another server).
"""
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from media_manager.integrations.media_auth import MediaAuthClient
from media_manager.models import IntegrationConfig, User
from media_manager.web.services import totp

PROVIDERS = ("jellyfin", "emby")


async def config(db: AsyncSession, provider: str) -> Optional[IntegrationConfig]:
    if provider not in PROVIDERS:
        return None
    cfg = (await db.execute(select(IntegrationConfig).where(IntegrationConfig.service_name == provider))).scalar_one_or_none()
    if cfg is None or not cfg.enabled or not cfg.api_url:
        return None
    return cfg


async def configured(db: AsyncSession, provider: str) -> bool:
    return await config(db, provider) is not None


async def signin_enabled(db: AsyncSession, provider: str) -> bool:
    return bool((await totp.get_policy(db))[f"{provider}_signin_enabled"]) and await configured(db, provider)


async def mode(db: AsyncSession, provider: str) -> str:
    return (await totp.get_policy(db))[f"{provider}_signin_mode"]


def auth_client(cfg: IntegrationConfig) -> MediaAuthClient:
    from media_manager.web.api import integrations as integrations_module
    return MediaAuthClient(cfg.api_url, http_client=getattr(integrations_module, "SHARED_HTTP_CLIENT", None))


async def find_linked_user(db: AsyncSession, provider: str, external_id: str) -> Optional[User]:
    return (await db.execute(select(User).where(
        User.auth_provider == provider, User.external_id == external_id))).scalar_one_or_none()


def link_matches_server(user: User, server_id: str) -> bool:
    return bool(user.external_server_id) and user.external_server_id == server_id
