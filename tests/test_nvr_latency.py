import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from src.api.dependencies import get_db
from src.api.v1 import dashboard as dashboard_api
from src.core.database import Base
from src.core.security import create_access_token, get_password_hash
from src.main import app
from src.models.nvr import NVR, NVRStatus
from src.models.user import User, UserRole


@pytest_asyncio.fixture
async def latency_db():
    dashboard_api.reset_nvr_latency_cache()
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
                username="lat_mgr",
                email="lat_mgr@example.com",
                hashed_password=get_password_hash("MgrPass123!"),
                role=UserRole.MANAGER,
                is_active=True,
            )
        )
        db.add_all([
            NVR(name="NVR Fast", ip="10.10.0.1", port=8889, username="a", password="p", status=NVRStatus.ONLINE),
            NVR(name="NVR Slow", ip="10.10.0.2", port=8884, username="a", password="p", status=NVRStatus.ONLINE),
            NVR(name="NVR Down", ip="10.10.0.3", port=8081, username="a", password="p", status=NVRStatus.OFFLINE),
        ])
        await db.commit()

    async def _override_get_db():
        async with factory() as session:
            yield session

    prev_override = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = _override_get_db
    try:
        yield factory
    finally:
        dashboard_api.reset_nvr_latency_cache()
        if prev_override is not None:
            app.dependency_overrides[get_db] = prev_override
        else:
            app.dependency_overrides.pop(get_db, None)
        await engine.dispose()


@pytest.mark.asyncio
async def test_nvr_latency_probe_quality_auth_and_12s_cache(latency_db, monkeypatch):
    calls = []

    async def fake_probe(host: str, port: int, timeout: float = 2.5):
        calls.append((host, port))
        if host == "10.10.0.1":
            return 14.2
        if host == "10.10.0.2":
            return 165.8
        return None

    monkeypatch.setattr(dashboard_api, "_probe_tcp_latency_ms", fake_probe)

    mgr_hdr = {"Authorization": f"Bearer {create_access_token('lat_mgr', UserRole.MANAGER.value)}"}
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        # 1. Requires authentication
        r_unauth = await ac.get("/api/v1/dashboard/nvr-latency")
        assert r_unauth.status_code == 401

        # 2. First call probes all 3 NVRs once and classifies quality accurately
        r1 = await ac.get("/api/v1/dashboard/nvr-latency", headers=mgr_hdr)
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["cached"] is False
        assert len(calls) == 3
        lat_map = d1["latencies"]
        assert lat_map["1"]["reachable"] is True
        assert lat_map["1"]["latency_ms"] == 14.2
        assert lat_map["1"]["quality"] == "good"
        assert lat_map["2"]["quality"] == "warn"
        assert lat_map["3"]["reachable"] is False
        assert lat_map["3"]["latency_ms"] is None
        assert lat_map["3"]["quality"] == "timeout"

        # 3. Second call within 12s hits server cache -> zero additional probes
        r2 = await ac.get("/api/v1/dashboard/nvr-latency", headers=mgr_hdr)
        assert r2.status_code == 200
        assert r2.json()["cached"] is True
        assert len(calls) == 3
