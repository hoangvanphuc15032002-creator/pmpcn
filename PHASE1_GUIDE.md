# GIAI ĐOẠN 1 (P0) — TÀI LIỆU NÂNG CẤP BẢO MẬT & SỬA LỖI DEPLOY (`DA camera` / NVR SOC Center)

Tài liệu này tổng hợp đầy đủ các hạng mục **Giai đoạn 1 (P0)** đã triển khai cho dự án **DA camera (NVR SOC Center)** nhằm vá các lỗ hổng bảo mật nghiêm trọng (SSE không xác thực, mật khẩu NVR/token lưu plain-text, SSRF, DOM XSS) và khắc phục các lỗi chặn chạy Docker/PostgreSQL.

---

## 1. Phạm Vi & Danh Sách Hạng Mục Đã Triển Khai

| STT | Hạng mục | Tệp thay đổi | Vấn đề đã vá |
| :---: | :--- | :--- | :--- |
| 1 | **Xác thực SSE Stream & Trạng thái Stream** | `src/api/v1/events.py`, `src/static/js/cameras.js`, `src/static/js/auth.js`, `src/static/js/app.js` | - Bắt buộc đăng nhập (`get_current_user`) cho `GET /api/v1/events/status`.<br>- Bổ sung `POST /api/v1/events/ticket` phát hành **ticket dùng 1 lần (hạn 60 giây)** dành riêng cho `EventSource` (không đưa JWT dài hạn lên URL).<br>- `GET /api/v1/events/stream` yêu cầu `?ticket=` hợp lệ hoặc `Authorization: Bearer <jwt>`.<br>- Gỡ bỏ auto-connect SSE trước khi đăng nhập; chỉ mở SSE sau khi login/`/auth/me` thành công và tự đóng kết nối khi đăng xuất (`clearSession()`). |
| 2 | **Mã hóa Fernet cho mật khẩu NVR & Token lưu trữ + Che `bot_token` ở API** | `src/core/config.py`, `src/core/security.py`, `src/api/v1/nvrs.py`, `src/api/v1/events.py`, `src/services/camera_monitor.py`, `src/services/event_stream.py`, `src/services/system_settings_service.py`, `src/api/v1/settings.py`, `src/static/js/settings.js` | - Mã hóa `nvrs.password`, `telegram_bot_token`, `gsheet_secret_token` bằng **Fernet (`cryptography`)** với tiền tố `enc:v1:`.<br>- **Tương thích ngược hoàn toàn với `nvr_management.db` hiện có:** các bản ghi plain-text cũ vẫn được `decrypt_secret()` đọc trong suốt mà không lỗi, và tự chuyển sang mã hóa khi cập nhật.<br>- `GET/POST /api/v1/settings/telegram` loại bỏ hoàn toàn trường `bot_token` gốc, chỉ trả `bot_token_masked` + `has_token`. Ô nhập token trên Web để trống khi giữ nguyên token cũ. |
| 3 | **Vá lỗ hổng trích xuất mật khẩu NVR & SSRF** | `src/api/v1/nvrs.py`, `src/services/google_sheets_service.py` | - `POST /api/v1/nvrs/test-connection`: chỉ cho tái sử dụng mật khẩu lưu DB của `nvr_id` khi `ip`, `port`, và `scheme` khớp nguyên bản với bản ghi NVR đó; nếu thay đổi host/port/scheme phải nhập lại mật khẩu.<br>- `GoogleSheetsService.post_to_webhook`: chỉ chấp nhận `https://script.google.com/...` (cổng 443, không nhúng user/pass), tắt `follow_redirects=True` và kiểm tra từng bước chuyển hướng 302 chỉ cho phép tới `script.google.com` / `script.googleusercontent.com`. |
| 4 | **Sửa lỗi chặn Build Docker, PostgreSQL & Múi giờ GMT+7** | `pyproject.toml`, `src/core/database.py`, `src/models/nvr.py`, `Dockerfile`, `docker-compose.yml`, `.env.example` | - Bổ sung `openpyxl>=3.1.0` và `aiosqlite>=0.20.0` vào `[project].dependencies`; gỡ `aiohttp` và `psycopg2-binary` thừa.<br>- Sửa `BOOLEAN NOT NULL DEFAULT 1` → `BOOLEAN NOT NULL DEFAULT TRUE` (`database.py`) và `server_default=text("true")` (`models/nvr.py`) để chạy chuẩn trên cả SQLite và PostgreSQL 17.<br>- Cài `tzdata` và đặt `TZ=Asia/Ho_Chi_Minh` trong `Dockerfile` & `docker-compose.yml` để lịch ca trực 07:00/14:00 không bị lệch 7 tiếng theo UTC. |
| 5 | **Vá DOM XSS trong `onclick="..."`** | `src/static/js/nvrs.js`, `src/static/js/cameras.js`, `src/static/js/dashboard.js`, `src/static/js/users.js` | Chuyển các nút `onclick="fn('${escapeHtml(...)}')"` (vẫn dễ bị phá chuỗi khi tên NVR/Camera/User có dấu `'`) sang thuộc tính `data-*` + đọc `this.dataset.*`. |

---

## 2. Hướng Dẫn Cấu Hình & Nâng Cấp

### 2.1. Biến môi trường mới (`.env`)
Tham khảo `.env.example`:

```env
# Múi giờ Việt Nam cho lịch ca trực & báo cáo
TZ=Asia/Ho_Chi_Minh

# Khóa Fernet chuyên dụng để mã hóa mật khẩu NVR, Telegram Bot Token & Google Sheets Secret.
# Tạo mới bằng lệnh:
#   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
# (Nếu để trống, hệ thống tự dẫn xuất khóa từ JWT_SECRET_KEY để mã hóa ngay mà không gián đoạn.)
ENCRYPTION_KEY=
```

> **Lưu ý quan trọng khi thiết lập `ENCRYPTION_KEY`:**
> - Hãy sao lưu `ENCRYPTION_KEY` an toàn cùng với bản sao lưu CSDL. Nếu đổi `ENCRYPTION_KEY` sau khi đã có NVR/token mã hóa, các giá trị cũ cần được nhập lại.
> - Với dữ liệu `nvr_management.db` cũ đang lưu mật khẩu dạng plain-text: hệ thống **tiếp tục chạy bình thường ngay lập tức** nhờ cơ chế đọc fallback trong suốt; lần lưu/cập nhật NVR hoặc dùng *Bulk Credentials* tiếp theo sẽ tự mã hóa toàn bộ sang `enc:v1:`.

### 2.2. Nâng cấp & Khởi chạy lại
- **Chạy Docker:**
  ```bash
  docker compose up -d --build
  ```
- **Chạy cục bộ Windows:** Khởi động lại `run_server.bat` và nhấn **Ctrl + F5** trên trình duyệt để nạp JS mới (xác thực SSE + form Telegram che token).

---

## 3. Kiểm Thử Xác Minh

Chạy toàn bộ bộ kiểm thử (gồm 9 file test sẵn có + bộ test P0 mới `tests/test_phase1_security.py`):

```bash
pytest -v
```

### Các kịch bản P0 đã kiểm chứng tự động
- `test_sse_endpoints_require_authentication_and_single_use_ticket`: Xác minh 401 khi chưa đăng nhập trên `/events/status`, `/events/stream`, `/events/ticket`; ticket dùng đúng 1 lần rồi hết hiệu lực.
- `test_nvr_password_and_telegram_token_encrypted_and_masked`: Xác minh mật khẩu NVR & Telegram token lưu `enc:v1:...` trong DB, tương thích ngược plain-text, API `/settings/telegram` không bao giờ trả `bot_token` gốc, và lưu form để trống token vẫn giữ nguyên token cũ.
- `test_nvr_test_connection_blocks_password_exfiltration_on_host_change`: Chặn truyền `nvr_id` với `password=None` kèm thay đổi `ip`/`port`/`scheme`; cho phép khi khớp nguyên bản.
- `test_google_sheets_webhook_ssrf_allowlist_and_redirect_guard`: Chặn URL nội bộ/HTTP/domain lạ và chặn redirect 302 ra ngoài `script.google.com`/`script.googleusercontent.com`.
- `test_pyproject_database_and_frontend_p0_hardening`: Xác minh `pyproject.toml`, SQL boolean `DEFAULT TRUE` và không còn mẫu `onclick="...escapeHtml(..."` dễ dính XSS.
