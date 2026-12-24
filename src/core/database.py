from contextlib import asynccontextmanager
import logging
from typing import AsyncGenerator, Optional

from sqlalchemy import event, inspect, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from src.core.config import settings

logger = logging.getLogger(__name__)


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy 2 declarative models."""
    pass


_engine: Optional[AsyncEngine] = None
_async_session_factory: Optional[async_sessionmaker[AsyncSession]] = None


def _configure_sqlite_connection(dbapi_conn, _connection_record, *, is_memory: bool) -> None:
    """Enable foreign keys, busy timeout, and WAL mode on SQLite connections."""
    cursor = dbapi_conn.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=5000")
        if not is_memory:
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA synchronous=NORMAL")
    finally:
        cursor.close()


def get_engine() -> AsyncEngine:
    """Lazily initialize and return the global AsyncEngine."""
    global _engine
    if _engine is None:
        db_url = settings.DATABASE_URL or ""
        is_sqlite = "sqlite" in db_url
        kwargs = {
            "echo": settings.DEBUG and settings.ENVIRONMENT == "development",
            "future": True,
            "pool_pre_ping": True,
        }
        if is_sqlite:
            kwargs["connect_args"] = {"timeout": 15}
        else:
            # SQLite does not support pool_size or max_overflow
            kwargs["pool_size"] = 10
            kwargs["max_overflow"] = 20

        _engine = create_async_engine(db_url, **kwargs)
        if is_sqlite:
            is_memory = ":memory:" in db_url
            event.listen(
                _engine.sync_engine,
                "connect",
                lambda conn, rec: _configure_sqlite_connection(conn, rec, is_memory=is_memory),
            )
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """Lazily initialize and return the async_sessionmaker factory."""
    global _async_session_factory
    if _async_session_factory is None:
        _async_session_factory = async_sessionmaker(
            bind=get_engine(),
            class_=AsyncSession,
            expire_on_commit=False,
            autocommit=False,
            autoflush=False,
        )
    return _async_session_factory


class _EngineProxy:
    """Proxy object allowing `engine` to be referenced at module level while delaying instantiation."""
    def __getattr__(self, item):
        return getattr(get_engine(), item)


engine: AsyncEngine = _EngineProxy()  # type: ignore


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency yielding an async database session with automatic commit/rollback."""
    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


@asynccontextmanager
async def get_async_session() -> AsyncGenerator[AsyncSession, None]:
    """Context manager for obtaining an AsyncSession in background workers or scripts."""
    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


def _sync_ensure_schema_columns(sync_conn) -> None:
    """Safely add new columns to existing nvrs/cameras tables on SQLite or PostgreSQL."""
    inspector = inspect(sync_conn)
    existing_tables = set(inspector.get_table_names())

    migrations = {
        "nvrs": [
            ("scheme", "VARCHAR(10) NOT NULL DEFAULT 'http'"),
            ("protocol", "VARCHAR(16) NOT NULL DEFAULT 'auto'"),
            ("model", "VARCHAR(100)"),
            ("total_channels", "INTEGER NOT NULL DEFAULT 32"),
            ("used_protocol", "VARCHAR(16)"),
            ("last_camera_scan_at", "TIMESTAMP"),
            ("last_scan_latency_ms", "INTEGER"),
            ("last_camera_error", "VARCHAR(500)"),
            ("check_storage", "BOOLEAN NOT NULL DEFAULT TRUE"),
        ],
        "cameras": [
            ("vendor", "VARCHAR(100)"),
            ("raw_state", "VARCHAR(50)"),
        ],
    }

    for table_name, columns in migrations.items():
        if table_name not in existing_tables:
            continue
        existing_cols = {c["name"] for c in inspector.get_columns(table_name)}
        for col_name, col_ddl in columns:
            if col_name not in existing_cols:
                logger.info("Auto-migrating table '%s': adding column '%s'", table_name, col_name)
                sync_conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_ddl}"))


async def init_db() -> None:
    """Create database tables if they do not exist and apply additive column migrations."""
    import src.models  # ensure all models are registered on Base.metadata
    current_engine = get_engine()
    async with current_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_sync_ensure_schema_columns)


async def close_db() -> None:
    """Close the database engine connection pool."""
    global _engine, _async_session_factory
    if _engine is not None:
        await _engine.dispose()
        _engine = None
        _async_session_factory = None
