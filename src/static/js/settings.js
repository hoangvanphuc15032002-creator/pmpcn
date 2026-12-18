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
        if (tokenInput) {
            tokenInput.value = '';
            tokenInput.placeholder = data.has_token && data.bot_token_masked
                ? `Đã lưu (${data.bot_token_masked}) — để trống để giữ nguyên`
                : '123456789:ABCdefGhIJKlmNoPQRsTUVwxyZ';
        }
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

    // Load Google Sheets integration panel alongside Telegram settings
    await loadGoogleSheetsSettings();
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
        const tokenVal = document.getElementById('teleCfgToken')?.value.trim() || '';
        const payload = {
            enabled: document.getElementById('teleCfgEnabled')?.checked,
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
        if (tokenVal) {
            payload.bot_token = tokenVal;
        }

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
    const token = document.getElementById('teleCfgToken')?.value.trim() || '';
    const hasSavedToken = !!(cachedTelegramConfig && cachedTelegramConfig.has_token);
    const chatId = document.getElementById('teleCfgChatId')?.value.trim() || '';

    const isLight = document.documentElement.classList.contains('light');
    if ((!token && !hasSavedToken) || !chatId) {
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
            bot_token: token || null,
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

// =========================================================================
// GOOGLE SHEETS WEBHOOK INTEGRATION (AUTO 07H & 14H + MONTHLY AUTO-TAB)
// =========================================================================

const GsheetUiState = {
    config: null,
    scripts: null,
    activeScriptTab: 'storage',
};

async function loadGoogleSheetsSettings() {
    if (!hasRole([ROLES.SUPER_ADMIN, ROLES.ADMIN])) return null;

    try {
        const data = await apiRequest('/settings/google-sheets');
        GsheetUiState.config = data;

        const enabledEl = document.getElementById('gsheetCfgEnabled');
        const secretEl = document.getElementById('gsheetCfgSecretToken');
        const storageEnEl = document.getElementById('gsheetCfgStorageEnabled');
        const storageUrlEl = document.getElementById('gsheetCfgStorageUrl');
        const cameraEnEl = document.getElementById('gsheetCfgCameraEnabled');
        const cameraUrlEl = document.getElementById('gsheetCfgCameraUrl');
        const perDriveEl = document.getElementById('gsheetCfgPerDriveMultiline');
        const monthHintEl = document.getElementById('gsheetCurrentMonthHint');
        const badgeEl = document.getElementById('gsheetStatusBadge');
        const lastSyncEl = document.getElementById('gsheetLastSyncBox');

        if (enabledEl) enabledEl.checked = Boolean(data.enabled);
        if (secretEl) secretEl.value = data.secret_token || '';
        if (storageEnEl) storageEnEl.checked = data.storage_enabled !== false;
        if (storageUrlEl) storageUrlEl.value = data.storage_webhook_url || '';
        if (cameraEnEl) cameraEnEl.checked = data.camera_enabled !== false;
        if (cameraUrlEl) cameraUrlEl.value = data.camera_webhook_url || '';
        if (perDriveEl) perDriveEl.checked = data.per_drive_multiline !== false;
        if (monthHintEl && data.current_month_sheet) {
            monthHintEl.textContent = data.current_month_sheet;
        }

        if (badgeEl) {
            if (data.is_configured) {
                badgeEl.className = 'badge badge-online text-xs';
                badgeEl.innerHTML = '<span class="status-dot online"></span>Đang Hoạt Động';
            } else if (data.has_storage_url || data.has_camera_url) {
                badgeEl.className = 'badge badge-warning text-xs';
                badgeEl.innerHTML = '<span class="status-dot warning"></span>Đang Tạm Tắt';
            } else {
                badgeEl.className = 'badge badge-neutral text-xs';
                badgeEl.textContent = 'Chưa cấu hình';
            }
        }

        if (lastSyncEl) {
            const ls = data.last_sync;
            if (ls && ls.synced_at) {
                lastSyncEl.classList.remove('hidden');
                lastSyncEl.className = `rounded-md p-3 text-[13px] flex items-start gap-2.5 ${ls.success ? 'status-box-online' : 'status-box-warning'}`;
                lastSyncEl.innerHTML = `
                    <i class="ph ${ls.success ? 'ph-check-circle' : 'ph-warning'} text-base flex-shrink-0 mt-0.5"></i>
                    <div class="min-w-0">
                        <div class="font-semibold">Lần ghi gần nhất: ${formatDate(ls.synced_at)} · Tab <code>${escapeHtml(ls.sheet_name || '')}</code> (${escapeHtml(ls.shift_label || '')})</div>
                        <div class="text-xs opacity-90 mt-0.5 break-words">${escapeHtml(ls.message || '')}</div>
                    </div>
                `;
            } else {
                lastSyncEl.classList.add('hidden');
            }
        }

        renderGsheetColumnMapping(data.nvr_mappings || []);
        return data;
    } catch (err) {
        console.error('Failed to load Google Sheets settings:', err);
        return null;
    }
}

function renderGsheetColumnMapping(nvrMappings) {
    const tbody = document.getElementById('gsheetColumnMapBody');
    if (!tbody) return;

    if (!Array.isArray(nvrMappings) || nvrMappings.length === 0) {
        tbody.innerHTML = `
            <tr>
                <td colspan="3" class="py-4 px-3 text-center text-xs ink-muted">Chưa có thiết bị NVR nào trong hệ thống.</td>
            </tr>
        `;
        return;
    }

    tbody.innerHTML = nvrMappings.map(m => {
        const checkStorage = m.check_storage !== false;
        const modeBadge = checkStorage
            ? '<span class="badge badge-online text-[11px] py-0.5 px-1.5">Kiểm tra HDD</span>'
            : '<span class="badge badge-info text-[11px] py-0.5 px-1.5" title="Đầu ghi chỉ giám sát Camera sẽ tự bỏ qua khi ghi Sheet ổ cứng">Chỉ Cam · Bỏ qua</span>';
        return `
            <tr class="${checkStorage ? '' : 'opacity-65'}">
                <td class="py-2 px-3">
                    <div class="font-semibold ink-primary">${escapeHtml(m.nvr_name)}</div>
                    <div class="text-xs font-mono ink-muted">${escapeHtml(m.ip)}</div>
                </td>
                <td class="py-2 px-3 whitespace-nowrap">${modeBadge}</td>
                <td class="py-2 px-3">
                    <input type="text"
                        data-gsheet-col-nvr="${m.nvr_id}"
                        value="${escapeHtml(m.column_name || '')}"
                        placeholder="${escapeHtml(m.suggested_column || m.nvr_name)}"
                        ${checkStorage ? '' : 'disabled'}
                        class="form-input input-sm text-[13px] w-full">
                </td>
            </tr>
        `;
    }).join('');
}

function _collectGsheetColumnMapFromUI() {
    const map = {};
    document.querySelectorAll('input[data-gsheet-col-nvr]').forEach(inp => {
        const nvrId = inp.getAttribute('data-gsheet-col-nvr');
        if (nvrId) {
            map[String(nvrId)] = (inp.value || '').trim();
        }
    });
    return map;
}

async function handleSaveGoogleSheetsSettings(event) {
    if (event) event.preventDefault();

    const btn = document.getElementById('btnSaveGsheetSettings');
    const origHtml = btn ? btn.innerHTML : '';
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<i class="ph ph-spinner-gap animate-spin text-base"></i><span>Đang lưu...</span>';
    }

    try {
        const payload = {
            enabled: Boolean(document.getElementById('gsheetCfgEnabled')?.checked),
            secret_token: (document.getElementById('gsheetCfgSecretToken')?.value || '').trim(),
            storage_enabled: Boolean(document.getElementById('gsheetCfgStorageEnabled')?.checked),
            storage_webhook_url: (document.getElementById('gsheetCfgStorageUrl')?.value || '').trim(),
            camera_enabled: Boolean(document.getElementById('gsheetCfgCameraEnabled')?.checked),
            camera_webhook_url: (document.getElementById('gsheetCfgCameraUrl')?.value || '').trim(),
            per_drive_multiline: Boolean(document.getElementById('gsheetCfgPerDriveMultiline')?.checked),
            column_map: _collectGsheetColumnMapFromUI(),
        };

        const res = await apiRequest('/settings/google-sheets', 'POST', payload);
        GsheetUiState.scripts = null; // Force regenerate scripts if secret token changed
        showToast(res.message || 'Đã lưu cấu hình Google Sheets!', 'success');
        await loadGoogleSheetsSettings();
    } catch (err) {
        console.error('Save Google Sheets settings failed:', err);
        showToast(`Lỗi lưu cấu hình Google Sheets: ${err.message}`, 'error');
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = origHtml;
        }
    }
}

function regenerateGsheetSecret() {
    const chars = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-';
    let token = '';
    for (let i = 0; i < 24; i++) {
        token += chars.charAt(Math.floor(Math.random() * chars.length));
    }
    const el = document.getElementById('gsheetCfgSecretToken');
    if (el) el.value = token;
    GsheetUiState.scripts = null;
    showToast('Đã tạo Secret Token mới — nhớ nhấn "Lưu cấu hình Google Sheets" và cập nhật vào Apps Script!', 'info');
}

async function copyGsheetSecret() {
    const val = (document.getElementById('gsheetCfgSecretToken')?.value || '').trim();
    if (!val) return;
    try {
        await navigator.clipboard.writeText(val);
        showToast('Đã sao chép Secret Token!', 'success');
    } catch {
        showToast('Không thể truy cập clipboard tự động, vui lòng bôi đen để copy.', 'warning');
    }
}

async function testGoogleSheetsWebhook(target = 'storage') {
    const isCamera = target === 'camera';
    const urlInput = document.getElementById(isCamera ? 'gsheetCfgCameraUrl' : 'gsheetCfgStorageUrl');
    const url = (urlInput?.value || '').trim();
    const secret = (document.getElementById('gsheetCfgSecretToken')?.value || '').trim();

    if (!url) {
        showToast(`Vui lòng dán đường link Webhook của ${isCamera ? 'File 2 (Camera)' : 'File 1 (Ổ cứng)'} trước!`, 'warning');
        return;
    }

    const btn = document.getElementById(isCamera ? 'btnTestGsheetCamera' : 'btnTestGsheetStorage');
    const origHtml = btn ? btn.innerHTML : '';
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<i class="ph ph-spinner-gap animate-spin text-base"></i><span>Đang thử...</span>';
    }

    try {
        const res = await apiRequest('/settings/google-sheets/test', 'POST', {
            target: isCamera ? 'camera' : 'storage',
            webhook_url: url,
            secret_token: secret,
        });
        const isDark = document.documentElement.classList.contains('dark');
        if (res && res.success) {
            const sheetsList = (res.data && Array.isArray(res.data.sheets))
                ? `<div class="mt-2 text-xs opacity-80">Các tab hiện có: <code>${escapeHtml(res.data.sheets.join(', '))}</code></div>`
                : '';
            Swal.fire({
                icon: 'success',
                title: 'Kết nối Google Sheet thành công!',
                html: `<div class="text-sm">${escapeHtml(res.message || 'Webhook phản hồi tốt.')}${sheetsList}</div>`,
                background: isDark ? '#1e293b' : '#ffffff',
                color: isDark ? '#f8fafc' : '#0f172a',
            });
        } else {
            Swal.fire({
                icon: 'error',
                title: 'Không kết nối được Google Sheet',
                text: (res && res.message) || 'Vui lòng kiểm tra lại URL Web App (/exec) và quyền Anyone.',
                background: isDark ? '#1e293b' : '#ffffff',
                color: isDark ? '#f8fafc' : '#0f172a',
            });
        }
    } catch (err) {
        showToast(`Lỗi kiểm tra Webhook: ${err.message}`, 'error');
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = origHtml;
        }
    }
}

async function syncGoogleSheetsNow(triggerBtn = null, shiftOverride = null) {
    const btn = triggerBtn || document.getElementById('btnSyncGsheetNow');
    const origHtml = btn ? btn.innerHTML : '';
    const shiftSel = shiftOverride !== null
        ? shiftOverride
        : (document.getElementById('gsheetSyncShiftSelect')?.value || '');

    if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<i class="ph ph-spinner-gap animate-spin text-base"></i><span>Đang ghi Sheet...</span>';
    }

    try {
        const res = await apiRequest('/settings/google-sheets/sync-now', 'POST', {
            shift_type: shiftSel || null,
            poll_live: true,
            overwrite_note: false,
            sync_storage: true,
            sync_camera: true,
        });
        if (res && res.success) {
            showToast(res.message || 'Đã ghi dữ liệu lên Google Sheets thành công!', 'success');
        } else {
            showToast((res && res.message) || 'Chưa thể ghi lên Google Sheets (kiểm tra cấu hình Webhook).', 'warning');
        }
        if (document.getElementById('gsheetLastSyncBox')) {
            await loadGoogleSheetsSettings();
        }
    } catch (err) {
        showToast(`Lỗi đồng bộ Google Sheets: ${err.message}`, 'error');
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = origHtml;
        }
    }
}

async function syncGoogleSheetsFromShifts(btnEl) {
    await syncGoogleSheetsNow(btnEl, '');
}

async function openGsheetScriptModal(initialTab = 'storage') {
    const modal = document.getElementById('modalGsheetScript');
    if (!modal) return;

    GsheetUiState.activeScriptTab = initialTab === 'camera' ? 'camera' : 'storage';
    const currentSecret = (document.getElementById('gsheetCfgSecretToken')?.value || '').trim();

    modal.classList.remove('hidden');
    const textarea = document.getElementById('gsheetScriptTextarea');
    if (textarea) textarea.value = '// Đang tải mã Google Apps Script...';

    try {
        const qs = currentSecret ? `?secret_override=${encodeURIComponent(currentSecret)}` : '';
        const res = await apiRequest(`/settings/google-sheets/scripts${qs}`);
        GsheetUiState.scripts = res;
        switchGsheetScriptTab(GsheetUiState.activeScriptTab);
    } catch (err) {
        if (textarea) textarea.value = `// Lỗi tải mã script: ${err.message}`;
    }
}

function switchGsheetScriptTab(tab) {
    GsheetUiState.activeScriptTab = tab === 'camera' ? 'camera' : 'storage';
    const isCam = GsheetUiState.activeScriptTab === 'camera';

    const btnSt = document.getElementById('btnGsheetTabStorage');
    const btnCam = document.getElementById('btnGsheetTabCamera');
    if (btnSt) btnSt.className = isCam ? 'btn btn-ghost btn-sm' : 'btn btn-primary btn-sm';
    if (btnCam) btnCam.className = isCam ? 'btn btn-primary btn-sm' : 'btn btn-ghost btn-sm';

    const fname = document.getElementById('gsheetScriptFilename');
    const meta = document.getElementById('gsheetScriptMeta');
    const textarea = document.getElementById('gsheetScriptTextarea');

    if (fname) fname.textContent = isCam ? 'camera_sheet.gs (File 2 — Theo dõi Camera mất)' : 'storage_sheet.gs (File 1 — Dung lượng ổ cứng)';
    if (meta) {
        meta.textContent = isCam
            ? 'Tự tạo tab tháng mới T{tháng}.{năm} · Điền cột E (Camera mất) & cột F (Ghi chú)'
            : 'Tự tạo tab tháng mới T{tháng}.{năm} · Nhân bản cột đầu thu · Hỗ trợ nhiều ổ/ô';
    }
    if (textarea && GsheetUiState.scripts) {
        textarea.value = isCam
            ? (GsheetUiState.scripts.camera_script || '')
            : (GsheetUiState.scripts.storage_script || '');
        textarea.scrollTop = 0;
    }
}

async function copyActiveGsheetScript() {
    const textarea = document.getElementById('gsheetScriptTextarea');
    const btn = document.getElementById('btnCopyGsheetScript');
    if (!textarea || !textarea.value) return;

    try {
        await navigator.clipboard.writeText(textarea.value);
    } catch {
        textarea.select();
        document.execCommand('copy');
    }

    if (btn) {
        const orig = btn.innerHTML;
        btn.innerHTML = '<i class="ph ph-check text-base"></i><span>Đã sao chép!</span>';
        setTimeout(() => { btn.innerHTML = orig; }, 1800);
    }
    showToast(
        GsheetUiState.activeScriptTab === 'camera'
            ? 'Đã sao chép mã Apps Script File 2 (Camera mất)!'
            : 'Đã sao chép mã Apps Script File 1 (Ổ cứng)!',
        'success'
    );
}

function closeGsheetScriptModal() {
    const modal = document.getElementById('modalGsheetScript');
    if (modal) modal.classList.add('hidden');
}
