"""
Daily pruning of `app_log_events`.

The table was 803k rows / 174 MB (65% of the production DB file) because nothing
ever deleted from it. A web-pod background sweep removes rows older than
LOG_RETENTION_DAYS, in small batches so a sweep never holds the write lock long.

Safety:
  - Dry run by default: it logs how many rows it WOULD delete. Set
    LOG_RETENTION_DRY_RUN=false to delete for real.
  - `[MEDIA_REQUEST]` rows are data, not logs: My Requests and the "ready" emails
    read them (`request_status`). They are never pruned.
  - LOG_RETENTION_DAYS=0 turns the job off.
SQLite does not shrink its file on DELETE; freed pages are reused. To give the space
back, run `VACUUM` once during a quiet window (see docs/runbooks/log-retention.md).
"""
import asyncio
import logging
import os
from datetime import datetime, timedelta
from typing import Any, Dict

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from media_manager.database import AsyncSessionLocal
from media_manager.models import AppLogEvent

logger = logging.getLogger(__name__)

DEFAULT_DAYS = 90
LOG_RETENTION_INTERVAL_SECONDS = 24 * 60 * 60
# First sweep soon after startup. This app redeploys several times a day, so sleeping a
# full interval first would reset on every restart and the sweep might never run.
LOG_RETENTION_STARTUP_DELAY_SECONDS = 5 * 60
BATCH_SIZE = 10_000
PROTECTED_TAGS = ("[MEDIA_REQUEST]",)


def load_settings() -> Dict[str, Any]:
    try:
        days = int(os.getenv("LOG_RETENTION_DAYS", str(DEFAULT_DAYS)))
    except ValueError:
        days = DEFAULT_DAYS
    dry_run = os.getenv("LOG_RETENTION_DRY_RUN", "true").strip().lower() not in ("false", "0", "no")
    return {"days": days, "dry_run": dry_run}


def _expired(cutoff: datetime):
    return (AppLogEvent.created_at < cutoff) & AppLogEvent.event_tag.notin_(PROTECTED_TAGS)


async def prune_logs(db: AsyncSession, days: int, dry_run: bool = True, batch_size: int = BATCH_SIZE) -> int:
    """Delete (or, in dry run, count) non-protected rows older than `days`. Returns the row count."""
    if days <= 0:
        return 0
    cutoff = datetime.utcnow() - timedelta(days=days)
    if dry_run:
        return (await db.execute(select(func.count()).select_from(AppLogEvent).where(_expired(cutoff)))).scalar() or 0
    total = 0
    while True:
        ids = select(AppLogEvent.id).where(_expired(cutoff)).limit(batch_size)
        res = await db.execute(delete(AppLogEvent).where(AppLogEvent.id.in_(ids)))
        await db.commit()
        total += res.rowcount or 0
        if not res.rowcount or res.rowcount < batch_size:
            return total
        await asyncio.sleep(0)  # let requests in between batches


async def run_sweep() -> int:
    s = load_settings()
    async with AsyncSessionLocal() as db:
        n = await prune_logs(db, s["days"], s["dry_run"])
    if s["days"] > 0:
        verb = "would delete" if s["dry_run"] else "deleted"
        logger.info(f"[LOG_RETENTION] {verb} {n} app_log_events rows older than {s['days']} days")
    return n


async def log_retention_scheduler():
    await asyncio.sleep(LOG_RETENTION_STARTUP_DELAY_SECONDS)
    while True:
        try:
            await run_sweep()
        except Exception as e:
            logger.error(f"[LOG_RETENTION] Sweep failed: {e}", exc_info=True)
        await asyncio.sleep(LOG_RETENTION_INTERVAL_SECONDS)
