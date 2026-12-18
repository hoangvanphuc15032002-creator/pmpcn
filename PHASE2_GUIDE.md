# Hướng Dẫn Triển Khai Giai Đoạn 2 (P1 — Ổn Định Dữ Liệu, Hiệu Năng & Nghiệp Vụ) — DA camera

> Tài liệu này tổng hợp toàn bộ nâng cấp **P1 (Phase 2)** đã triển khai cho hệ thống **NVR SOC Center (`DA camera`)**, tập trung chống double-polling worker, loại bỏ truy vấn thừa, hoàn thiện migration PostgreSQL, gia cố Auth/RBAC/Upload và sửa các lỗi nghiệp vụ cốt lõi.

---

## 1. Tóm Tắt Các Hạng Mục Đã Sửa

| # | Nhóm vấn đề | File đã sửa / tạo mới | Nội dung thay đổi |
|---|---|---|---|
| 1 | **Chống double-polling & bảo vệ secret production** | `src/core/config.py`, `src/main.py`, `docker-compose.yml`, `.env.example` | Thêm cờ `ENABLE_EMBEDDED_POLLERS` (mặc định `true`), `TRUST_PROXY` (mặc định `false`) và `validate_production_security()` ép fail-fast khi `ENVIRONMENT=production` vẫn dùng `JWT_SECRET_KEY` hoặc `FIRST_SUPER_ADMIN_PASSWORD` mặc định. Đưa container `worker` trong `docker-compose.yml` vào `profiles: ["worker"]` để `docker compose up -d` chạy single-node không trùng lặp poller. |
| 2 | **Giảm 12 query → 1 query & atomic transaction** | `src/services/system_settings_service.py` | Thêm `get_all_values()` đọc toàn bộ `system_settings` chỉ bằng **1 lệnh `SELECT`** duy nhất cho `get_telegram_config()` và `get_google_sheets_config()`. Chuyển `set_value(..., db=db)` từ `db.commit()` sang `db.flush()` để không cắt đứt transaction giữa request. |
| 3 | **Hoàn thiện Alembic migration `003`** | `alembic/versions/003_complete_schema_and_constraints.py` | Bổ sung idempotent các bảng còn thiếu trên PostgreSQL (`cameras`, `shift_inspections`, `system_settings`), cột `nvrs.check_storage` (`BOOLEAN DEFAULT TRUE`), và 3 unique index chống trùng bản ghi: `uq_nvrs_ip_port`, `uq_cameras_nvr_channel`, `uq_shift_date_type_nvr`. |
| 4 | **Tương thích `TIMESTAMPTZ` trên PostgreSQL khi xuất báo cáo** | `src/services/report_export_service.py` | `resolve_report_period()` trả cả `utc_start_aware`/`utc_end_aware` và `utc_start_naive`/`utc_end_naive`; hàm `_resolve_utc_bounds(db, period)` tự chọn timezone-aware UTC trên PostgreSQL (`asyncpg`) và naive UTC trên SQLite. |
| 5 | **Login brute-force rate-limit** | `src/api/v1/auth.py` | Khóa tạm IP sau 5 lần đăng nhập sai trong 5 phút (HTTP `429`), tôn trọng `TRUST_PROXY` để chống giả mạo `X-Forwarded-For`, tự dọn bộ nhớ theo cửa sổ trượt và reset khi đăng nhập thành công. |
| 6 | **RBAC xóa lịch sử, giới hạn upload 15MB & xử lý enum lỗi** | `src/api/v1/shifts.py`, `src/services/shift_service.py` | Siết `DELETE /api/v1/shifts/clear-history` lên `require_admin_or_super` (chặn `MANAGER`). Đọc có giới hạn `15MB` ở cả `/shifts/import/file` và `/shifts/import/preview-file`. Chuyển `status`/`shift_type` không hợp lệ ở `/shifts/monthly` thành HTTP `400` thay vì `500`. |
| 7 | **Chống Super Admin tự khóa/tự hạ quyền** | `src/api/v1/users.py` | Sửa type `role: Optional[UserRole] = Query(None)` và chặn `PUT /api/v1/users/{self_id}` khi Super Admin tự set `is_active=false` hoặc đổi `role` khác `SUPER_ADMIN` (trả `403`). |
| 8 | **Chống CSV Formula Injection** | `src/api/v1/cameras.py` | Thêm `_sanitize_csv_cell()` chèn dấu `'` trước các chuỗi bắt đầu bằng `=`, `+`, `-`, `@`, `\t`, `\r` khi xuất CSV (`/api/v1/cameras/export`). |
| 9 | **Giờ ca trực động & tôn trọng `check_storage=False`** | `src/services/shift_service.py`, `src/services/event_stream.py` | `get_current_shift_type()` và `perform_shift_inspection()` đọc giờ ca `morning_start` / `afternoon_start` cấu hình động từ DB (vẫn giữ mặc định `07:00`/`14:00`). `event_stream.py` bỏ qua cờ lỗi ổ cứng trên đầu ghi `check_storage=False`. |
| 10 | **Sửa rò rỉ bộ nhớ Blob URL & giữ nguyên phân trang NVR khi có SSE** | `src/static/js/cameras.js` | Gọi `URL.revokeObjectURL()` khi tải snapshot mới hoặc đóng modal. Cập nhật trực tiếp `NvrPageState.items` và gọi `renderNvrsList(NvrPageState.items)` thay vì ghi đè bằng `AppState.nvrs`. |

---

## 2. Cấu Hình Triển Khai & Lưu Ý Vận Hành

1. **Chế độ mặc định (Single-node SOC — khuyên dùng)**:
   ```bash
   docker compose up -d --build
   ```
   - `web` chạy cả API + 4 background pollers (`ENABLE_EMBEDDED_POLLERS=true`).
   - Container `worker` không tự bật nhờ `profiles: ["worker"]`, tránh hoàn toàn double-polling vào đầu ghi Dahua.
2. **Chế độ tách Worker (tuỳ chọn cho tải lớn)**:
   - Đặt `ENABLE_EMBEDDED_POLLERS=false` trong `.env`, sau đó chạy:
     ```bash
     docker compose --profile worker up -d --build
     ```
3. **Production checklist (`.env`)**:
   - Khi `ENVIRONMENT=production`, bắt buộc đổi `JWT_SECRET_KEY` (từ `openssl rand -hex 32`) và `FIRST_SUPER_ADMIN_PASSWORD` khỏi giá trị mặc định, nếu không ứng dụng sẽ từ chối khởi động sớm (`RuntimeError`).
   - Nếu chạy sau Nginx/Caddy, đặt `TRUST_PROXY=true` để rate-limiter nhận đúng IP thật từ `X-Forwarded-For`.
4. **Chạy Alembic trên PostgreSQL mới**:
   ```bash
   alembic upgrade head
   ```
   Migration `003_complete_schema_and_constraints` hoạt động idempotent trên cả DB sạch lẫn DB đã tạo sẵn qua `init_db()`.

---

## 3. Kiểm Thử Tự Động

Chạy toàn bộ bộ test (bao gồm Phase 1 + Phase 2):

```bash
pytest -v
```

File kiểm thử mới: `tests/test_phase2_reliability.py` xác minh đầy đủ production secret guard, single-query `SystemSettingsService` + rollback atomicity, login rate-limit 429, RBAC `clear-history`, giới hạn upload 15MB, HTTP 400 enum validation, chống Super Admin tự khóa/tự hạ quyền, CSV formula injection, giờ ca trực động, `check_storage=False`, PostgreSQL timezone bounds, chuỗi Alembic `001 → 002 → 003`, và `cameras.js`.
