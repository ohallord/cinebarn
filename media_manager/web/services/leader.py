"""
Leader election for the background schedulers, so several portal replicas do not
each run the weekly sync, the housekeeping sweep or the notification emails.

On Postgres each scheduler has a session-level advisory lock (`pg_try_advisory_lock`)
with a stable key. The winner holds it on a dedicated connection (outside the request
pool) for as long as it lives; Postgres drops the lock when that connection or process
dies. Every tick the loops call `leadership(name)` again, so:
  - the leader re-checks that its connection is still alive and keeps leading;
  - a non-leader retries the lock and takes over after the holder goes away.
On SQLite (single replica by design) every caller is the leader.

    async with leadership("log_retention") as is_leader:
        if is_leader:
            await run_sweep()

`hold=False` is for one-off jobs (admin-triggered): the lock is released on exit.
"""
import hashlib
import logging
from contextlib import asynccontextmanager
from typing import Any, Dict, Optional

from media_manager.database import USE_POSTGRES

logger = logging.getLogger(__name__)

# A replica that is not the leader re-checks the lock this often, so a long-interval
# scheduler (weekly sync) still fails over within minutes instead of a full interval.
NON_LEADER_RETRY_SECONDS = 300

KEEPALIVE_SETTINGS = {
    "tcp_keepalives_idle": "30",
    "tcp_keepalives_interval": "10",
    "tcp_keepalives_count": "3",
}

_KEY_PREFIX = "media-manager:leader:"


def lock_key(name: str) -> int:
    """Stable signed 64-bit advisory-lock key for a scheduler name."""
    digest = hashlib.sha256((_KEY_PREFIX + name).encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


class AlwaysLeaderBackend:
    """SQLite / single replica: there is nobody to contend with."""

    async def try_acquire(self, key: int) -> Any:
        return key

    async def is_alive(self, handle: Any) -> bool:
        return True

    async def release(self, handle: Any) -> None:
        return None


class _PgHandle:
    def __init__(self, conn, key: int):
        self.conn = conn
        self.key = key


class PostgresAdvisoryBackend:
    """Session-level advisory locks, each on its own connection from a NullPool engine."""

    def __init__(self, uri: str):
        from sqlalchemy.ext.asyncio import create_async_engine
        from sqlalchemy.pool import NullPool
        # NullPool: lock connections never enter (or starve) the request pool, and
        # closing one really closes the socket, which is what releases the lock.
        # TCP keepalives are set as server-side session options, so Postgres itself notices
        # a client that vanished without closing the socket (pod killed, network cut) and
        # ends the session, which frees the lock, in about idle + interval * count = 60 s.
        # Session-level locks need a session-mode (or direct) connection: a transaction-mode
        # PgBouncer would hand the lock to a different backend and is unsupported.
        self._engine = create_async_engine(
            uri, poolclass=NullPool, echo=False,
            connect_args={"server_settings": dict(KEEPALIVE_SETTINGS)},
        )

    async def try_acquire(self, key: int) -> Optional[_PgHandle]:
        from sqlalchemy import text
        conn = await self._engine.connect()
        try:
            conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
            got = (await conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": key})).scalar()
        except BaseException:
            await self._close(conn)
            raise
        if not got:
            await self._close(conn)
            return None
        return _PgHandle(conn, key)

    async def is_alive(self, handle: _PgHandle) -> bool:
        from sqlalchemy import text
        try:
            await handle.conn.execute(text("SELECT 1"))
            return True
        except Exception:
            await self._close(handle.conn)
            return False

    async def release(self, handle: _PgHandle) -> None:
        from sqlalchemy import text
        try:
            await handle.conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": handle.key})
        except Exception:
            pass  # closing the connection below releases it anyway
        await self._close(handle.conn)

    @staticmethod
    async def _close(conn) -> None:
        try:
            await conn.close()
        except Exception:
            pass


class Leader:
    def __init__(self, backend):
        self.backend = backend
        self._held: Dict[str, Any] = {}

    @asynccontextmanager
    async def leadership(self, name: str, hold: bool = True):
        key = lock_key(name)
        is_leader = False
        handle = self._held.get(name)
        try:
            if handle is not None and not await self.backend.is_alive(handle):
                logger.warning(f"[LEADER] Lost leadership of '{name}'")
                self._held.pop(name, None)
                handle = None
            if handle is None:
                handle = await self.backend.try_acquire(key)
                if handle is not None:
                    logger.info(f"[LEADER] This replica now leads '{name}'")
                    if hold:
                        self._held[name] = handle
            is_leader = handle is not None
        except Exception as e:
            logger.error(f"[LEADER] Lock check for '{name}' failed; skipping this tick: {e}")
            handle, is_leader = None, False
        try:
            yield is_leader
        finally:
            if is_leader and not hold:
                await self.backend.release(handle)

    async def still_leader(self, name: str) -> bool:
        """For long job bodies, between batches: is the lock this replica acquired for
        `name` still alive? False if it was never held or has been lost."""
        handle = self._held.get(name)
        if handle is None:
            return False
        try:
            alive = await self.backend.is_alive(handle)
        except Exception:
            alive = False
        if not alive:
            logger.warning(f"[LEADER] Lost leadership of '{name}'")
            self._held.pop(name, None)
        return alive

    async def release(self, name: str) -> None:
        handle = self._held.pop(name, None)
        if handle is not None:
            await self.backend.release(handle)

    async def release_all(self) -> None:
        for name in list(self._held):
            await self.release(name)


_leader: Optional[Leader] = None


def get_leader() -> Leader:
    global _leader
    if _leader is None:
        if USE_POSTGRES:
            from media_manager.config import POSTGRES_URI
            _leader = Leader(PostgresAdvisoryBackend(POSTGRES_URI))
        else:
            _leader = Leader(AlwaysLeaderBackend())
    return _leader


def set_leader(leader: Optional[Leader]) -> None:
    """Test hook: install (or clear, with None) the process-wide Leader."""
    global _leader
    _leader = leader


def leadership(name: str, hold: bool = True):
    return get_leader().leadership(name, hold=hold)


async def still_leader(name: str) -> bool:
    return await get_leader().still_leader(name)


async def release_all() -> None:
    if _leader is not None:
        await _leader.release_all()
