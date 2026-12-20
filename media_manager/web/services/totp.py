"""
Authenticator-app sign-in (TOTP, RFC 6238) helpers.

- Codes: HMAC-SHA1, 30 s steps, 6 digits (the format every authenticator app supports),
  checked in constant time over a window of +-1 step. The matched step must be newer than
  the user's stored totp_last_step, so a code can be used once.
- Secrets: 160 random bits, stored Fernet-encrypted under a key derived (HKDF-SHA256) from
  JWT_SECRET, which every replica already shares. The database never holds the base32 text.
- Recovery codes: 10 single-use codes; only an HMAC-SHA256 under JWT_SECRET is stored.
- Failure lockout: failed attempts are rows in auth_challenge_issues (flow "totp_fail"), so
  the count is shared by every replica and expires with the table's normal purge.
- Policy: `require_totp_for_admins` (and the Plex, Jellyfin and Emby sign-in settings) live in IntegrationConfig.extra_json (service
  "auth_policy"), the same generic-settings pattern as request_policy. Default off.
"""
import base64
import hashlib
import hmac
import json
import secrets
import struct
import time
from datetime import datetime, timedelta
from typing import Dict, List, Optional
from urllib.parse import quote

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi import HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from media_manager import config
from media_manager.config import JWT_SECRET
from media_manager.models import AuthChallengeIssue, IntegrationConfig

STEP_SECONDS = 30
DIGITS = 6
WINDOW = 1                 # accept the previous, current and next step
RECOVERY_CODE_COUNT = 10
MAX_FAILURES = 5           # wrong codes per user ...
LOCKOUT_SECONDS = 300      # ... inside this window lock TOTP attempts
PAD_SECONDS = 0.3          # a code check never answers faster than this
FAIL_FLOW = "totp_fail"
POLICY_SERVICE = "auth_policy"
ISSUER = "Reelhouse"

_now = time.time


def hotp(secret: bytes, counter: int, digits: int = DIGITS) -> str:
    mac = hmac.new(secret, struct.pack(">Q", counter), hashlib.sha1).digest()
    off = mac[-1] & 0x0F
    value = (struct.unpack(">I", mac[off:off + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(value).zfill(digits)


def totp_at(secret: bytes, t: float, digits: int = DIGITS) -> str:
    return hotp(secret, int(t) // STEP_SECONDS, digits)


def generate_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode()


def match_step(secret_b32: str, code: Optional[str], now: Optional[float] = None) -> Optional[int]:
    """The time step `code` is valid for (within the window), or None. Every candidate step
    is compared, in constant time, so the result does not depend on which one matched."""
    code = (code or "").strip().replace(" ", "")
    if len(code) != DIGITS or not code.isascii() or not code.isdigit():
        return None
    secret = base64.b32decode(secret_b32)
    current = int((_now() if now is None else now)) // STEP_SECONDS
    found = None
    for step in range(current - WINDOW, current + WINDOW + 1):
        if hmac.compare_digest(hotp(secret, step), code):
            found = step
    return found


KEY_NOT_PERSISTENT_MSG = "Set JWT_SECRET to a persistent value before enabling authenticator apps"
UNUSABLE_MSG = ("Authenticator sign-in is unavailable because the server key changed or is not persistent. "
                "Ask an administrator to run `totp-reset` for your account.")


def key_is_persistent() -> bool:
    """False when JWT_SECRET is the random in-memory fallback (lost on restart)."""
    return bool(config.JWT_SECRET_PERSISTENT)


def ensure_key_persistent_for_enrol() -> None:
    if not key_is_persistent():
        raise HTTPException(status_code=409, detail=KEY_NOT_PERSISTENT_MSG)


def ensure_usable(user) -> None:
    """Fail closed (503) for a TOTP user whose secret or recovery codes cannot be checked:
    the key is not persistent, or the stored secret does not decrypt with the current key.
    Nothing is counted as a wrong code in that state."""
    if not key_is_persistent():
        raise HTTPException(status_code=503, detail=UNUSABLE_MSG)
    if user.totp_secret_enc:
        try:
            decrypt_secret(user.totp_secret_enc)
        except ValueError:
            raise HTTPException(status_code=503, detail=UNUSABLE_MSG)


def _fernet() -> Fernet:
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"reelhouse-totp-secret-v1"
               ).derive(JWT_SECRET.encode())
    return Fernet(base64.urlsafe_b64encode(key))


def encrypt_secret(secret_b32: str) -> str:
    return _fernet().encrypt(secret_b32.encode()).decode()


def decrypt_secret(token: str) -> str:
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken:
        raise ValueError("TOTP secret cannot be decrypted with the current JWT_SECRET")


def otpauth_uri(secret_b32: str, username: str, issuer: str = ISSUER) -> str:
    label = f"{quote(issuer, safe='')}:{quote(username, safe='')}"
    return f"otpauth://totp/{label}?secret={secret_b32}&issuer={quote(issuer, safe='')}&algorithm=SHA1&digits={DIGITS}&period={STEP_SECONDS}"


def qr_data_uri(uri: str) -> str:
    """The QR code as an SVG data URI, drawn on the server (no client library, no CDN)."""
    import segno
    return segno.make(uri, error="m").svg_data_uri(scale=6, border=2, dark="#000000", light="#ffffff")


# ---- recovery codes ---------------------------------------------------------

_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # no look-alikes (i, l, o, 0, 1)


def new_recovery_codes(count: int = RECOVERY_CODE_COUNT) -> List[str]:
    out: List[str] = []
    while len(out) < count:
        raw = "".join(secrets.choice(_ALPHABET) for _ in range(10))
        code = f"{raw[:5]}-{raw[5:]}"
        if code not in out:
            out.append(code)
    return out


def hash_recovery_code(code: str) -> str:
    norm = "".join(c for c in (code or "").lower() if c.isalnum())
    return hmac.new(JWT_SECRET.encode(), f"recovery:{norm}".encode(), hashlib.sha256).hexdigest()


# ---- failure lockout --------------------------------------------------------

async def _recent_failures(db: AsyncSession, user_id: str) -> int:
    cutoff = datetime.utcnow() - timedelta(seconds=LOCKOUT_SECONDS)
    return (await db.execute(select(func.count()).select_from(AuthChallengeIssue).where(
        AuthChallengeIssue.flow == FAIL_FLOW, AuthChallengeIssue.user_id == user_id,
        AuthChallengeIssue.issued_at >= cutoff))).scalar() or 0


async def begin_attempt(db: AsyncSession, user_id: str) -> int:
    """Reserve one code attempt before checking the code: insert the row, commit, then count.
    Concurrent requests each see their own row in the count, so at most MAX_FAILURES attempts
    are ever let through (a race can only over-deny). A rejected request removes its row.
    Returns the row id; the caller keeps it for a wrong code and calls refund_attempt on success."""
    row = AuthChallengeIssue(flow=FAIL_FLOW, user_id=user_id, issued_at=datetime.utcnow())
    db.add(row)
    await db.flush()
    row_id = row.id
    await db.commit()
    if await _recent_failures(db, user_id) > MAX_FAILURES:
        await refund_attempt(db, row_id)
        raise HTTPException(status_code=429, detail="Too many wrong codes. Try again in a few minutes.",
                            headers={"Retry-After": str(LOCKOUT_SECONDS)})
    return row_id


async def refund_attempt(db: AsyncSession, row_id: int) -> None:
    await db.execute(delete(AuthChallengeIssue).where(AuthChallengeIssue.id == row_id))
    await db.commit()


async def record_failure(db: AsyncSession, user_id: str) -> None:
    db.add(AuthChallengeIssue(flow=FAIL_FLOW, user_id=user_id, issued_at=datetime.utcnow()))
    await db.commit()


# ---- policy -----------------------------------------------------------------

POLICY_DEFAULTS = {
    "require_totp_for_admins": False,
    "require_totp_for_external": False,   # ask for the authenticator app after a Plex sign-in too
    "plex_signin_enabled": False,
    "plex_signin_mode": "link_only",      # or "auto_create"
    "jellyfin_signin_enabled": False,
    "jellyfin_signin_mode": "link_only",
    "emby_signin_enabled": False,
    "emby_signin_mode": "link_only",
    "oidc_signin_enabled": False,
    "oidc_signin_mode": "link_only",
}
PLEX_MODES = ("link_only", "auto_create")


def _normalize_policy(raw) -> Dict[str, object]:
    raw = raw if isinstance(raw, dict) else {}
    out: Dict[str, object] = dict(POLICY_DEFAULTS)
    for key in ("require_totp_for_admins", "require_totp_for_external", "plex_signin_enabled",
                "jellyfin_signin_enabled", "emby_signin_enabled", "oidc_signin_enabled"):
        out[key] = raw.get(key) is True
    for key in ("plex_signin_mode", "jellyfin_signin_mode", "emby_signin_mode", "oidc_signin_mode"):
        if raw.get(key) in PLEX_MODES:
            out[key] = raw[key]
    return out


async def _policy_row(db: AsyncSession):
    return (await db.execute(select(IntegrationConfig).where(
        IntegrationConfig.service_name == POLICY_SERVICE))).scalar_one_or_none()


async def get_policy(db: AsyncSession) -> Dict[str, object]:
    cfg = await _policy_row(db)
    raw = {}
    if cfg is not None and cfg.extra_json:
        try:
            raw = json.loads(cfg.extra_json)
        except ValueError:
            raw = {}
    return _normalize_policy(raw)


async def save_policy(db: AsyncSession, require_totp_for_admins: Optional[bool] = None, **updates) -> Dict[str, object]:
    """Merge `updates` into the stored policy; keys not named keep their value."""
    cfg = await _policy_row(db)
    merged = await get_policy(db)
    updates["require_totp_for_admins"] = require_totp_for_admins
    merged.update({k: v for k, v in updates.items() if k in POLICY_DEFAULTS and v is not None})
    merged = _normalize_policy(merged)
    if cfg is None:
        cfg = IntegrationConfig(service_name=POLICY_SERVICE, api_url="", api_key_encrypted="",
                                enabled=True, status="HEALTHY")
        db.add(cfg)
    cfg.extra_json = json.dumps(merged)
    await db.commit()
    return merged


async def enrol_required(db: AsyncSession, user) -> bool:
    if getattr(user, "role", None) != "admin" or getattr(user, "totp_enabled", False):
        return False
    return (await get_policy(db))["require_totp_for_admins"]
