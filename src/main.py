import logging
import os
from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select

from src.api.v1.auth import router as auth_router
from src.api.v1.cameras import router as cameras_router
from src.api.v1.dashboard import router as dashboard_router
from src.api.v1.events import router as events_router
from src.api.v1.nvrs import router as nvrs_router
from src.api.v1.reports import router as reports_router
from src.api.v1.settings import router as settings_router
from src.api.v1.shifts import router as shifts_router
from src.api.v1.users import router as users_router
from src.core.config import settings
from src.core.database import close_db, get_async_session, init_db
from src.core.exceptions import AppException, app_exception_handler
from src.core.security import get_password_hash
from src.models.user import User, UserRole
from src.services.camera_monitor import camera_monitor_service
from src.services.event_stream import event_stream_manager
from src.services.shift_scheduler import shift_scheduler
from src.services.storage_watchdog import storage_watchdog

# Configure root logging
logging.basicConfig(
    level=logging.INFO if not settings.DEBUG else logging.DEBUG,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("src.main")


async def bootstrap_super_admin() -> None:
    """Ensure the default Super Admin user exists in the database on startup."""
    async with get_async_session() as db:
        stmt = select(User).where(User.username == settings.FIRST_SUPER_ADMIN_USERNAME)
        result = await db.execute(stmt)
        existing = result.scalar_one_or_none()

        if not existing:
            logger.info(
                "Bootstrapping initial Super Admin user: '%s'",
                settings.FIRST_SUPER_ADMIN_USERNAME,
            )
            super_admin = User(
                username=settings.FIRST_SUPER_ADMIN_USERNAME,
                email=settings.FIRST_SUPER_ADMIN_EMAIL,
                hashed_password=get_password_hash(settings.FIRST_SUPER_ADMIN_PASSWORD),
                role=UserRole.SUPER_ADMIN,
                is_active=True,
            )
            db.add(super_admin)
            logger.info("Super Admin account successfully created.")
        else:
            logger.debug("Super Admin user '%s' already exists.", settings.FIRST_SUPER_ADMIN_USERNAME)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Application lifespan context manager for startup and shutdown hooks."""
    logger.info("Starting up %s (Environment: %s)...", settings.PROJECT_NAME, settings.ENVIRONMENT)

    # Fail fast in production if insecure defaults remain configured
    settings.validate_production_security()

    embedded_pollers_started = False

    # Initialize tables if necessary (fallback/development)
    try:
        await init_db()
        await bootstrap_super_admin()
        if settings.ENABLE_EMBEDDED_POLLERS:
            # Bootstrap real-time Dahua eventManager stream listeners
            import asyncio
            asyncio.create_task(event_stream_manager.start_all())
            # Start automated shift audit scheduler (07:00 & 14:00)
            shift_scheduler.start()
            # Start 5-minute HDD freeze & erratic write watchdog
            storage_watchdog.start()
            # Start periodic RPC2/CGI camera Online/Offline health poller
            camera_monitor_service.start()
            embedded_pollers_started = True
        else:
            logger.info(
                "Embedded background pollers disabled (ENABLE_EMBEDDED_POLLERS=false); "
                "expecting external worker container."
            )
    except Exception as exc:
        logger.error("Error during database bootstrap: %s", exc, exc_info=True)

    yield

    logger.info("Shutting down %s...", settings.PROJECT_NAME)
    if embedded_pollers_started:
        await camera_monitor_service.stop()
        await storage_watchdog.stop()
        await shift_scheduler.stop()
        await event_stream_manager.stop_all()
    await close_db()
    logger.info("Database connection pools closed.")


app = FastAPI(
    title=settings.PROJECT_NAME,
    version="1.0.0",
    description="Production-ready Dahua NVR Monitoring and Management System Backend",
    openapi_url=f"{settings.API_V1_STR}/openapi.json",
    docs_url=f"{settings.API_V1_STR}/docs",
    redoc_url=f"{settings.API_V1_STR}/redoc",
    lifespan=lifespan,
)

# Exception handlers
app.add_exception_handler(AppException, app_exception_handler)

# CORS Middleware (never combine wildcard '*' with allow_credentials=True)
origins = settings.CORS_ORIGINS if isinstance(settings.CORS_ORIGINS, list) else ["*"]
allow_creds = "*" not in origins
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=allow_creds,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Register API v1 routers
app.include_router(auth_router, prefix=settings.API_V1_STR)
app.include_router(users_router, prefix=settings.API_V1_STR)
app.include_router(nvrs_router, prefix=settings.API_V1_STR)
app.include_router(cameras_router, prefix=settings.API_V1_STR)
app.include_router(dashboard_router, prefix=settings.API_V1_STR)
app.include_router(events_router, prefix=settings.API_V1_STR)
app.include_router(shifts_router, prefix=settings.API_V1_STR)
app.include_router(reports_router, prefix=settings.API_V1_STR)
app.include_router(settings_router, prefix=settings.API_V1_STR)

# Mount Static Assets & Web UI
static_dir = os.path.join(os.path.dirname(__file__), "static")
if os.path.exists(static_dir):
    app.mount("/static", StaticFiles(directory=static_dir), name="static")


@app.get("/health", tags=["Health"], status_code=status.HTTP_200_OK)
async def health_check() -> dict:
    """Service health probe endpoint."""
    return {
        "status": "healthy",
        "service": settings.PROJECT_NAME,
        "environment": settings.ENVIRONMENT,
    }


@app.get("/", tags=["Web UI"])
async def root():
    """Serve the Web Management & Monitoring UI."""
    index_file = os.path.join(static_dir, "index.html")
    if os.path.exists(index_file):
        return FileResponse(index_file)
    return JSONResponse({
        "message": f"Welcome to {settings.PROJECT_NAME} API",
        "documentation": f"{settings.API_V1_STR}/docs",
        "health": "/health",
    })
