import pytest
from datetime import timedelta
from src.core.config import Settings
from src.core.security import (
    create_access_token,
    decode_access_token,
    get_password_hash,
    verify_password,
)
from src.core.exceptions import AuthenticationError


def test_settings_load():
    settings = Settings(
        _env_file=None,
        JWT_SECRET_KEY="test_key_for_unit_tests",
        POSTGRES_USER="test_user",
        POSTGRES_PASSWORD="test_password",
        POSTGRES_DB="test_db",
        POSTGRES_HOST="localhost",
        POSTGRES_PORT=5432,
    )
    assert settings.POSTGRES_USER == "test_user"
    assert "postgresql+asyncpg://test_user:test_password@localhost:5432/test_db" == settings.DATABASE_URL
    assert settings.REDIS_URL == "redis://localhost:6379/0"


def test_password_hashing():
    raw_pass = "SecureSurveillance2026!"
    hashed = get_password_hash(raw_pass)
    assert hashed != raw_pass
    assert verify_password(raw_pass, hashed) is True
    assert verify_password("WrongPassword!", hashed) is False


def test_jwt_token_flow():
    token = create_access_token(
        subject="admin_user",
        role="ADMIN",
        expires_delta=timedelta(minutes=15),
        extra_claims={"user_id": 42},
    )
    assert isinstance(token, str)

    payload = decode_access_token(token)
    assert payload["sub"] == "admin_user"
    assert payload["role"] == "ADMIN"
    assert payload["user_id"] == 42


def test_expired_jwt_token():
    token = create_access_token(
        subject="expired_user",
        role="USER",
        expires_delta=timedelta(seconds=-10),  # expired in the past
    )
    with pytest.raises(AuthenticationError) as exc_info:
        decode_access_token(token)
    assert "expired" in str(exc_info.value.message).lower()

