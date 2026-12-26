import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from src.api.dependencies import get_db
from src.core.database import Base
from src.core.security import create_access_token, get_password_hash
from src.main import app
from src.models.user import User, UserRole
from src.services.system_settings_service import _CACHE


@pytest_asyncio.fixture
async def appearance_db():
    _CACHE.clear()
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
        db.add_all([
            User(
                username="theme_admin",
                email="theme_admin@example.com",
                hashed_password=get_password_hash("AdminPass123!"),
                role=UserRole.ADMIN,
                is_active=True,
            ),
            User(
                username="theme_manager",
                email="theme_manager@example.com",
                hashed_password=get_password_hash("ManagerPass123!"),
                role=UserRole.MANAGER,
                is_active=True,
            ),
        ])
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
        _CACHE.clear()
        if prev_override is not None:
            app.dependency_overrides[get_db] = prev_override
        else:
            app.dependency_overrides.pop(get_db, None)
        await engine.dispose()


@pytest.mark.asyncio
async def test_appearance_settings_default_tet2027_and_rbac(appearance_db):
    admin_hdr = {"Authorization": f"Bearer {create_access_token('theme_admin', UserRole.ADMIN.value)}"}
    manager_hdr = {"Authorization": f"Bearer {create_access_token('theme_manager', UserRole.MANAGER.value)}"}

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        # 1. Public/unauthenticated read succeeds (needed for Login screen & TV sync)
        r_default = await ac.get("/api/v1/settings/appearance")
        assert r_default.status_code == 200
        d0 = r_default.json()
        assert d0["theme_id"] == "default"
        assert d0["show_decorations"] is True
        assert d0["apply_wallboard"] is True

        # 2. Non-admin (MANAGER) is forbidden from mutating global theme
        r_forbid = await ac.post(
            "/api/v1/settings/appearance",
            headers=manager_hdr,
            json={"theme_id": "tet_2027"},
        )
        assert r_forbid.status_code == 403

        # 3. Admin enables Tết Đinh Mùi 2027 with custom greeting & options
        r_save = await ac.post(
            "/api/v1/settings/appearance",
            headers=admin_hdr,
            json={
                "theme_id": "tet_2027",
                "show_banner": True,
                "show_decorations": False,
                "show_petals": False,
                "apply_wallboard": True,
                "greeting_text": "Chúc Mừng Năm Mới Xuân Đinh Mùi 2027 — Phòng IT",
                "default_color_mode": "dark",
            },
        )
        assert r_save.status_code == 200
        saved = r_save.json()["config"]
        assert saved["theme_id"] == "tet_2027"
        assert saved["show_decorations"] is False
        assert saved["show_petals"] is False
        assert saved["default_color_mode"] == "dark"
        assert "Đinh Mùi 2027" in saved["greeting_text"]

        # 4. Subsequent read reflects persisted Tết 2027 config
        r_read = await ac.get("/api/v1/settings/appearance")
        assert r_read.status_code == 200
        assert r_read.json()["theme_id"] == "tet_2027"
        assert r_read.json()["show_decorations"] is False
        assert r_read.json()["show_petals"] is False

        # 5. Unknown theme_id rejected with 400
        r_bad = await ac.post(
            "/api/v1/settings/appearance",
            headers=admin_hdr,
            json={"theme_id": "invalid_theme_xyz"},
        )
        assert r_bad.status_code == 400
