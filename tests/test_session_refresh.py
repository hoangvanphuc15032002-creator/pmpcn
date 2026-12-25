from datetime import timedelta

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from src.api.dependencies import get_db
from src.api.v1 import auth as auth_api
from src.core.database import Base
from src.core.security import (
    clear_revoked_tokens,
    create_access_token,
    decode_access_token,
    get_password_hash,
)
from src.main import app
from src.models.user import User, UserRole


@pytest_asyncio.fixture
async def session_db():
    clear_revoked_tokens()
    auth_api._login_attempts.clear()
    auth_api._refresh_attempts.clear()

    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)

    async with factory() as db:
        db.add(
            User(
                username="wallboard_op",
                email="wallboard@example.com",
                hashed_password=get_password_hash("InitialPass123!"),
                role=UserRole.ADMIN,
                is_active=True,
            )
        )
        await db.commit()

    async def _override_get_db():
        async with factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    prev_override = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = _override_get_db
    try:
        yield factory
    finally:
        clear_revoked_tokens()
        auth_api._login_attempts.clear()
        auth_api._refresh_attempts.clear()
        if prev_override is not None:
            app.dependency_overrides[get_db] = prev_override
        else:
            app.dependency_overrides.pop(get_db, None)
        await engine.dispose()


@pytest.mark.asyncio
async def test_silent_refresh_mints_fresh_token_and_picks_up_latest_role(session_db):
    factory = session_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        r_login = await ac.post(
            "/api/v1/auth/login",
            json={"username": "wallboard_op", "password": "InitialPass123!"},
        )
        assert r_login.status_code == 200
        tok1 = r_login.json()["access_token"]
        payload1 = decode_access_token(tok1)
        assert payload1.get("jti")
        assert payload1.get("pfp")
        assert payload1["role"] == UserRole.ADMIN.value

        # Demote user role in DB -> refresh must immediately reflect updated role
        async with factory() as db:
            u = (await db.execute(select(User).where(User.username == "wallboard_op"))).scalar_one()
            u.role = UserRole.MANAGER
            await db.commit()

        r_refresh = await ac.post(
            "/api/v1/auth/refresh",
            headers={"Authorization": f"Bearer {tok1}"},
        )
        assert r_refresh.status_code == 200
        tok2 = r_refresh.json()["access_token"]
        payload2 = decode_access_token(tok2)
        assert payload2["jti"] != payload1["jti"]
        assert payload2["role"] == UserRole.MANAGER.value
        assert r_refresh.json()["user"]["role"] == UserRole.MANAGER.value

        # Fresh token works on protected endpoints
        r_me = await ac.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok2}"})
        assert r_me.status_code == 200
        assert r_me.json()["role"] == UserRole.MANAGER.value


@pytest.mark.asyncio
async def test_refresh_rejects_expired_and_logged_out_tokens(session_db):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        # 1. Expired token cannot refresh
        expired_tok = create_access_token(
            subject="wallboard_op",
            role=UserRole.ADMIN.value,
            expires_delta=timedelta(seconds=-10),
        )
        r_exp = await ac.post(
            "/api/v1/auth/refresh",
            headers={"Authorization": f"Bearer {expired_tok}"},
        )
        assert r_exp.status_code == 401

        # 2. Explicit logout revokes jti immediately for both /me and /refresh
        r_login = await ac.post(
            "/api/v1/auth/login",
            json={"username": "wallboard_op", "password": "InitialPass123!"},
        )
        assert r_login.status_code == 200
        tok = r_login.json()["access_token"]

        r_logout = await ac.post(
            "/api/v1/auth/logout",
            headers={"Authorization": f"Bearer {tok}"},
        )
        assert r_logout.status_code == 200

        r_me = await ac.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok}"})
        assert r_me.status_code == 401

        r_ref = await ac.post("/api/v1/auth/refresh", headers={"Authorization": f"Bearer {tok}"})
        assert r_ref.status_code == 401


@pytest.mark.asyncio
async def test_password_change_and_deactivation_immediately_invalidate_sessions(session_db):
    factory = session_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        r_login = await ac.post(
            "/api/v1/auth/login",
            json={"username": "wallboard_op", "password": "InitialPass123!"},
        )
        assert r_login.status_code == 200
        tok = r_login.json()["access_token"]

        # Change user's password in DB -> existing token MUST immediately fail /me and /refresh
        async with factory() as db:
            u = (await db.execute(select(User).where(User.username == "wallboard_op"))).scalar_one()
            u.hashed_password = get_password_hash("RotatedPass999!")
            await db.commit()

        assert (await ac.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok}"})).status_code == 401
        assert (await ac.post("/api/v1/auth/refresh", headers={"Authorization": f"Bearer {tok}"})).status_code == 401

        # Login with new password succeeds, then deactivate user -> refresh MUST fail with 403
        r_login2 = await ac.post(
            "/api/v1/auth/login",
            json={"username": "wallboard_op", "password": "RotatedPass999!"},
        )
        assert r_login2.status_code == 200
        tok2 = r_login2.json()["access_token"]

        async with factory() as db:
            u = (await db.execute(select(User).where(User.username == "wallboard_op"))).scalar_one()
            u.is_active = False
            await db.commit()

        assert (await ac.post("/api/v1/auth/refresh", headers={"Authorization": f"Bearer {tok2}"})).status_code == 403


@pytest.mark.asyncio
async def test_refresh_endpoint_enforces_rate_limit(session_db):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        r_login = await ac.post(
            "/api/v1/auth/login",
            json={"username": "wallboard_op", "password": "InitialPass123!"},
        )
        tok = r_login.json()["access_token"]
        hdr = {"Authorization": f"Bearer {tok}"}

        for _ in range(auth_api.REFRESH_MAX_ATTEMPTS):
            resp = await ac.post("/api/v1/auth/refresh", headers=hdr)
            assert resp.status_code == 200

        r_blocked = await ac.post("/api/v1/auth/refresh", headers=hdr)
        assert r_blocked.status_code == 429
