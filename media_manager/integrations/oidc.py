"""
OpenID Connect back-channel calls and ID token checks for "Sign in with OIDC".

- The issuer URL is the admin's setting, never anything from a request or a token. Discovery,
  the token endpoint and the JWKS are fetched only over https and never through a redirect
  (a redirect would forward the client secret or the authorization code to another host, or
  point the portal at an internal address), so any 3xx is an error.
- The client secret goes only in the token request and is never logged. Error text never carries
  request details. The access token the provider returns is ignored and dropped.
- The ID token is checked with PyJWT: algorithm pinned to RS256 or ES256 (so `none` and HMAC
  confusion are refused), signature against the JWKS the issuer publishes, then iss, aud, exp
  and nonce.
"""
import base64
import hmac
import logging
import time
from typing import Dict, Optional, Tuple
from urllib.parse import urlencode, urlsplit

import httpx
import jwt

from media_manager.integrations.base import BaseHTTPClient

logger = logging.getLogger(__name__)

TIMEOUT = 8.0
ALLOWED_ALGS = ("RS256", "ES256")
CACHE_TTL = 600.0
# A key id the cached JWKS does not know triggers one refetch, but not more often than this,
# so a stream of forged tokens cannot make the portal hammer the provider.
JWKS_REFETCH_MIN = 60.0
LEEWAY = 60
MAX_BODY = 256 * 1024

_cache: Dict[str, Tuple[float, dict]] = {}


class OIDCError(Exception):
    """The provider could not be reached or answered with something unusable."""


class OIDCTokenInvalid(OIDCError):
    """The ID token failed a check."""


def clear_cache() -> None:
    _cache.clear()


def is_https_url(value) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parts = urlsplit(value)
    except ValueError:
        return False
    return parts.scheme == "https" and bool(parts.hostname) and not parts.fragment and not parts.username


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


class OIDCClient(BaseHTTPClient):
    def __init__(self, issuer: str, client_id: str, client_secret: str,
                 http_client: Optional[httpx.AsyncClient] = None):
        super().__init__(http_client)
        self.issuer = issuer
        self.client_id = client_id
        self._secret = client_secret

    # ---- fetching -----------------------------------------------------------

    async def _request(self, method: str, url: str, **kw) -> dict:
        if not is_https_url(url):
            raise OIDCError("endpoint is not an https URL")
        try:
            async with self._client(timeout=TIMEOUT) as client:
                res = await client.request(method, url, timeout=TIMEOUT, follow_redirects=False, **kw)
        except httpx.HTTPError as e:
            # Only the exception class: its text can carry request details.
            logger.warning("OIDC provider request failed: %s", type(e).__name__)
            raise OIDCError("provider is unreachable") from None
        if 300 <= res.status_code < 400:
            logger.warning("OIDC provider answered a redirect (%s)", res.status_code)
            raise OIDCError("provider answered with a redirect")
        if res.status_code != 200:
            logger.warning("OIDC provider answered %s", res.status_code)
            raise OIDCError(f"provider answered {res.status_code}")
        if len(res.content) > MAX_BODY:
            raise OIDCError("provider answer is too large")
        try:
            body = res.json()
        except ValueError:
            raise OIDCError("provider sent an unreadable answer") from None
        if not isinstance(body, dict):
            raise OIDCError("provider sent an unexpected answer")
        return body

    async def discovery(self) -> dict:
        """The discovery document of the configured issuer, cached. Its issuer must equal ours
        and the endpoints we use must be https."""
        key = f"disc:{self.issuer}"
        hit = _cache.get(key)
        if hit and hit[0] > time.monotonic():
            return hit[1]
        url = self.issuer.rstrip("/") + "/.well-known/openid-configuration"
        doc = await self._request("GET", url, headers={"Accept": "application/json"})
        if doc.get("issuer") != self.issuer:
            raise OIDCError("discovery document is for a different issuer")
        for field in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
            if not is_https_url(doc.get(field)):
                raise OIDCError(f"discovery document has no usable {field}")
        _cache[key] = (time.monotonic() + CACHE_TTL, doc)
        return doc

    async def _jwks(self, uri: str, force: bool = False) -> dict:
        key = f"jwks:{uri}"
        hit = _cache.get(key)
        now = time.monotonic()
        if hit and not force and hit[0] > now:
            return hit[1]
        if hit and force and now - (hit[0] - CACHE_TTL) < JWKS_REFETCH_MIN:
            return hit[1]
        doc = await self._request("GET", uri, headers={"Accept": "application/json"})
        if not isinstance(doc.get("keys"), list):
            raise OIDCError("JWKS has no keys")
        _cache[key] = (now + CACHE_TTL, doc)
        return doc

    async def authorization_url(self, params: Dict[str, str]) -> str:
        base = (await self.discovery())["authorization_endpoint"]
        return base + ("&" if "?" in base else "?") + urlencode(params)

    async def exchange_code(self, code: str, redirect_uri: str, verifier: str) -> str:
        """Trade the authorization code for an ID token. Returns the raw id_token string."""
        doc = await self.discovery()
        data = {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri,
                "code_verifier": verifier}
        headers = {"Accept": "application/json"}
        methods = doc.get("token_endpoint_auth_methods_supported")
        auth = None
        if isinstance(methods, list) and "client_secret_post" not in methods and "client_secret_basic" in methods:
            auth = httpx.BasicAuth(self.client_id, self._secret)
        else:
            data["client_id"] = self.client_id
            data["client_secret"] = self._secret
        body = await self._request("POST", doc["token_endpoint"], data=data, headers=headers, auth=auth)
        token = body.get("id_token")
        if not isinstance(token, str) or not token:
            raise OIDCError("provider did not return an ID token")
        return token

    # ---- ID token -----------------------------------------------------------

    async def verify_id_token(self, token: str, nonce: str) -> dict:
        """Claims of a valid ID token for this client and nonce, else OIDCTokenInvalid."""
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise OIDCTokenInvalid("unreadable token") from None
        alg = header.get("alg")
        if alg not in ALLOWED_ALGS:
            raise OIDCTokenInvalid("token algorithm is not allowed")
        kid = header.get("kid")
        uri = (await self.discovery())["jwks_uri"]
        key = self._pick_key(await self._jwks(uri), kid, alg)
        if key is None:
            key = self._pick_key(await self._jwks(uri, force=True), kid, alg)
        if key is None:
            raise OIDCTokenInvalid("no matching signing key")
        try:
            claims = jwt.decode(token, key, algorithms=[alg], audience=self.client_id, issuer=self.issuer,
                                leeway=LEEWAY, options={"require": ["exp", "iss", "aud", "sub"]})
        except jwt.PyJWTError:
            raise OIDCTokenInvalid("token failed validation") from None
        aud = claims.get("aud")
        if isinstance(aud, list) and len(aud) > 1 and claims.get("azp") != self.client_id:
            raise OIDCTokenInvalid("token authorized party mismatch")
        got = claims.get("nonce")
        if not isinstance(got, str) or not hmac.compare_digest(got.encode(), nonce.encode()):
            raise OIDCTokenInvalid("nonce mismatch")
        sub = claims.get("sub")
        if not isinstance(sub, str) or not sub or len(sub) > 128:
            raise OIDCTokenInvalid("token has no usable subject")
        return claims

    @staticmethod
    def _pick_key(jwks: dict, kid, alg: str):
        keys = [k for k in jwks.get("keys", []) if isinstance(k, dict)]
        if kid is not None:
            keys = [k for k in keys if k.get("kid") == kid]
        elif len(keys) != 1:
            return None
        for k in keys:
            if k.get("use", "sig") != "sig":
                continue
            if k.get("alg") not in (None, alg):
                continue
            if k.get("kty") != ("RSA" if alg == "RS256" else "EC"):
                continue
            try:
                return jwt.PyJWK(k).key
            except jwt.PyJWTError:
                continue
        return None
