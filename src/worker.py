import asyncio
import logging
from typing import Any, Dict

from arq import cron
from arq.connections import RedisSettings
from sqlalchemy import select

from src.core.config import settings
from src.core.database import close_db, engine, get_async_session, init_db
from src.models.nvr import NVR
from src.services.nvr_poller import poll_all_nvrs, poll_single_nvr

# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("arq.worker")


async def poll_all_nvrs_job(ctx: Dict[Any, Any]) -> Dict[str, Any]:
    """Cron job executed periodically to poll all NVRs and record health metrics."""
    logger.info("Executing scheduled cron job: poll_all_nvrs_job")
    try:
        results = await poll_all_nvrs(ctx)
        logger.info("Cron job completed successfully: %s", results)
        return results
    except Exception as exc:
        logger.error("Error executing poll_all_nvrs_job: %s", exc, exc_info=True)
        raise


async def poll_single_nvr_job(ctx: Dict[Any, Any], nvr_id: int) -> Dict[str, Any]:
    """Ad-hoc background task to poll an individual NVR device by ID."""
    logger.info("Executing ad-hoc background task for NVR ID %d", nvr_id)
    async with get_async_session() as db:
        stmt = select(NVR).where(NVR.id == nvr_id)
        result = await db.execute(stmt)
        nvr = result.scalar_one_or_none()
        if not nvr:
            logger.error("NVR ID %d not found in database for background polling.", nvr_id)
            return {"success": False, "error": f"NVR {nvr_id} not found"}

        poll_res = await poll_single_nvr(db, nvr, send_alerts=True)
        return {
            "success": True,
            "nvr_id": nvr.id,
            "status": poll_res.status.value,
            "is_online": poll_res.is_online,
            "offline_channels": poll_res.offline_channels,
            "hdd_errors": poll_res.hdd_errors,
        }


async def startup(ctx: Dict[Any, Any]) -> None:
    """Worker startup hook: validates production security and initializes DB resources."""
    settings.validate_production_security()
    logger.info("Starting up arq worker for NVR Management System...")
    logger.info("Redis target: %s", settings.REDIS_URL)
    logger.info("Cron poll interval: every %d minutes", settings.NVR_POLL_INTERVAL_MINUTES)
    await init_db()
    async with engine.begin() as conn:
        logger.info("Database connection established for arq worker.")


async def shutdown(ctx: Dict[Any, Any]) -> None:
    """Worker shutdown hook: clean up database pools and open connections."""
    logger.info("Shutting down arq worker...")
    await close_db()
    logger.info("Worker shutdown complete.")


# Generate minute interval set for arq cron (e.g., {0, 5, 10, ... 55})
interval = max(1, min(60, settings.NVR_POLL_INTERVAL_MINUTES))
cron_minutes = set(range(0, 60, interval))


class WorkerSettings:
    """arq worker configuration settings."""

    functions = [poll_all_nvrs_job, poll_single_nvr_job]
    cron_jobs = [
        cron(
            poll_all_nvrs_job,
            minute=cron_minutes,
            second=0,
            run_at_startup=True,
            name="scheduled_nvr_health_poll",
        )
    ]
    redis_settings = RedisSettings.from_dsn(settings.REDIS_URL)
    on_startup = startup
    on_shutdown = shutdown
    max_jobs = 10
    job_timeout = 300
    keep_result = 3600

