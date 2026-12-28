import logging
import os
from sqlalchemy import create_engine
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import declarative_base, sessionmaker
from media_manager.config import POSTGRES_URI, SYNC_POSTGRES_URI, DB_PATH

logger = logging.getLogger(__name__)

Base = declarative_base()

# Check if PostgreSQL is explicitly configured or if fallback SQLite should be used
def _use_postgres(requested: bool, uri: str) -> bool:
    if not requested:
        return False
    if not uri:
        raise RuntimeError("USE_POSTGRES=true requires POSTGRES_URI")
    return "postgresql" in uri


USE_POSTGRES = _use_postgres(os.getenv("USE_POSTGRES", "false").lower() in ["true", "1", "yes"], POSTGRES_URI)

if USE_POSTGRES:
    async_engine = create_async_engine(
        POSTGRES_URI,
        hide_parameters=True,  # errors must not quote secrets
        echo=False,
        pool_pre_ping=True,
        pool_size=10,
        max_overflow=20
    )
    sync_engine = create_engine(
        SYNC_POSTGRES_URI,
        hide_parameters=True,  # errors must not quote secrets
        echo=False,
        pool_pre_ping=True
    )
else:
    # SQLite Fallback for standalone local operation without external PostgreSQL container
    logger.info(f"Using SQLite database engine at {DB_PATH}")

    # On a homelab checkout, this file is written concurrently by the web
    # server AND the separate `media-manager-watcher.service` process (both
    # point at the same on-disk DB_PATH). SQLite's default
    # rollback-journal mode takes an exclusive lock for the duration of a
    # write and gives readers/other writers zero retry window, so a read
    # landing during a watcher write fails immediately with "database is
    # locked".
    #
    # journal_mode is a persistent, file-level setting (stored in the DB
    # file's header, not per-connection) - once WAL is on, it stays on for
    # every future connection from any process, so it only needs setting
    # once here via a plain standalone sqlite3 connection, entirely outside
    # SQLAlchemy's engine machinery. This is deliberate: an earlier attempt
    # set it via a SQLAlchemy `event.listens_for(async_engine.sync_engine,
    # "connect")` sync callback, which deadlocked real requests under actual
    # async server load (passed every unit test - the failure only showed up
    # against the live running server, not a fresh test process) - seting it
    # here avoids the async/greenlet bridge entirely.
    if DB_PATH != ":memory:":
        try:
            import sqlite3
            _wal_conn = sqlite3.connect(DB_PATH, timeout=10)
            try:
                _wal_conn.execute("PRAGMA journal_mode=WAL")
            finally:
                _wal_conn.close()
        except Exception as e:
            logger.warning(f"Could not enable WAL journal mode on {DB_PATH}: {e}")

    # busy_timeout IS per-connection, but this is set via `timeout`, a plain
    # connect-time argument forwarded straight to sqlite3.connect()/
    # aiosqlite.connect() - not a custom callback - so it carries none of the
    # above risk. This is the standard SQLAlchemy-documented way to configure
    # it. Retries internally for up to 30s on any lock window WAL doesn't
    # eliminate (e.g. two near-simultaneous writers) instead of raising
    # immediately.
    async_engine = create_async_engine(
        f"sqlite+aiosqlite:///{DB_PATH}", echo=False, connect_args={"timeout": 30}, hide_parameters=True
    )
    sync_engine = create_engine(
        f"sqlite:///{DB_PATH}", echo=False, connect_args={"timeout": 30}, hide_parameters=True
    )

AsyncSessionLocal = async_sessionmaker(
    bind=async_engine,
    class_=AsyncSession,
    expire_on_commit=False
)

SyncSessionLocal = sessionmaker(
    bind=sync_engine,
    autocommit=False,
    autoflush=False
)

async def insert_missing(db: AsyncSession, model, key: str, rows: list) -> None:
    """
    Cache fill: insert `rows`, keeping any row that already holds the same unique `key`.
    Two files can share a title, so two lookups both miss and then both write it.
    A failed plain INSERT would also need a rollback, which expires the request's objects.
    """
    dialect_insert = postgresql.insert if USE_POSTGRES else sqlite.insert
    await db.execute(dialect_insert(model).on_conflict_do_nothing(index_elements=[key]), rows)


async def get_async_db():
    """Dependency for FastAPI async routes"""
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()

def get_sync_db():
    """Context manager / provider for synchronous watcher / scanner operations"""
    db = SyncSessionLocal()
    try:
        return db
    finally:
        db.close()

# Columns added to media_items after the table first shipped. create_all()
# never alters existing tables, so both init paths ALTER these in (no-op once
# present). Keep in sync with the MediaItem rich-probe columns.
_MEDIA_ITEMS_COLUMNS = [
    ("video_profile", "VARCHAR(64)"),
    ("pix_fmt", "VARCHAR(32)"),
    ("bit_depth", "INTEGER"),
    ("hdr_format", "VARCHAR(16)"),
    ("dv_profile", "INTEGER"),
    ("color_transfer", "VARCHAR(32)"),
    ("color_primaries", "VARCHAR(32)"),
    ("field_order", "VARCHAR(16)"),
    ("frame_rate", "FLOAT"),
    ("video_bitrate", "BIGINT"),
    ("container", "VARCHAR(64)"),
    ("duration_seconds", "FLOAT"),
    ("audio_stream_count", "INTEGER"),
    ("subtitle_stream_count", "INTEGER"),
    ("attachment_count", "INTEGER"),
    ("probed_at", "DATETIME"),
    ("probe_version", "INTEGER"),
]

# Same idea for other tables that gained columns: (table, column, type).
_EXTRA_COLUMNS = [
    ("users", "token_version", "INTEGER NOT NULL DEFAULT 0"),
    ("users", "notify_on_available", "BOOLEAN NOT NULL DEFAULT TRUE"),
    # Existing rows get 3 (ADD | AUTO_APPROVE): no behaviour change on upgrade.
    ("users", "permissions", "INTEGER NOT NULL DEFAULT 3"),
    ("users", "quota_movie", "INTEGER"),
    ("users", "quota_tv", "INTEGER"),
    ("requests", "payload_json", "TEXT"),
    ("requests", "decline_reason", "VARCHAR(500)"),
    ("service_heartbeats", "version", "VARCHAR(32)"),
    ("service_heartbeats", "detail_json", "TEXT"),
    ("transcode_control", "pause_on", "VARCHAR(16) NOT NULL DEFAULT 'transcode_only'"),
    ("transcode_control", "notify_emails", "TEXT"),
    ("transcode_control", "failure_streak_threshold", "INTEGER NOT NULL DEFAULT 3"),
    ("transcode_control", "last_daily_summary_at", "DATETIME"),
    ("transcode_control", "last_silent_alert_at", "DATETIME"),
    ("transcode_control", "last_streak_alert_job_id", "VARCHAR(36)"),
    ("transcode_control", "last_gpu_alert_at", "DATETIME"),
]

def _admin_permissions_sql():
    from media_manager.permissions import ALL
    return f"UPDATE users SET permissions = {ALL} WHERE role = 'admin' AND permissions <> {ALL}"

def _backfill_requests_from_logs(sync_conn):
    """Run the idempotent requests backfill on a sync connection; never block startup."""
    try:
        from sqlalchemy.orm import Session
        from media_manager.web.services.request_status import backfill_requests
        with Session(bind=sync_conn) as session:
            added = backfill_requests(session)
            session.commit()
        if added:
            logger.info(f"Backfilled {added} request(s) from [MEDIA_REQUEST] log events.")
    except Exception as e:
        logger.warning(f"Requests backfill skipped: {e}")

# Users columns added after the table first shipped.
_USERS_COLUMNS = [
    ("first_name", "VARCHAR(64)"),
    ("last_name", "VARCHAR(64)"),
    ("phone", "VARCHAR(64)"),
    ("two_factor_method", "VARCHAR(32) DEFAULT 'none'"),
    ("two_factor_enabled", "BOOLEAN DEFAULT 0"),
    ("last_login_at", "DATETIME"),
    ("must_change_password", "BOOLEAN DEFAULT 0"),
    ("totp_secret_enc", "TEXT"),
    ("totp_enabled", "BOOLEAN NOT NULL DEFAULT 0"),
    ("totp_last_step", "INTEGER NOT NULL DEFAULT 0"),
    ("auth_provider", "VARCHAR(32)"),
    ("external_id", "VARCHAR(128)"),
    ("external_server_id", "VARCHAR(128)"),
]

# Every pod runs the schema init at startup (and the CLI runs it per command). On Postgres
# the whole init holds this advisory lock, so pods that start together take turns instead
# of racing CREATE TABLE / ALTER TABLE / the backfills.
SCHEMA_LOCK_KEY = 0x6D6D5363  # "mmSc"


def _all_column_migrations():
    return (
        [("users", c, t) for c, t in _USERS_COLUMNS]
        + [("metadata_cache", "requested_by", "VARCHAR(255)"),
           ("integration_configs", "extra_json", "TEXT")]
        + [("media_items", c, t) for c, t in _MEDIA_ITEMS_COLUMNS]
        + list(_EXTRA_COLUMNS)
    )


def _pg_ddl_type(col_type: str) -> str:
    """The migration lists are written in SQLite dialect; translate for Postgres."""
    out = col_type.replace("DATETIME", "TIMESTAMP")
    if "BOOLEAN" in out:
        out = out.replace("DEFAULT 0", "DEFAULT FALSE").replace("DEFAULT 1", "DEFAULT TRUE")
    return out


def _take_schema_lock(conn) -> None:
    """Postgres only: block until no other pod is initialising. Held to the end of the
    transaction, and dropped automatically if this process dies."""
    if conn.dialect.name == "postgresql":
        from sqlalchemy import text
        conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": SCHEMA_LOCK_KEY})


def _add_column_if_missing(conn, table: str, col: str, col_type: str, existing: set) -> None:
    """Idempotent, race-tolerant ADD COLUMN. Postgres uses IF NOT EXISTS (and the schema
    lock); SQLite checks first and treats 'duplicate column' from a racing process as done."""
    from sqlalchemy import text
    if conn.dialect.name == "postgresql":
        conn.execute(text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {col} {_pg_ddl_type(col_type)}"))
        return
    if col in existing:
        return
    try:
        with conn.begin_nested():
            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {col_type}"))
    except Exception as e:
        if "duplicate column" not in str(e).lower():
            logger.warning(f"Could not add column {table}.{col}: {e}")


def _apply_schema(conn) -> None:
    """Create tables and add late columns. Safe to run repeatedly and concurrently."""
    import media_manager.models  # Register all ORM models with Base.metadata
    from sqlalchemy import inspect, text
    _take_schema_lock(conn)
    if conn.dialect.name != "postgresql":
        # Old SQLite databases had a BIGINT id here, which cannot autoincrement.
        try:
            for col in conn.execute(text("PRAGMA table_info(app_log_events)")).fetchall():
                if col[1] == "id" and "BIGINT" in str(col[2]).upper():
                    conn.execute(text("DROP TABLE app_log_events"))
                    break
        except Exception:
            pass
    Base.metadata.create_all(bind=conn, checkfirst=True)
    inspector = inspect(conn)
    columns = {}
    for table, col, col_type in _all_column_migrations():
        if table not in columns:
            columns[table] = {c["name"] for c in inspector.get_columns(table)}
        _add_column_if_missing(conn, table, col, col_type, columns[table])
    # create_all adds this index for new databases; older ones get it here (after the columns exist).
    try:
        with conn.begin_nested():
            conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_users_provider_external "
                              "ON users (auth_provider, external_id)"))
    except Exception as e:
        logger.warning(f"Could not create uq_users_provider_external: {e}")


def _apply_backfills(conn) -> None:
    from sqlalchemy import text
    _take_schema_lock(conn)
    try:
        with conn.begin_nested():
            conn.execute(text(_admin_permissions_sql()))
    except Exception as e:
        logger.warning(f"Admin permissions backfill skipped: {e}")
    # Savepoint: a backfill failure must never roll back the permissions update above.
    try:
        with conn.begin_nested():
            _backfill_requests_from_logs(conn)
    except Exception as e:
        logger.warning(f"Requests backfill skipped: {e}")


async def init_db_schema():
    """Initializes tables asynchronously"""
    async with async_engine.begin() as conn:
        await conn.run_sync(_apply_schema)
    # Own transaction: a backfill failure must never roll back the schema work above.
    async with async_engine.begin() as conn:
        await conn.run_sync(_apply_backfills)
    logger.info("Database schema initialized successfully.")


def init_db_schema_sync():
    """Initializes tables synchronously for CLI init"""
    with sync_engine.begin() as conn:
        _apply_schema(conn)
    with sync_engine.begin() as conn:
        _apply_backfills(conn)
    logger.info("Synchronous database schema initialized.")
