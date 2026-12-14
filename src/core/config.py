from functools import lru_cache
from typing import List, Optional, Union
import json

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application configuration loaded from environment variables and .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    # General App Settings
    PROJECT_NAME: str = "NVR Management System"
    ENVIRONMENT: str = "development"
    DEBUG: bool = True
    API_V1_STR: str = "/api/v1"
    CORS_ORIGINS: Union[List[str], str] = [
        "http://localhost:3000",
        "http://localhost:5173",
        "http://localhost:8000",
    ]

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def parse_cors_origins(cls, v: Union[str, List[str]]) -> List[str]:
        if isinstance(v, str):
            if v.strip().startswith("[") and v.strip().endswith("]"):
                try:
                    return json.loads(v)
                except Exception:
                    pass
            return [origin.strip() for origin in v.split(",") if origin.strip()]
        return v

    # PostgreSQL Database
    POSTGRES_USER: str = "nvr_admin"
    POSTGRES_PASSWORD: str = "change_this_postgres_password_in_production"
    POSTGRES_DB: str = "nvr_management"
    POSTGRES_HOST: str = "localhost"
    POSTGRES_PORT: int = 5432
    DATABASE_URL: Optional[str] = None

    @field_validator("DATABASE_URL", mode="before")
    @classmethod
    def assemble_db_connection(cls, v: Optional[str], info) -> str:
        if v and isinstance(v, str) and v.strip():
            # Ensure using asyncpg driver for async SQLAlchemy
            if v.startswith("postgresql://"):
                return v.replace("postgresql://", "postgresql+asyncpg://", 1)
            return v
        data = info.data
        user = data.get("POSTGRES_USER", "nvr_admin")
        password = data.get("POSTGRES_PASSWORD", "change_this_postgres_password_in_production")
        host = data.get("POSTGRES_HOST", "localhost")
        port = data.get("POSTGRES_PORT", 5432)
        db = data.get("POSTGRES_DB", "nvr_management")
        return f"postgresql+asyncpg://{user}:{password}@{host}:{port}/{db}"

    # Redis (Task Queue & Cache)
    REDIS_HOST: str = "localhost"
    REDIS_PORT: int = 6379
    REDIS_DB: int = 0
    REDIS_PASSWORD: Optional[str] = None
    REDIS_URL: Optional[str] = None

    @field_validator("REDIS_URL", mode="before")
    @classmethod
    def assemble_redis_connection(cls, v: Optional[str], info) -> str:
        if v and isinstance(v, str) and v.strip():
            return v
        data = info.data
        host = data.get("REDIS_HOST", "localhost")
        port = data.get("REDIS_PORT", 6379)
        db = data.get("REDIS_DB", 0)
        password = data.get("REDIS_PASSWORD")
        if password:
            return f"redis://:{password}@{host}:{port}/{db}"
        return f"redis://{host}:{port}/{db}"

    # Security & JWT Auth
    JWT_SECRET_KEY: str = Field(
        default="super_secret_jwt_key_replace_with_openssl_rand_hex_32_value",
        description="Secret key for signing JWT tokens",
    )
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 480  # 8 hours

    # Initial Bootstrap Super Admin Credentials
    FIRST_SUPER_ADMIN_USERNAME: str = "superadmin"
    FIRST_SUPER_ADMIN_PASSWORD: str = "SuperAdmin@Secure2026!"
    FIRST_SUPER_ADMIN_EMAIL: str = "superadmin@example.com"

    # Dahua NVR Polling Parameters
    NVR_POLL_INTERVAL_MINUTES: int = 5
    CAMERA_POLL_INTERVAL_SECONDS: int = 60
    NVR_REQUEST_TIMEOUT_SECONDS: int = 10
    NVR_MAX_CONCURRENT_POLLS: int = 20

    # Telegram Bot Alerts
    TELEGRAM_ENABLED: bool = False
    TELEGRAM_BOT_TOKEN: Optional[str] = None
    TELEGRAM_CHAT_ID: Optional[str] = None


@lru_cache()
def get_settings() -> Settings:
    """Return cached application settings singleton."""
    return Settings()


settings = get_settings()

