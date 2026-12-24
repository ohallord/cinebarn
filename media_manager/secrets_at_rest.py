"""Encryption of integration keys, tokens and the SMTP password in integration_configs.

The column type does the work, so readers and writers see plaintext. A stored value is
"enc:v1:" + a Fernet token under a key derived (HKDF-SHA256) from JWT_SECRET.

- A value without the prefix is a row from an older release and reads as it is.
  `encrypt_stored_secrets` rewrites those. Only the web app calls it: the host watcher
  shares the database but not necessarily the key.
- A value that does not decrypt (JWT_SECRET lost or changed) reads as an empty
  `UnreadableSecret`. The ciphertext stays until a new key is saved, so putting the old
  JWT_SECRET back recovers it.
- Without a persistent JWT_SECRET nothing is encrypted: it would be lost at restart.
"""
import base64
import logging

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import Text, text
from sqlalchemy.types import TypeDecorator

from media_manager import config

logger = logging.getLogger(__name__)

PREFIX = "enc:v1:"
_warned = False


class UnreadableSecret(str):
    """Empty, so every reader treats the integration as not configured."""


def _fernet() -> Fernet:
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"reelhouse-integration-secret-v1"
               ).derive(config.JWT_SECRET.encode())
    return Fernet(base64.urlsafe_b64encode(key))


def seal(value: str) -> str:
    if not value:
        return value
    if not config.JWT_SECRET_PERSISTENT:
        logger.warning("Integration secret stored unencrypted: set JWT_SECRET to a persistent value.")
        return value
    # An older release's admin form can send the ciphertext back: keep it as it is.
    if value.startswith(PREFIX) and not isinstance(unseal(value), UnreadableSecret):
        return value
    return PREFIX + _fernet().encrypt(value.encode()).decode()


def unseal(stored: str) -> str:
    if not stored.startswith(PREFIX):
        return stored
    try:
        return _fernet().decrypt(stored[len(PREFIX):].encode()).decode()
    except InvalidToken:
        global _warned
        if not _warned:
            _warned = True
            logger.warning("A saved integration secret cannot be decrypted: this process's JWT_SECRET "
                           "is not the one it was saved with.")
        return UnreadableSecret()


class EncryptedSecret(TypeDecorator):
    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return None if value is None else seal(value)

    def process_result_value(self, value, dialect):
        return None if value is None else unseal(value)


def _encrypt_rows(conn) -> int:
    """Raw SQL, so the column type does not apply. Safe to repeat and to race."""
    rows = conn.execute(text("SELECT id, service_name, api_key_encrypted FROM integration_configs")).fetchall()
    if conn.dialect.name == "sqlite":
        conn.execute(text("PRAGMA secure_delete = ON"))  # zero the freed plaintext
    changed = 0
    for row_id, service, stored in rows:
        if not stored:
            continue
        if stored.startswith(PREFIX):
            if isinstance(unseal(stored), UnreadableSecret):
                logger.error(f"Cannot decrypt the saved {service} secret: JWT_SECRET changed. "
                             "Enter it again in Admin, or restore the old JWT_SECRET.")
            continue
        changed += conn.execute(
            text("UPDATE integration_configs SET api_key_encrypted = :new WHERE id = :id AND api_key_encrypted = :old"),
            {"new": seal(stored), "id": row_id, "old": stored}).rowcount
    return changed


async def encrypt_stored_secrets() -> int:
    """Encrypt plaintext rows left by older releases. Returns how many were rewritten."""
    from media_manager.database import async_engine
    if not config.JWT_SECRET_PERSISTENT:
        logger.warning("Integration secrets are not encrypted: set JWT_SECRET to a persistent value.")
        return 0
    async with async_engine.begin() as conn:
        changed = await conn.run_sync(_encrypt_rows)
    if changed:
        logger.info(f"Encrypted {changed} stored integration secret(s).")
    return changed
