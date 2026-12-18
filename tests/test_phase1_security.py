from pathlib import Path
import re
import httpx
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from src.api.dependencies import get_db
from src.api.v1.events import consume_sse_ticket
from src.core.database import Base
from src.core.security import (
    create_access_token,
    decrypt_secret,
    encrypt_secret,
    get_password_hash,
    is_encrypted_secret,
)
from src.integrations.dahua_client import DahuaClient
from src.main import app
from src.models.nvr import NVR, NVRStatus
from src.models.system_setting import SystemSetting
from src.models.user import User, UserRole
from src.services.camera_monitor import build_dahua_client
from src.services.google_sheets_service import GoogleSheetsService
from src.services.system_settings_service import (
    SETTING_TELEGRAM_BOT_TOKEN,
    SystemSettingsService,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest_asyncio.fixture
async def phase1_db():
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
                username="p1_admin",
                email="p1_admin@test.local",
                hashed_password=get_password_hash("AdminPass123!"),
                role=UserRole.ADMIN,
                is_active=True,
            ),
            User(
                username="p1_user",
                email="p1_user@test.local",
                hashed_password=get_password_hash("UserPass123!"),
                role=UserRole.USER,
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
        from src.services.event_stream import event_stream_manager
        await event_stream_manager.stop_all()
        if prev_override is not None:
            app.dependency_overrides[get_db] = prev_override
        else:
            app.dependency_overrides.pop(get_db, None)
        await engine.dispose()


@pytest.mark.asyncio
async def test_sse_endpoints_require_authentication_and_single_use_ticket(phase1_db):
    user_hdr = {"Authorization": f"Bearer {create_access_token('p1_user', UserRole.USER.value)}"}
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        # Unauthenticated requests blocked
        assert (await ac.get("/api/v1/events/status")).status_code == 401
        assert (await ac.get("/api/v1/events/stream")).status_code == 401
        assert (await ac.get("/api/v1/events/stream?ticket=fake_ticket")).status_code == 401
        assert (await ac.post("/api/v1/events/ticket")).status_code == 401

        # Authenticated status & single-use ticket issuance
        r_status = await ac.get("/api/v1/events/status", headers=user_hdr)
        assert r_status.status_code == 200
        assert isinstance(r_status.json(), list)

        r_ticket = await ac.post("/api/v1/events/ticket", headers=user_hdr)
        assert r_ticket.status_code == 200
        body = r_ticket.json()
        assert body["ticket"] and body["expires_in"] == 60

        # Ticket is strictly single-use
        assert consume_sse_ticket(body["ticket"]) == "p1_user"
        assert consume_sse_ticket(body["ticket"]) is None
        assert (await ac.get(f"/api/v1/events/stream?ticket={body['ticket']}")).status_code == 401


@pytest.mark.asyncio
async def test_nvr_password_and_telegram_token_encrypted_and_masked(phase1_db):
    # Direct crypto helper checks (idempotent + legacy plaintext fallback)
    plain = "Dahua@SuperSecret2026!"
    enc = encrypt_secret(plain)
    assert is_encrypted_secret(enc)
    assert enc != plain and plain not in enc
    assert encrypt_secret(enc) == enc
    assert decrypt_secret(enc) == plain
    assert decrypt_secret("legacy_plaintext_pw") == "legacy_plaintext_pw"

    admin_hdr = {"Authorization": f"Bearer {create_access_token('p1_admin', UserRole.ADMIN.value)}"}
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        # 1. Creating NVR stores encrypted password in DB, while DahuaClient receives plaintext
        r_nvr = await ac.post(
            "/api/v1/nvrs",
            headers=admin_hdr,
            json={
                "name": "Encrypted NVR",
                "ip": "10.99.0.10",
                "port": 80,
                "username": "admin",
                "password": plain,
            },
        )
        assert r_nvr.status_code == 201
        nvr_id = r_nvr.json()["id"]

        async with phase1_db() as db:
            nvr_row = (await db.execute(select(NVR).where(NVR.id == nvr_id))).scalar_one()
            assert is_encrypted_secret(nvr_row.password)
            assert plain not in nvr_row.password
            client = build_dahua_client(nvr_row)
            assert client.password == plain

        # 2. Saving Telegram config encrypts bot_token in DB and NEVER returns raw bot_token in API
        raw_bot_token = "999888777:AAH_SUPER_SECRET_BOT_TOKEN_987654"
        r_save = await ac.post(
            "/api/v1/settings/telegram",
            headers=admin_hdr,
            json={
                "bot_token": raw_bot_token,
                "chat_id": "-100123456789",
                "enabled": True,
            },
        )
        assert r_save.status_code == 200
        save_cfg = r_save.json()["config"]
        assert "bot_token" not in save_cfg
        assert save_cfg["has_token"] is True
        assert save_cfg["bot_token_masked"].endswith("7654")
        assert raw_bot_token not in str(save_cfg)

        r_get = await ac.get("/api/v1/settings/telegram", headers=admin_hdr)
        assert r_get.status_code == 200
        get_cfg = r_get.json()
        assert "bot_token" not in get_cfg
        assert get_cfg["has_token"] is True
        assert raw_bot_token not in str(get_cfg)

        async with phase1_db() as db:
            raw_row = (
                await db.execute(select(SystemSetting).where(SystemSetting.key == SETTING_TELEGRAM_BOT_TOKEN))
            ).scalar_one()
            assert is_encrypted_secret(raw_row.value)
            assert raw_bot_token not in raw_row.value
            decrypted_cfg = await SystemSettingsService.get_telegram_config(db=db)
            assert decrypted_cfg["bot_token"] == raw_bot_token

        # 3. Updating other settings with empty bot_token preserves existing stored token
        r_keep = await ac.post(
            "/api/v1/settings/telegram",
            headers=admin_hdr,
            json={"bot_token": "", "chat_id": "-100999999999"},
        )
        assert r_keep.status_code == 200
        assert r_keep.json()["config"]["has_token"] is True
        async with phase1_db() as db:
            decrypted_cfg2 = await SystemSettingsService.get_telegram_config(db=db)
            assert decrypted_cfg2["bot_token"] == raw_bot_token


@pytest.mark.asyncio
async def test_nvr_test_connection_blocks_password_exfiltration_on_host_change(phase1_db, monkeypatch):
    called_hosts = []

    async def fake_test_conn(self):
        called_hosts.append((self.ip, self.port, self.scheme, self.password))
        return {"success": True, "status_code": 200, "message": "OK"}

    monkeypatch.setattr(DahuaClient, "test_connection_detailed", fake_test_conn)

    async with phase1_db() as db:
        nvr = NVR(
            name="Protected NVR",
            ip="10.50.0.10",
            port=80,
            scheme="http",
            username="admin",
            password=encrypt_secret("RealCameraSecret99"),
            status=NVRStatus.ONLINE,
        )
        db.add(nvr)
        await db.commit()
        nvr_id = nvr.id

    admin_hdr = {"Authorization": f"Bearer {create_access_token('p1_admin', UserRole.ADMIN.value)}"}
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        # Changing IP, port, or scheme without supplying password MUST be rejected
        for tampered in [
            {"ip": "169.254.169.254", "port": 80, "scheme": "http"},
            {"ip": "10.50.0.10", "port": 8080, "scheme": "http"},
            {"ip": "10.50.0.10", "port": 80, "scheme": "https"},
        ]:
            r_bad = await ac.post(
                "/api/v1/nvrs/test-connection",
                headers=admin_hdr,
                json={"nvr_id": nvr_id, "username": "admin", "password": None, **tampered},
            )
            assert r_bad.status_code == 200
            assert r_bad.json()["success"] is False
            assert r_bad.json()["status_code"] == 400
        assert called_hosts == []

        # Exact matching ip/port/scheme with password=None succeeds using decrypted DB password
        r_ok = await ac.post(
            "/api/v1/nvrs/test-connection",
            headers=admin_hdr,
            json={"nvr_id": nvr_id, "ip": "10.50.0.10", "port": 80, "scheme": "http", "username": "admin", "password": None},
        )
        assert r_ok.status_code == 200
        assert r_ok.json()["success"] is True
        assert called_hosts == [("10.50.0.10", 80, "http", "RealCameraSecret99")]


@pytest.mark.asyncio
async def test_google_sheets_webhook_ssrf_allowlist_and_redirect_guard(monkeypatch):
    bad_urls = [
        "http://127.0.0.1:8000/internal",
        "http://169.254.169.254/latest/meta-data/",
        "https://evil.example.com/macros/s/abc/exec",
        "http://script.google.com/macros/s/abc/exec",
        "https://script.google.com:8443/macros/s/abc/exec",
        "https://user:pass@script.google.com/macros/s/abc/exec",
    ]
    for bad_url in bad_urls:
        res = await GoogleSheetsService.post_to_webhook(bad_url, {"action": "ping"})
        assert res["success"] is False

    # Simulate malicious 302 redirect from script.google.com -> internal host (must be blocked)
    async def fake_post(self, url, **kwargs):
        req = httpx.Request("POST", url)
        return httpx.Response(302, headers={"location": "http://127.0.0.1:6379/"}, request=req)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    res_redir = await GoogleSheetsService.post_to_webhook(
        "https://script.google.com/macros/s/abc/exec",
        {"action": "ping"},
    )
    assert res_redir["success"] is False
    assert "chuyển hướng" in res_redir["message"].lower()


def test_pyproject_database_and_frontend_p0_hardening():
    pyproject_text = (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    deps_section = pyproject_text.split("[build-system]")[0]
    assert '"openpyxl>=3.1.0"' in deps_section
    assert '"aiosqlite>=0.20.0"' in deps_section

    db_text = (PROJECT_ROOT / "src" / "core" / "database.py").read_text(encoding="utf-8")
    assert "BOOLEAN NOT NULL DEFAULT TRUE" in db_text
    assert "BOOLEAN NOT NULL DEFAULT 1" not in db_text

    # Ensure zero inline onclick string-interpolated escapeHtml XSS sinks in hardened JS views
    for js_rel in ("nvrs.js", "cameras.js", "dashboard.js", "users.js"):
        js_text = (PROJECT_ROOT / "src" / "static" / "js" / js_rel).read_text(encoding="utf-8")
        assert not re.search(r"onclick=\"[^\"]*'\$\{escapeHtml\(", js_text), f"Unsafe onclick XSS pattern found in {js_rel}"
