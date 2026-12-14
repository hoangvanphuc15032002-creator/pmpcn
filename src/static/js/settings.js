/**
 * Enterprise NVR Management System - System & Telegram Settings Module
 */

let cachedTelegramConfig = null;

/**
 * Load Telegram Settings into Form
 */
async function loadTelegramSettingsData() {
    if (!hasRole([ROLES.SUPER_ADMIN, ROLES.ADMIN])) return;

    try {
        const data = await apiRequest('/settings/telegram');
        cachedTelegramConfig = data;

        const enabledInput = document.getElementById('teleCfgEnabled');
        const tokenInput = document.getElementById('teleCfgToken');
        const chatIdInput = document.getElementById('teleCfgChatId');
        const shiftAlertsInput = document.getElementById('teleCfgShiftAlerts');
        const emergencyAlertsInput = document.getElementById('teleCfgEmergencyAlerts');
        const cameraAlertsInput = document.getElementById('teleCfgCameraAlerts');
        const cameraPollInput = document.getElementById('teleCfgCameraPollInterval');
        const nvrPollInput = document.getElementById('teleCfgNvrPollInterval');
        const uiRefreshInput = document.getElementById('teleCfgUiRefreshInterval');
        const morningInput = document.getElementById('teleCfgMorningStart');
        const afternoonInput = document.getElementById('teleCfgAfternoonStart');
        const statusBadge = document.getElementById('teleStatusBadge');

        if (enabledInput) enabledInput.checked = !!data.enabled;
        if (tokenInput) tokenInput.value = data.bot_token || '';
        if (chatIdInput) chatIdInput.value = data.chat_id || '';
        if (shiftAlertsInput) shiftAlertsInput.checked = data.shift_alerts !== false;
        if (emergencyAlertsInput) emergencyAlertsInput.checked = data.emergency_alerts !== false;
        if (cameraAlertsInput) cameraAlertsInput.checked = data.camera_alerts !== false;
        if (cameraPollInput) cameraPollInput.value = data.camera_poll_interval_seconds || 60;
        if (nvrPollInput) nvrPollInput.value = data.nvr_poll_interval_minutes || 5;
        if (uiRefreshInput) uiRefreshInput.value = data.ui_refresh_interval_seconds || 30;
        if (morningInput) morningInput.value = data.morning_start || '07:00';
        if (afternoonInput) afternoonInput.value = data.afternoon_start || '14:00';

        applyPollingConfigToUI(data);

        if (statusBadge) {
            if (data.enabled && data.has_token && data.has_chat_id) {
                statusBadge.className = 'badge badge-online text-xs';
                statusBadge.innerHTML = '<span class="status-dot online"></span>Đang Hoạt Động';
            } else if (data.has_token || data.has_chat_id) {
                statusBadge.className = 'badge badge-warning text-xs';
                statusBadge.innerHTML = '<span class="status-dot warning"></span>Cần Kiểm Tra';
            } else {
                statusBadge.className = 'badge badge-offline text-xs';
                statusBadge.innerHTML = '<span class="status-dot offline"></span>Chưa Cấu Hình';
            }
        }
    } catch (err) {
        console.error('Failed to load telegram settings:', err);
        showToast(`Không thể tải cấu hình Telegram: ${err.message}`, 'error');
    }
}

/**
 * Save Telegram Settings
 */
async function handleSaveTelegramSettings(event) {
    if (event) event.preventDefault();

    const btn = document.getElementById('btnSaveTeleSettings');
    const originalText = btn ? btn.innerHTML : '';
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<i class="ph ph-spinner-gap animate-spin text-sm"></i><span>Đang lưu...</span>';
    }

    try {
        const pollSec = parseInt(document.getElementById('teleCfgCameraPollInterval')?.value || '60', 10);
        const nvrMin = parseInt(document.getElementById('teleCfgNvrPollInterval')?.value || '5', 10);
        const uiSec = parseInt(document.getElementById('teleCfgUiRefreshInterval')?.value || '30', 10);
        const payload = {
            enabled: document.getElementById('teleCfgEnabled')?.checked,
            bot_token: document.getElementById('teleCfgToken')?.value.trim(),
            chat_id: document.getElementById('teleCfgChatId')?.value.trim(),
            shift_alerts: document.getElementById('teleCfgShiftAlerts')?.checked,
            emergency_alerts: document.getElementById('teleCfgEmergencyAlerts')?.checked,
            camera_alerts: document.getElementById('teleCfgCameraAlerts')?.checked,
            camera_poll_interval_seconds: Number.isFinite(pollSec) ? Math.max(15, Math.min(3600, pollSec)) : 60,
            nvr_poll_interval_minutes: Number.isFinite(nvrMin) ? Math.max(1, Math.min(60, nvrMin)) : 5,
            ui_refresh_interval_seconds: Number.isFinite(uiSec) ? Math.max(10, Math.min(300, uiSec)) : 30,
            morning_start: document.getElementById('teleCfgMorningStart')?.value.trim(),
            afternoon_start: document.getElementById('teleCfgAfternoonStart')?.value.trim(),
        };

        const res = await apiRequest('/settings/telegram', 'POST', payload);
        if (res && res.config) {
            applyPollingConfigToUI(res.config);
        }
        showToast(res.message || 'Cấu hình đã được lưu thành công!', 'success');
        await loadTelegramSettingsData();
    } catch (err) {
        console.error('Save failed:', err);
        showToast(`Lỗi khi lưu cấu hình: ${err.message}`, 'error');
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = originalText;
        }
    }
}

/**
 * Test Telegram Connection
 */
async function testTelegramConnectionAction() {
    const token = document.getElementById('teleCfgToken')?.value.trim();
    const chatId = document.getElementById('teleCfgChatId')?.value.trim();

    const isLight = document.documentElement.classList.contains('light');
    if (!token || !chatId) {
        Swal.fire({
            icon: 'info',
            title: 'Thiếu thông tin',
            text: 'Vui lòng nhập Bot Token và Chat ID trước khi kiểm tra!',
            background: isLight ? '#ffffff' : '#101216',
            color: isLight ? '#111317' : '#f4f4f6',
            confirmButtonColor: '#d97706',
        });
        return;
    }

    const btn = document.getElementById('btnTestTele');
    const originalText = btn ? btn.innerHTML : '';
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<i class="ph ph-spinner-gap animate-spin text-sm"></i><span>Đang kiểm tra...</span>';
    }

    try {
        const res = await apiRequest('/settings/telegram/test', 'POST', {
            bot_token: token,
            chat_id: chatId,
        });

        if (res.success) {
            Swal.fire({
                icon: 'success',
                title: 'Kết Nối Telegram Thành Công',
                html: `
                    <div class="text-left text-xs space-y-2 mt-2 font-sans">
                        <p>${escapeHtml(res.message)}</p>
                        <p class="text-emerald-400 font-semibold">&bull; Hệ thống đã gửi tin nhắn thử nghiệm tới nhóm Telegram.</p>
                        <p class="text-slate-400">&bull; Vui lòng mở ứng dụng Telegram để kiểm tra tin nhắn xác nhận.</p>
                    </div>
                `,
                background: isLight ? '#ffffff' : '#101216',
                color: isLight ? '#111317' : '#f4f4f6',
                confirmButtonColor: '#d97706',
            });
            await loadTelegramSettingsData();
        } else {
            Swal.fire({
                icon: 'error',
                title: 'Kết Nối Thất Bại',
                text: res.message,
                background: isLight ? '#ffffff' : '#101216',
                color: isLight ? '#111317' : '#f4f4f6',
                confirmButtonColor: '#f43f5e',
            });
        }
    } catch (err) {
        console.error('Test connection error:', err);
        showToast(`Lỗi kiểm tra kết nối: ${err.message}`, 'error');
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = originalText;
        }
    }
}

/**
 * Send Test Shift Report to Telegram
 */
async function sendTestShiftReportAction() {
    const btn = document.getElementById('btnTestReportTele');
    const originalText = btn ? btn.innerHTML : '';
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<i class="ph ph-spinner-gap animate-spin text-sm"></i><span>Đang gửi...</span>';
    }

    try {
        const res = await apiRequest('/settings/telegram/send-test-report', 'POST');
        if (res.success) {
            showToast('Đã thực hiện kiểm tra và gửi báo cáo ca vào nhóm Telegram!', 'success');
        } else {
            const isLight = document.documentElement.classList.contains('light');
            Swal.fire({
                icon: 'warning',
                title: 'Không thể gửi Telegram',
                text: res.message,
                background: isLight ? '#ffffff' : '#101216',
                color: isLight ? '#111317' : '#f4f4f6',
                confirmButtonColor: '#d97706',
            });
        }
    } catch (err) {
        showToast(`Lỗi: ${err.message}`, 'error');
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = originalText;
        }
    }
}

// =============================================================================
// DYNAMIC SCAN & AUTO-REFRESH INTERVALS CONFIGURATION
// =============================================================================

function applyPollingConfigToUI(cfg) {
    if (!cfg) return;
    const camSec = Math.max(15, Math.min(3600, Number(cfg.camera_poll_interval_seconds) || 60));
    const nvrMin = Math.max(1, Math.min(60, Number(cfg.nvr_poll_interval_minutes) || 5));
    const uiSec = Math.max(10, Math.min(300, Number(cfg.ui_refresh_interval_seconds) || 30));

    AppState.pollingConfig = {
        camera_poll_interval_seconds: camSec,
        nvr_poll_interval_minutes: nvrMin,
        ui_refresh_interval_seconds: uiSec,
    };
    AppState.autoRefreshSeconds = uiSec;
    if (!Number.isFinite(AppState.countdownSeconds) || AppState.countdownSeconds > uiSec || AppState.countdownSeconds <= 0) {
        AppState.countdownSeconds = uiSec;
    }

    const timerEl = document.getElementById('countdownTimer');
    if (timerEl) timerEl.textContent = `${AppState.countdownSeconds}s`;

    const dashLabel = document.getElementById('dashPollingSummaryLabel');
    if (dashLabel) {
        const camTxt = camSec >= 60 && camSec % 60 === 0 ? `${camSec / 60}p` : `${camSec}s`;
        dashLabel.textContent = `Chu kỳ: ${camTxt} / ${nvrMin}p`;
    }

    const camBgBadge = document.getElementById('camBgPollBadge');
    if (camBgBadge) {
        const camTxt = camSec >= 60 && camSec % 60 === 0 ? `${camSec / 60} phút/lần` : `${camSec}s/lần`;
        camBgBadge.innerHTML = `<span class="status-dot online"></span><span>Quét nền: ${camTxt}</span>`;
    }

    const setVal = (id, v) => {
        const el = document.getElementById(id);
        if (el) el.value = String(v);
    };
    setVal('teleCfgCameraPollInterval', camSec);
    setVal('teleCfgNvrPollInterval', nvrMin);
    setVal('teleCfgUiRefreshInterval', uiSec);
    setVal('pollModalCameraSec', camSec);
    setVal('pollModalNvrMin', nvrMin);
    setVal('pollModalUiSec', uiSec);
}

async function loadPollingSettings() {
    if (!AppState.token) return null;
    try {
        const cfg = await apiRequest('/settings/polling');
        applyPollingConfigToUI(cfg);
        return cfg;
    } catch (err) {
        // Graceful fallback if backend process hasn't restarted yet to register /settings/polling
        const savedLocal = localStorage.getItem('nvr_polling_fallback');
        if (savedLocal) {
            try {
                applyPollingConfigToUI(JSON.parse(savedLocal));
            } catch {}
        }
        if (hasRole([ROLES.SUPER_ADMIN, ROLES.ADMIN])) {
            try {
                const tele = await apiRequest('/settings/telegram');
                if (tele) {
                    applyPollingConfigToUI({
                        camera_poll_interval_seconds: tele.camera_poll_interval_seconds || 60,
                        nvr_poll_interval_minutes: tele.nvr_poll_interval_minutes || 5,
                        ui_refresh_interval_seconds: tele.ui_refresh_interval_seconds || AppState.autoRefreshSeconds || 30,
                    });
                }
            } catch {}
        }
        return null;
    }
}

function setPollingPreset(inputId, value) {
    const el = document.getElementById(inputId);
    if (el) {
        el.value = String(value);
        el.focus();
    }
}

async function openPollingSettingsModal() {
    if (!hasRole([ROLES.SUPER_ADMIN, ROLES.ADMIN, ROLES.MANAGER])) {
        showToast('Chỉ tài khoản Manager / Admin mới có quyền chỉnh chu kỳ quét.', 'info');
        return;
    }
    const modal = document.getElementById('modalPollingSettings');
    if (!modal) return;

    if (AppState.pollingConfig) {
        applyPollingConfigToUI(AppState.pollingConfig);
    }
    modal.classList.remove('hidden');
    await loadPollingSettings();
}

function closePollingSettingsModal() {
    const modal = document.getElementById('modalPollingSettings');
    if (modal) modal.classList.add('hidden');
}

async function _savePollingIntervals(camSecRaw, nvrMinRaw, uiSecRaw, triggerBtn = null) {
    const camSec = Math.max(15, Math.min(3600, parseInt(camSecRaw, 10) || 60));
    const nvrMin = Math.max(1, Math.min(60, parseInt(nvrMinRaw, 10) || 5));
    const uiSec = Math.max(10, Math.min(300, parseInt(uiSecRaw, 10) || 30));

    const originalHtml = triggerBtn ? triggerBtn.innerHTML : '';
    if (triggerBtn) {
        triggerBtn.disabled = true;
        triggerBtn.innerHTML = '<i class="ph ph-spinner-gap animate-spin text-base"></i><span>Đang lưu...</span>';
    }

    try {
        const res = await apiRequest('/settings/polling', 'POST', {
            camera_poll_interval_seconds: camSec,
            nvr_poll_interval_minutes: nvrMin,
            ui_refresh_interval_seconds: uiSec,
        });
        const saved = (res && res.config) || {
            camera_poll_interval_seconds: camSec,
            nvr_poll_interval_minutes: nvrMin,
            ui_refresh_interval_seconds: uiSec,
        };
        localStorage.setItem('nvr_polling_fallback', JSON.stringify(saved));
        AppState.countdownSeconds = saved.ui_refresh_interval_seconds;
        applyPollingConfigToUI(saved);
        showToast(
            `Đã áp dụng: Camera ${saved.camera_poll_interval_seconds}s · Ổ cứng ${saved.nvr_poll_interval_minutes} phút · Web ${saved.ui_refresh_interval_seconds}s`,
            'success'
        );
        return true;
    } catch (err) {
        const is404 = String(err.message || '').toLowerCase().includes('not found');
        if (is404) {
            // Fallback: apply Web UI refresh locally & persist camera_poll_interval_seconds via /settings/telegram if Admin
            const fallbackCfg = {
                camera_poll_interval_seconds: camSec,
                nvr_poll_interval_minutes: nvrMin,
                ui_refresh_interval_seconds: uiSec,
            };
            localStorage.setItem('nvr_polling_fallback', JSON.stringify(fallbackCfg));
            AppState.countdownSeconds = uiSec;
            applyPollingConfigToUI(fallbackCfg);
            if (hasRole([ROLES.SUPER_ADMIN, ROLES.ADMIN])) {
                await apiRequest('/settings/telegram', 'POST', {
                    camera_poll_interval_seconds: camSec,
                }).catch(() => {});
            }
            showToast(
                'Server chưa khởi động lại để nạp API mới! Đã tạm áp dụng Web/Camera — hãy tắt và chạy lại run_server.bat để áp dụng đủ cả chu kỳ Ổ cứng.',
                'warning'
            );
            return true;
        }
        console.error('Save polling settings failed:', err);
        showToast(`Lỗi lưu chu kỳ quét: ${err.message}`, 'error');
        return false;
    } finally {
        if (triggerBtn) {
            triggerBtn.disabled = false;
            triggerBtn.innerHTML = originalHtml;
        }
    }
}

async function handleSavePollingSettingsModal(event) {
    if (event) event.preventDefault();
    const ok = await _savePollingIntervals(
        document.getElementById('pollModalCameraSec')?.value,
        document.getElementById('pollModalNvrMin')?.value,
        document.getElementById('pollModalUiSec')?.value,
        document.getElementById('btnSubmitPollingModal')
    );
    if (ok) closePollingSettingsModal();
}

async function handleSavePollingOnlyFromSettings() {
    await _savePollingIntervals(
        document.getElementById('teleCfgCameraPollInterval')?.value,
        document.getElementById('teleCfgNvrPollInterval')?.value,
        document.getElementById('teleCfgUiRefreshInterval')?.value,
        document.getElementById('btnSavePollingOnly')
    );
}
