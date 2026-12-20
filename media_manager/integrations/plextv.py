"""
plex.tv client for "Sign in with Plex" (PIN flow). Shares BaseHTTPClient's pooled client and
always sets a timeout. The user's Plex token is only ever sent in the X-Plex-Token header
(never in a URL) and never appears in an error message or a log line.
"""
import logging
from typing import Any, Dict, Optional, Set
from urllib.parse import urlencode

import httpx

from media_manager.integrations.base import BaseHTTPClient

logger = logging.getLogger(__name__)

PLEX_TV = "https://plex.tv"
PLEX_AUTH_APP = "https://app.plex.tv/auth"
PRODUCT = "Reelhouse"
TIMEOUT = 8.0


class PlexTvError(Exception):
    """plex.tv could not be reached or answered with something unusable."""


class PlexPinExpired(PlexTvError):
    """The PIN no longer exists at plex.tv (expired or already used)."""


class PlexTvClient(BaseHTTPClient):
    def __init__(self, client_identifier: str, http_client: Optional[httpx.AsyncClient] = None):
        super().__init__(http_client)
        self.client_identifier = client_identifier

    def _headers(self, token: Optional[str] = None) -> Dict[str, str]:
        h = {
            "Accept": "application/json",
            "X-Plex-Client-Identifier": self.client_identifier,
            "X-Plex-Product": PRODUCT,
        }
        if token:
            h["X-Plex-Token"] = token
        return h

    async def _request(self, method: str, path: str, *, token: Optional[str] = None,
                       params: Optional[dict] = None, expired_on_404: bool = False):
        try:
            async with self._client(timeout=TIMEOUT) as client:
                res = await client.request(method, f"{PLEX_TV}{path}", headers=self._headers(token),
                                           params=params, timeout=TIMEOUT)
        except httpx.HTTPError as e:
            # Only the exception class: its text can carry request details.
            logger.warning("plex.tv %s %s failed: %s", method, path.split("?")[0], type(e).__name__)
            raise PlexTvError("plex.tv is unreachable") from None
        if res.status_code == 404 and expired_on_404:
            raise PlexPinExpired()
        if res.status_code not in (200, 201):
            logger.warning("plex.tv %s %s answered %s", method, path.split("?")[0], res.status_code)
            raise PlexTvError(f"plex.tv answered {res.status_code}")
        try:
            return res.json()
        except ValueError:
            raise PlexTvError("plex.tv sent an unreadable answer") from None

    async def create_pin(self) -> Dict[str, Any]:
        """A strong PIN: {"id", "code"}. The code is the secret the user's browser presents to plex.tv."""
        body = await self._request("POST", "/api/v2/pins", params={"strong": "true"})
        if not isinstance(body, dict) or not body.get("id") or not body.get("code"):
            raise PlexTvError("plex.tv sent an unusable pin")
        return {"id": body["id"], "code": str(body["code"])}

    def auth_url(self, code: str) -> str:
        qs = urlencode({
            "clientID": self.client_identifier,
            "code": code,
            "context[device][product]": PRODUCT,
        })
        return f"{PLEX_AUTH_APP}#?{qs}"

    async def get_pin_token(self, pin_id: int, code: str) -> Optional[str]:
        """The user's token once they approved the PIN, None while it is still pending."""
        body = await self._request("GET", f"/api/v2/pins/{int(pin_id)}", params={"code": code},
                                   expired_on_404=True)
        token = body.get("authToken") if isinstance(body, dict) else None
        return token if isinstance(token, str) and token else None

    async def get_account(self, token: str) -> Dict[str, str]:
        body = await self._request("GET", "/api/v2/user", token=token)
        if not isinstance(body, dict):
            raise PlexTvError("plex.tv sent an unusable account")
        return {
            "id": str(body.get("id") or ""),
            "username": str(body.get("username") or body.get("title") or ""),
            "email": str(body.get("email") or ""),
        }

    async def get_server_ids(self, token: str) -> Set[str]:
        """machineIdentifiers of every server this account can reach."""
        body = await self._request("GET", "/api/v2/resources", token=token,
                                   params={"includeHttps": "1", "includeRelay": "1"})
        out: Set[str] = set()
        for r in body if isinstance(body, list) else []:
            if isinstance(r, dict) and "server" in str(r.get("provides") or "").split(",") and r.get("clientIdentifier"):
                out.add(str(r["clientIdentifier"]))
        return out

    async def delete_pin(self, pin_id: int) -> None:
        """Best effort: drop the PIN so it cannot be read again. Failure is not an error."""
        try:
            async with self._client(timeout=TIMEOUT) as client:
                await client.delete(f"{PLEX_TV}/api/v2/pins/{int(pin_id)}", headers=self._headers(), timeout=TIMEOUT)
        except httpx.HTTPError:
            pass
