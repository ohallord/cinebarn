"""
Credential check against a Jellyfin or Emby server for "Sign in with Jellyfin / Emby".

Both servers answer `POST /Users/AuthenticateByName` with the account and a fresh access
token. The server URL is the admin-configured integration URL, never anything from a
request. The user's password goes only in the JSON body, never in a URL. The access token is
used once, to close the session it opened, and is never returned, stored or logged. Redirects are never
followed (they would forward the password or token). Error text never carries request details
(they can contain the password).
"""
import logging
import re
from typing import Dict, Optional

import httpx

from media_manager.integrations.base import BaseHTTPClient

logger = logging.getLogger(__name__)

TIMEOUT = 8.0
# Jellyfin and Emby both use a 32 digit hex guid (sometimes dashed). Anything else is refused,
# so an odd upstream value never becomes an account key.
_ID_RE = re.compile(r"^[0-9A-Fa-f][0-9A-Fa-f-]{7,63}$")
_AUTH_HEADER = 'MediaBrowser Client="Reelhouse", Device="Reelhouse portal", DeviceId="reelhouse-portal", Version="1"'


class MediaAuthError(Exception):
    """The server could not be reached or answered with something unusable."""


class MediaAuthInvalid(MediaAuthError):
    """The server said the username or password is wrong, or the account is disabled."""


def _clean_name(value) -> str:
    return re.sub(r"[^\w .@+-]", "", value if isinstance(value, str) else "")[:64]


class MediaAuthClient(BaseHTTPClient):
    def __init__(self, api_url: str, http_client: Optional[httpx.AsyncClient] = None):
        super().__init__(http_client)
        self.api_url = api_url.rstrip("/")

    async def authenticate(self, username: str, password: str) -> Dict[str, str]:
        """{"id", "name"} for valid credentials. Raises MediaAuthInvalid or MediaAuthError."""
        headers = {"X-Emby-Authorization": _AUTH_HEADER, "Accept": "application/json"}
        try:
            async with self._client(timeout=TIMEOUT) as client:
                res = await client.post(f"{self.api_url}/Users/AuthenticateByName", headers=headers,
                                        json={"Username": username, "Pw": password}, timeout=TIMEOUT,
                                        follow_redirects=False)
                if 300 <= res.status_code < 400:
                    # Never follow: a 307/308 would resend the password to another host.
                    logger.warning("Media server sign-in check answered a redirect (%s)", res.status_code)
                    raise MediaAuthError("server answered with a redirect")
                if res.status_code in (400, 401, 403):
                    raise MediaAuthInvalid()
                if res.status_code != 200:
                    logger.warning("Media server sign-in check answered %s", res.status_code)
                    raise MediaAuthError(f"server answered {res.status_code}")
                try:
                    body = res.json()
                except ValueError:
                    raise MediaAuthError("server sent an unreadable answer") from None
                account = self._account(body)
                await self._logout(client, body.get("AccessToken"))
                return account
        except MediaAuthError:
            raise
        except httpx.HTTPError as e:
            # Only the exception class: its text can carry request details.
            logger.warning("Media server sign-in check failed: %s", type(e).__name__)
            raise MediaAuthError("server is unreachable") from None

    @staticmethod
    def _account(body) -> Dict[str, str]:
        user = body.get("User") if isinstance(body, dict) else None
        uid = user.get("Id") if isinstance(user, dict) else None
        if not isinstance(uid, str) or not _ID_RE.match(uid):
            raise MediaAuthError("server did not return a usable account id")
        sid = body.get("ServerId")
        if not isinstance(sid, str) or not _ID_RE.match(sid):
            raise MediaAuthError("server did not return a usable server id")
        return {"id": uid.lower(), "name": _clean_name(user.get("Name")), "server_id": sid.lower()}

    async def _logout(self, client, token) -> None:
        """Best effort: end the session this check opened. The token travels in a header."""
        if not isinstance(token, str) or not token:
            return
        try:
            # Not followed: a redirect would carry the token header to another host.
            await client.post(f"{self.api_url}/Sessions/Logout", timeout=TIMEOUT, follow_redirects=False,
                              headers={"X-Emby-Authorization": _AUTH_HEADER, "X-Emby-Token": token})
        except httpx.HTTPError:
            pass
