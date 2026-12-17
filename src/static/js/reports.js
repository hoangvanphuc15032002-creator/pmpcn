/**
 * Enterprise NVR Operations — Separated Excel Report Export Module
 * Supports Monthly or Custom Date Range (Start -> End) exports separately for:
 *   1. NVR HDD Storage Reports (.xlsx)
 *   2. Camera & NVR Incident Reports (.xlsx)
 */

const ReportExportState = {
    mode: 'month', // 'month' | 'range'
    previewTimer: null,
};

function _fmtIsoDateLocal(d) {
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, '0');
    const day = String(d.getDate()).padStart(2, '0');
    return `${y}-${m}-${day}`;
}

function _initReportExportSelectors(opts = {}) {
    const now = new Date();
    const defMonth = Number(opts.month) || (typeof ShiftState !== 'undefined' && ShiftState.selectedMonth) || (now.getMonth() + 1);
    const defYear = Number(opts.year) || (typeof ShiftState !== 'undefined' && ShiftState.selectedYear) || now.getFullYear();

    const monthSel = document.getElementById('reportMonthSelect');
    if (monthSel && monthSel.options.length === 0) {
        for (let m = 1; m <= 12; m++) {
            const o = document.createElement('option');
            o.value = String(m);
            o.textContent = `Tháng ${m}`;
            monthSel.appendChild(o);
        }
    }
    if (monthSel) monthSel.value = String(defMonth);

    const yearSel = document.getElementById('reportYearSelect');
    if (yearSel && yearSel.options.length === 0) {
        const cy = now.getFullYear();
        for (let y = cy - 2; y <= cy + 2; y++) {
            const o = document.createElement('option');
            o.value = String(y);
            o.textContent = `Năm ${y}`;
            yearSel.appendChild(o);
        }
    }
    if (yearSel) yearSel.value = String(defYear);

    // Initialize default date range (first day of month -> today)
    const startEl = document.getElementById('reportStartDate');
    const endEl = document.getElementById('reportEndDate');
    if (startEl && !startEl.value) {
        const firstOfMonth = new Date(now.getFullYear(), now.getMonth(), 1);
        startEl.value = _fmtIsoDateLocal(firstOfMonth);
    }
    if (endEl && !endEl.value) {
        endEl.value = _fmtIsoDateLocal(now);
    }
}

async function _populateReportNvrDropdowns(preselectNvrId = '') {
    let nvrs = Array.isArray(AppState.nvrs) && AppState.nvrs.length > 0 ? AppState.nvrs : [];
    if (nvrs.length === 0) {
        try {
            const res = await apiRequest('/nvrs?limit=100');
            nvrs = res.items || [];
            AppState.nvrs = nvrs;
        } catch {
            nvrs = [];
        }
    }

    const optsHtml = '<option value="">Tất cả đầu ghi</option>' +
        nvrs.map(n => `<option value="${n.id}">${escapeHtml(n.name)} (${escapeHtml(n.ip)})</option>`).join('');

    const sel1 = document.getElementById('reportNvrSelect');
    const sel2 = document.getElementById('reportNvrSelectRange');
    if (sel1) {
        sel1.innerHTML = optsHtml;
        sel1.value = preselectNvrId ? String(preselectNvrId) : '';
    }
    if (sel2) {
        sel2.innerHTML = optsHtml;
        sel2.value = preselectNvrId ? String(preselectNvrId) : '';
    }
}

function syncReportNvrSelect(val) {
    const sel1 = document.getElementById('reportNvrSelect');
    const sel2 = document.getElementById('reportNvrSelectRange');
    if (sel1) sel1.value = val;
    if (sel2) sel2.value = val;
    refreshReportPreview();
}

function setReportExportMode(mode) {
    ReportExportState.mode = mode === 'range' ? 'range' : 'month';
    const isRange = ReportExportState.mode === 'range';

    const btnM = document.getElementById('btnReportModeMonth');
    const btnR = document.getElementById('btnReportModeRange');
    const boxM = document.getElementById('reportMonthInputs');
    const boxR = document.getElementById('reportRangeInputs');

    if (btnM) btnM.className = isRange ? 'btn btn-ghost btn-sm py-1 min-h-[30px]' : 'btn btn-primary btn-sm py-1 min-h-[30px]';
    if (btnR) btnR.className = isRange ? 'btn btn-primary btn-sm py-1 min-h-[30px]' : 'btn btn-ghost btn-sm py-1 min-h-[30px]';
    if (boxM) boxM.classList.toggle('hidden', isRange);
    if (boxR) boxR.classList.toggle('hidden', !isRange);

    // Keep NVR selection synchronized across both containers
    const sel1 = document.getElementById('reportNvrSelect');
    const sel2 = document.getElementById('reportNvrSelectRange');
    if (isRange && sel1 && sel2) sel2.value = sel1.value;
    if (!isRange && sel1 && sel2) sel1.value = sel2.value;

    refreshReportPreview();
}

function applyReportRangePreset(preset) {
    const now = new Date();
    let start = new Date(now);
    let end = new Date(now);

    if (preset === 'today') {
        // today -> today
    } else if (preset === '7d') {
        start.setDate(now.getDate() - 6);
    } else if (preset === '14d') {
        start.setDate(now.getDate() - 13);
    } else if (preset === '30d') {
        start.setDate(now.getDate() - 29);
    } else if (preset === 'this_month') {
        start = new Date(now.getFullYear(), now.getMonth(), 1);
        end = new Date(now.getFullYear(), now.getMonth() + 1, 0);
    } else if (preset === 'last_month') {
        start = new Date(now.getFullYear(), now.getMonth() - 1, 1);
        end = new Date(now.getFullYear(), now.getMonth(), 0);
    }

    const startEl = document.getElementById('reportStartDate');
    const endEl = document.getElementById('reportEndDate');
    if (startEl) startEl.value = _fmtIsoDateLocal(start);
    if (endEl) endEl.value = _fmtIsoDateLocal(end);
    refreshReportPreview();
}

function _buildReportQueryParams() {
    const params = new URLSearchParams();
    params.set('mode', ReportExportState.mode);

    if (ReportExportState.mode === 'range') {
        const s = (document.getElementById('reportStartDate')?.value || '').trim();
        const e = (document.getElementById('reportEndDate')?.value || '').trim();
        if (!s || !e) {
            return { error: 'Vui lòng chọn đầy đủ Từ ngày và Đến ngày.' };
        }
        if (s > e) {
            return { error: 'Từ ngày không được lớn hơn Đến ngày.' };
        }
        params.set('start_date', s);
        params.set('end_date', e);
    } else {
        const m = document.getElementById('reportMonthSelect')?.value || '';
        const y = document.getElementById('reportYearSelect')?.value || '';
        if (m) params.set('month', m);
        if (y) params.set('year', y);
    }

    const nvrVal = ReportExportState.mode === 'range'
        ? (document.getElementById('reportNvrSelectRange')?.value || '')
        : (document.getElementById('reportNvrSelect')?.value || '');
    if (nvrVal) params.set('nvr_id', nvrVal);

    return { params };
}

async function openReportExportModal(focusKind = 'both', opts = {}) {
    if (!hasRole([ROLES.SUPER_ADMIN, ROLES.ADMIN, ROLES.MANAGER])) {
        showToast('Chỉ tài khoản Manager / Admin mới có quyền xuất báo cáo.', 'info');
        return;
    }

    const modal = document.getElementById('modalReportExport');
    if (!modal) {
        showToast('Không tìm thấy hộp thoại xuất báo cáo. Hãy nhấn Ctrl + F5 tải lại trang.', 'error');
        return;
    }

    _initReportExportSelectors(opts);
    await _populateReportNvrDropdowns(opts.nvrId || '');

    // Subtle visual highlight on focused card when opened from a specific tab
    const cardSt = document.getElementById('reportCardStorage');
    const cardCam = document.getElementById('reportCardCamera');
    if (cardSt) {
        cardSt.style.boxShadow = focusKind === 'storage' ? '0 0 0 2px var(--brand-primary)' : '';
    }
    if (cardCam) {
        cardCam.style.boxShadow = focusKind === 'camera' ? '0 0 0 2px #15803d' : '';
    }

    setReportExportMode(opts.mode === 'range' ? 'range' : 'month');
    modal.classList.remove('hidden');
}

function closeReportExportModal() {
    const modal = document.getElementById('modalReportExport');
    if (modal) modal.classList.add('hidden');
}

function refreshReportPreview() {
    clearTimeout(ReportExportState.previewTimer);
    ReportExportState.previewTimer = setTimeout(_fetchReportPreviewNow, 150);
}

async function _fetchReportPreviewNow() {
    const labelEl = document.getElementById('reportPeriodLabelText');
    const daysEl = document.getElementById('reportPeriodDaysBadge');
    const stBadge = document.getElementById('reportStorageCountBadge');
    const stSum = document.getElementById('reportStorageSummary');
    const camBadge = document.getElementById('reportCameraCountBadge');
    const camSum = document.getElementById('reportCameraSummary');

    const built = _buildReportQueryParams();
    if (built.error) {
        if (labelEl) labelEl.innerHTML = `<span class="ink-error font-medium">${escapeHtml(built.error)}</span>`;
        if (daysEl) daysEl.textContent = '--';
        return;
    }

    try {
        const data = await apiRequest(`/reports/preview?${built.params.toString()}`);
        if (labelEl) labelEl.textContent = `Kỳ xuất: ${data.period_label}`;
        if (daysEl) daysEl.textContent = `${data.days_count} ngày`;

        const st = data.storage || {};
        const btnSt = document.getElementById('btnExportStorageXlsx');
        if (st.storage_monitoring_enabled === false) {
            if (stBadge) {
                stBadge.className = 'badge badge-neutral font-mono text-xs';
                stBadge.textContent = 'Chỉ Cam';
            }
            if (stSum) {
                stSum.innerHTML = '<span class="ink-muted">Đầu ghi đang chọn đã tắt kiểm tra dung lượng ổ cứng (chế độ chỉ giám sát Camera).</span>';
            }
            if (btnSt) btnSt.disabled = true;
        } else {
            if (stBadge) {
                stBadge.className = 'badge badge-info font-mono text-xs';
                stBadge.textContent = `${st.total_records || 0} lượt ca`;
            }
            if (stSum) {
                stSum.innerHTML = `An toàn: <strong class="ink-online">${st.safe_count || 0}</strong> · Cảnh báo: <strong class="ink-warning">${st.warning_count || 0}</strong> · Thiếu: <strong class="ink-error">${st.critical_count || 0}</strong> · Đạt: <strong>${st.compliance_rate ?? 100}%</strong>`;
            }
            if (btnSt) btnSt.disabled = false;
        }

        const cam = data.camera || {};
        const faultEvents = cam.video_loss_count || 0;
        if (camBadge) {
            camBadge.className = faultEvents > 0
                ? 'badge badge-offline font-mono text-xs'
                : 'badge badge-online font-mono text-xs';
            camBadge.textContent = `${faultEvents} lượt mất`;
        }
        if (camSum) {
            camSum.innerHTML = `Mất Cam: <strong class="${faultEvents > 0 ? 'ink-error' : 'ink-online'}">${faultEvents}</strong> · Khôi phục: <strong class="ink-online">${cam.video_restored_count || 0}</strong> · Chưa xử lý: <strong class="${(cam.unresolved_count || 0) > 0 ? 'ink-warning' : 'ink-online'}">${cam.unresolved_count || 0}</strong>`;
        }
    } catch (err) {
        if (labelEl) labelEl.innerHTML = `<span class="ink-error">Lỗi tải thống kê: ${escapeHtml(err.message)}</span>`;
    }
}

async function downloadReportXlsx(kind) {
    const isCamera = kind === 'camera';
    const built = _buildReportQueryParams();
    if (built.error) {
        showToast(built.error, 'warning');
        return;
    }

    if (isCamera) {
        const incRestored = Boolean(document.getElementById('reportIncludeRestored')?.checked);
        built.params.set('include_restored', incRestored ? 'true' : 'false');
    }

    const endpoint = isCamera ? '/reports/export/camera-incidents' : '/reports/export/storage';
    const btn = document.getElementById(isCamera ? 'btnExportCameraXlsx' : 'btnExportStorageXlsx');
    const origHtml = btn ? btn.innerHTML : '';
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<i class="ph ph-spinner-gap animate-spin text-base"></i><span>Đang tạo file Excel...</span>';
    }

    try {
        const resp = await fetch(`${API_BASE}${endpoint}?${built.params.toString()}`, {
            method: 'GET',
            headers: {
                Authorization: `Bearer ${AppState.token}`,
            },
        });

        if (!resp.ok) {
            let errMsg = `HTTP ${resp.status}`;
            try {
                const errJson = await resp.json();
                errMsg = errJson.detail || errJson.message || errMsg;
            } catch {}
            throw new Error(errMsg);
        }

        const blob = await resp.blob();
        const cd = resp.headers.get('content-disposition') || '';
        const match = cd.match(/filename="?([^"]+)"?/i);
        const fallbackName = isCamera ? 'Bao_cao_su_co_camera.xlsx' : 'Bao_cao_dung_luong_o_ghi.xlsx';
        const filename = (match && match[1]) ? match[1] : fallbackName;

        const url = window.URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = filename;
        document.body.appendChild(a);
        a.click();
        a.remove();
        window.URL.revokeObjectURL(url);

        showToast(`Đã tải xuống ${filename}!`, 'success');
    } catch (err) {
        console.error('Excel report export failed:', err);
        showToast(`Lỗi xuất báo cáo: ${err.message}`, 'error');
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = origHtml;
        }
    }
}
