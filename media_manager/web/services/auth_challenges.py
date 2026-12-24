"""
One-time codes for 2FA login and password reset, kept in the database so that any
portal replica can verify a code another replica issued.

A 6-digit code is only safe with a small guess budget and a short life: after
MAX_CODE_ATTEMPTS wrong guesses, or CODE_TTL_SECONDS, the temp_token is dropped and
the flow restarts. At most MAX_CODES_PER_WINDOW codes are issued per (flow, user) per
CODE_TTL_SECONDS, so re-requesting a token cannot reset the guess budget.

Storage never holds a secret: the row id is sha256(temp_token) and the code is kept as
HMAC-SHA256(JWT_SECRET, flow:id:code). Guesses are counted with an atomic UPDATE before
the comparison, so parallel guesses across replicas cannot exceed the budget; a correct
guess hands its attempt back. Rows are removed when used and, once expired, by a purge that runs at most once a minute.
"""
import hashlib
import hmac
import secrets
import time
from datetime import datetime, timedelta
from typing import Optional, Tuple

from fastapi import HTTPException
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from media_manager.config import JWT_SECRET
from media_manager.models import AuthChallenge, AuthChallengeIssue

CODE_TTL_SECONDS = 600
MAX_CODE_ATTEMPTS = 5
MAX_CODES_PER_WINDOW = 5
MAX_RESET_CODES_PER_DAY = 20
RESET_DAY_FLOW = "reset_day"
DAY_SECONDS = 24 * 60 * 60
MAX_LOGIN_FAILURES = 10  # wrong passwords per username per CODE_TTL_SECONDS


def new_code() -> str:
    return f"{100000 + secrets.randbelow(900000)}"


def hash_token(temp_token: str) -> str:
    return hashlib.sha256((temp_token or "").encode()).hexdigest()


def _code_hash(flow: str, token_id: str, code: str) -> str:
    msg = f"{flow}:{token_id}:{code}".encode()
    return hmac.new(JWT_SECRET.encode(), msg, hashlib.sha256).hexdigest()


# temp_token = 8 hex issue time + 24 hex nonce + 16 hex HMAC tag. A real token and a decoy
# (handed to unknown usernames, never stored) have the same shape and the same lifetime;
# only the tag, keyed by JWT_SECRET, tells them apart, and only the server can compute it.
# That lets a decoy fail like a real token with a wrong code without any database write.
def _tag(kind: str, body: str) -> str:
    return hmac.new(JWT_SECRET.encode(), f"tok:{kind}:{body}".encode(), hashlib.sha256).hexdigest()[:16]


def _make_token(kind: str, issued_at: Optional[int] = None) -> str:
    body = f"{int(time.time() if issued_at is None else issued_at):08x}{secrets.token_hex(12)}"
    return body + _tag(kind, body)


def decoy_token(issued_at: Optional[int] = None) -> str:
    """A temp_token for an unknown or ineligible user: no row, no database access."""
    return _make_token("d", issued_at)


def _classify(temp_token: str) -> Tuple[Optional[str], int]:
    """('r'|'d'|None, issue time). None means malformed or forged."""
    t = temp_token or ""
    if len(t) != 48 or any(c not in "0123456789abcdef" for c in t):
        return None, 0
    body, tag = t[:32], t[32:]
    for kind in ("r", "d"):
        if hmac.compare_digest(tag, _tag(kind, body)):
            return kind, int(body[:8], 16)
    return None, 0


_PURGE_EVERY_SECONDS = 60
_last_purge = float("-inf")


async def purge_expired(db: AsyncSession, force: bool = False) -> None:
    """Delete expired challenges and aged-out issue-log rows. At most once a minute per
    process unless forced (the log-retention leader tick forces it), so a request flood
    cannot turn into a stream of table-wide DELETEs on a shared SQLite file."""
    global _last_purge
    if not force and time.monotonic() - _last_purge < _PURGE_EVERY_SECONDS:
        return
    _last_purge = time.monotonic()
    now = datetime.utcnow()
    await db.execute(delete(AuthChallenge).where(AuthChallenge.expires_at <= now))
    await db.execute(delete(AuthChallengeIssue).where(
        AuthChallengeIssue.flow != RESET_DAY_FLOW,
        AuthChallengeIssue.issued_at < now - timedelta(seconds=CODE_TTL_SECONDS)))
    await db.execute(delete(AuthChallengeIssue).where(
        AuthChallengeIssue.flow == RESET_DAY_FLOW,
        AuthChallengeIssue.issued_at < now - timedelta(seconds=DAY_SECONDS)))
    await db.commit()


async def reserve(db: AsyncSession, flow: str, key: str, limit: int,
                  window_seconds: int = CODE_TTL_SECONDS) -> Optional[int]:
    """Count one event against `limit` per window. Returns the row id (pass it to release()
    if the event should not count after all), or None when the limit is already spent."""
    await purge_expired(db)
    now = datetime.utcnow()
    cutoff = now - timedelta(seconds=window_seconds)
    entry = AuthChallengeIssue(flow=flow, user_id=key, issued_at=now)
    db.add(entry)
    await db.flush()
    row_id = entry.id
    # Insert first, then count: two replicas racing can only over-deny, never over-allow.
    recent = (await db.execute(
        select(func.count()).select_from(AuthChallengeIssue).where(
            AuthChallengeIssue.flow == flow,
            AuthChallengeIssue.user_id == key,
            AuthChallengeIssue.issued_at >= cutoff,
        )
    )).scalar() or 0
    if recent > limit:
        await db.delete(entry)
        await db.commit()
        return None
    await db.commit()
    return row_id


async def release(db: AsyncSession, row_id: int) -> None:
    await db.execute(delete(AuthChallengeIssue).where(AuthChallengeIssue.id == row_id))
    await db.commit()


async def clear(db: AsyncSession, flow: str, key: str) -> None:
    """Forget every counted event for (flow, key)."""
    await db.execute(delete(AuthChallengeIssue).where(
        AuthChallengeIssue.flow == flow, AuthChallengeIssue.user_id == key))
    await db.commit()


def account_key(name: str) -> str:
    """Fixed-width key for any username (the column holds 36 characters)."""
    return hashlib.sha256((name or "").strip().lower().encode()).hexdigest()[:36]


async def reserve_password_attempt(db: AsyncSession, flow: str, name: str) -> int:
    """Reserve one password check; 429 once MAX_LOGIN_FAILURES wrong ones are on record.
    The caller release()s the row when the password was right."""
    row_id = await reserve(db, flow, account_key(name), MAX_LOGIN_FAILURES)
    if row_id is None:
        raise HTTPException(status_code=429, detail="Too many wrong passwords. Try again in a few minutes.",
                            headers={"Retry-After": str(CODE_TTL_SECONDS)})
    return row_id


async def issue_allowed(db: AsyncSession, flow: str, user_id: str) -> bool:
    """Record an issuance and say whether it is within the per-user rate limit."""
    row_id = await reserve(db, flow, user_id, MAX_CODES_PER_WINDOW)
    if row_id is None:
        return False
    if flow == "reset" and await reserve(db, RESET_DAY_FLOW, user_id, MAX_RESET_CODES_PER_DAY,
                                         DAY_SECONDS) is None:
        await release(db, row_id)
        return False
    return True


async def issue(db: AsyncSession, flow: str, user_id: str) -> Tuple[str, str]:
    """Store a fresh code for a real user and return (temp_token, code)."""
    await purge_expired(db)
    code = new_code()
    temp_token = _make_token("r")
    token_id = hash_token(temp_token)
    db.add(AuthChallenge(
        id=token_id, flow=flow, user_id=user_id, code_hash=_code_hash(flow, token_id, code),
        attempts=0, expires_at=datetime.utcnow() + timedelta(seconds=CODE_TTL_SECONDS),
    ))
    await db.commit()
    return temp_token, code


async def verify(db: AsyncSession, flow: str, temp_token: str, code: str,
                 invalid_detail: str, wrong_detail: str) -> str:
    """Return the user id if `code` matches; otherwise count the attempt and raise 400.
    The challenge is not consumed: call consume() once the action succeeds.

    Unknown, forged and expired tokens are answered with SELECTs only (no write, no
    commit). Decoys and spent budgets answer with `wrong_detail`, like a real token with a
    wrong code, so the response does not reveal whether the username exists."""
    kind, issued = _classify(temp_token)
    if kind is None or issued + CODE_TTL_SECONDS <= time.time():
        raise HTTPException(status_code=400, detail=invalid_detail)
    if kind == "d":
        hmac.compare_digest(_code_hash(flow, "decoy", ""), _code_hash(flow, "decoy", (code or "").strip()))
        raise HTTPException(status_code=400, detail=wrong_detail)
    token_id = hash_token(temp_token)
    now = datetime.utcnow()
    row = (await db.execute(select(AuthChallenge).where(
        AuthChallenge.id == token_id, AuthChallenge.flow == flow))).scalar_one_or_none()
    if row is None or row.expires_at <= now:
        raise HTTPException(status_code=400, detail=invalid_detail)
    if row.attempts >= MAX_CODE_ATTEMPTS:
        raise HTTPException(status_code=400, detail=wrong_detail)
    # Spend an attempt atomically before comparing, so parallel guesses (on any replica)
    # cannot exceed the budget.
    spent = await db.execute(
        update(AuthChallenge)
        .where(AuthChallenge.id == token_id, AuthChallenge.attempts < MAX_CODE_ATTEMPTS)
        .values(attempts=AuthChallenge.attempts + 1)
    )
    if spent.rowcount != 1:
        await db.commit()
        raise HTTPException(status_code=400, detail=wrong_detail)
    matches = hmac.compare_digest(row.code_hash, _code_hash(flow, token_id, (code or "").strip()))
    if not matches:
        await db.commit()
        raise HTTPException(status_code=400, detail=wrong_detail)
    user_id = row.user_id
    await db.execute(update(AuthChallenge).where(AuthChallenge.id == token_id)
                     .values(attempts=AuthChallenge.attempts - 1))
    await db.commit()
    return user_id


async def claim(db: AsyncSession, flow: str, temp_token: str,
                invalid_detail: str, wrong_detail: str) -> str:
    """Like verify() for flows whose proof is checked elsewhere (TOTP: the code is validated
    against the user's authenticator secret, not against a stored hash). Spends one guess
    from the token's budget atomically and returns the user id; the caller must then
    consume() the token on success. Decoys, forged and spent tokens fail as in verify()."""
    kind, issued = _classify(temp_token)
    if kind is None or issued + CODE_TTL_SECONDS <= time.time():
        raise HTTPException(status_code=400, detail=invalid_detail)
    if kind == "d":
        raise HTTPException(status_code=400, detail=wrong_detail)
    token_id = hash_token(temp_token)
    row = (await db.execute(select(AuthChallenge).where(
        AuthChallenge.id == token_id, AuthChallenge.flow == flow))).scalar_one_or_none()
    if row is None or row.expires_at <= datetime.utcnow():
        raise HTTPException(status_code=400, detail=invalid_detail)
    spent = await db.execute(
        update(AuthChallenge)
        .where(AuthChallenge.id == token_id, AuthChallenge.attempts < MAX_CODE_ATTEMPTS)
        .values(attempts=AuthChallenge.attempts + 1)
    )
    await db.commit()
    if spent.rowcount != 1:
        raise HTTPException(status_code=400, detail=wrong_detail)
    return row.user_id


async def consume(db: AsyncSession, temp_token: str) -> bool:
    """Delete the challenge. True for exactly one caller, even across replicas."""
    res = await db.execute(delete(AuthChallenge).where(AuthChallenge.id == hash_token(temp_token)))
    await db.commit()
    return res.rowcount == 1
