/**
 * Enterprise NVR Management System - Shift Inspections & Storage Audits Module
 */

const ShiftState = {
    selectedMonth: new Date().getMonth() + 1,
    selectedYear: new Date().getFullYear(),
    shiftType: '',
    nvrId: '',
    status: '',
    page: 1,
    pageSize: 20,
    totalRecords: 0,
    totalPages: 1,
    records: [],
};

/**
 * Initialize month and year selectors and populate filters
 */
function initShiftFilters() {
    const monthSelect = document.getElementById('shiftFilterMonth');
    const yearSelect = document.getElementById('shiftFilterYear');

    if (monthSelect && monthSelect.options.length === 0) {
        for (let m = 1; m <= 12; m++) {
            const opt = document.createElement('option');
            opt.value = m;
            opt.textContent = `Tháng ${m}`;
            if (m === ShiftState.selectedMonth) opt.selected = true;
            monthSelect.appendChild(opt);
        }
    }

    if (yearSelect && yearSelect.options.length === 0) {
        const currentYear = new Date().getFullYear();
        for (let y = currentYear - 1; y <= currentYear + 2; y++) {
            const opt = document.createElement('option');
            opt.value = y;
            opt.textContent = `Năm ${y}`;
            if (y === ShiftState.selectedYear) opt.selected = true;
            yearSelect.appendChild(opt);
        }
    }

    // Populate NVR filter if nvrs available in AppState
    const nvrSelect = document.getElementById('shiftFilterNvr');
    if (nvrSelect && nvrSelect.options.length <= 1 && Array.isArray(AppState.nvrs)) {
        AppState.nvrs.forEach(n => {
            const opt = document.createElement('option');
            opt.value = n.id;
            opt.textContent = n.name;
            nvrSelect.appendChild(opt);
        });
    }

    // Determine current shift badge
    updateCurrentShiftBadge();
}

/**
 * Update current active shift header badge
 */
function updateCurrentShiftBadge() {
    const badge = document.getElementById('shiftCurrentBadge');
    if (!badge) return;

    const now = new Date();
    const hour = now.getHours() + now.getMinutes() / 60;
    if (hour >= 7 && hour < 14) {
        badge.className = 'badge badge-primary text-xs font-mono font-bold';
        badge.innerHTML = '<span class="w-1.5 h-1.5 rounded-full bg-blue-400 animate-pulse mr-1.5"></span>Ca Sáng (07h00 - 14h00)';
    } else {
        badge.className = 'badge badge-warning text-xs font-mono font-bold';
        badge.innerHTML = '<span class="w-1.5 h-1.5 rounded-full bg-amber-400 animate-pulse mr-1.5"></span>Ca Chiều (14h00 - 07h00)';
    }
}

/**
 * Load Shift Inspections Table Data
 */
async function loadShiftTableData(resetPage = false) {
    initShiftFilters();
    if (resetPage) ShiftState.page = 1;

    const monthSelect = document.getElementById('shiftFilterMonth');
    const yearSelect = document.getElementById('shiftFilterYear');
    const typeSelect = document.getElementById('shiftFilterType');
    const nvrSelect = document.getElementById('shiftFilterNvr');
    const statusSelect = document.getElementById('shiftFilterStatus');
    const tbody = document.getElementById('shiftTableTbody');

    if (monthSelect) ShiftState.selectedMonth = parseInt(monthSelect.value);
    if (yearSelect) ShiftState.selectedYear = parseInt(yearSelect.value);
    if (typeSelect) ShiftState.shiftType = typeSelect.value;
    if (nvrSelect) ShiftState.nvrId = nvrSelect.value;
    if (statusSelect) ShiftState.status = statusSelect.value;

    const heading = document.getElementById('shiftTableHeading');
    if (heading) {
        heading.textContent = `Bảng Tổng Hợp Kiểm Tra Dung Lượng Tháng ${ShiftState.selectedMonth}/${ShiftState.selectedYear}`;
    }

    if (tbody) {
        tbody.innerHTML = `
            <tr>
                <td colspan="11" class="table-state-cell">
                    <i class="ph ph-spinner-gap animate-spin ink-brand mr-2"></i>Đang tải dữ liệu kiểm tra ca trực...
                </td>
            </tr>
        `;
    }

    try {
        let url = `/shifts/monthly?month=${ShiftState.selectedMonth}&year=${ShiftState.selectedYear}&page=${ShiftState.page}&page_size=${ShiftState.pageSize}`;
        if (ShiftState.shiftType) url += `&shift_type=${encodeURIComponent(ShiftState.shiftType)}`;
        if (ShiftState.nvrId) url += `&nvr_id=${encodeURIComponent(ShiftState.nvrId)}`;
        if (ShiftState.status) url += `&status=${encodeURIComponent(ShiftState.status)}`;

        const data = await apiRequest(url);
        ShiftState.records = data.items || [];
        ShiftState.page = data.page || 1;
        ShiftState.pageSize = data.page_size || ShiftState.pageSize;
        ShiftState.totalRecords = data.total_records || 0;
        ShiftState.totalPages = data.total_pages || 1;

        // Update KPIs
        const kpiTotal = document.getElementById('shiftKpiTotal');
        const kpiSafe = document.getElementById('shiftKpiSafe');
        const kpiWarning = document.getElementById('shiftKpiWarning');
        const kpiCritical = document.getElementById('shiftKpiCritical');
        const countLabel = document.getElementById('shiftRecordCountLabel');

        if (kpiTotal) kpiTotal.textContent = data.total_records || 0;
        if (kpiSafe) kpiSafe.textContent = data.safe_count || 0;
        if (kpiWarning) kpiWarning.textContent = data.warning_count || 0;
        if (kpiCritical) kpiCritical.textContent = data.critical_count || 0;
        if (countLabel) countLabel.textContent = `${data.total_records || 0} bản ghi (Đạt ${data.compliance_rate || 100}%)`;

        renderShiftTable(ShiftState.records);
        renderPaginationBar('shiftPaginationBar', {
            page: ShiftState.page,
            pageSize: ShiftState.pageSize,
            total: ShiftState.totalRecords,
            totalPages: ShiftState.totalPages,
            itemLabel: 'bản ghi ca trực',
            pageSizeOptions: [10, 20, 50, 100],
            onPageChange: (nextPage) => {
                ShiftState.page = nextPage;
                loadShiftTableData(false);
            },
            onPageSizeChange: (nextSize) => {
                ShiftState.pageSize = nextSize;
                ShiftState.page = 1;
                loadShiftTableData(false);
            },
        });
    } catch (err) {
        console.error('Failed to load shift table data:', err);
        renderPaginationBar('shiftPaginationBar', { total: 0 });
        if (tbody) {
            tbody.innerHTML = `
                <tr>
                    <td colspan="11" class="table-state-cell ink-error">
                        <i class="ph ph-warning-circle text-xl mb-1.5 block"></i>
                        Lỗi khi tải dữ liệu ca trực: ${escapeHtml(err.message)}
                    </td>
                </tr>
            `;
        }
    }
}

/**
 * Render table rows
 */
function renderShiftTable(records) {
    const tbody = document.getElementById('shiftTableTbody');
    if (!tbody) return;

    if (!records || records.length === 0) {
        tbody.innerHTML = `
            <tr>
                <td colspan="11" class="table-state-cell">
                    <i class="ph ph-folder-open text-3xl mb-2 ink-muted block"></i>
                    <p class="font-semibold ink-primary text-base">Chưa có bản ghi kiểm tra ca trực nào trong tháng ${ShiftState.selectedMonth}/${ShiftState.selectedYear}.</p>
                    <p class="ink-secondary text-sm mt-1 max-w-lg mx-auto">
                        Bạn có thể bấm <strong>"Kiểm Tra Ca Ngay"</strong> để quét thực tế, hoặc bấm <strong>"Nạp Dữ Liệu Thật"</strong> để tải file sổ trực / nhập số liệu.
                    </p>
                    <div class="mt-4 flex flex-wrap items-center justify-center gap-2.5">
                        <button type="button" onclick="runShiftInspectionNow()" class="btn btn-primary btn-sm">
                            <i class="ph ph-lightning text-base"></i><span>Kiểm Tra Ca Ngay</span>
                        </button>
                        <button type="button" onclick="openSeedSampleModal()" class="btn btn-secondary btn-sm">
                            <i class="ph ph-file-arrow-up ink-brand text-base"></i><span>Nạp Dữ Liệu Thật</span>
                        </button>
                    </div>
                </td>
            </tr>
        `;
        return;
    }

    tbody.innerHTML = records.map(r => {
        // Date formatting: DD/MM/YYYY
        const dateParts = r.inspection_date ? r.inspection_date.split('-') : [];
        const formattedDate = dateParts.length === 3 ? `${dateParts[2]}/${dateParts[1]}/${dateParts[0]}` : r.inspection_date;

        // Shift Badge
        const isMorning = r.shift_type === 'MORNING';
        const shiftBadge = isMorning
            ? `<span class="badge badge-info"><i class="ph ph-sun text-sm"></i>Sáng (7h)</span>`
            : `<span class="badge badge-warning"><i class="ph ph-moon text-sm"></i>Chiều (14h)</span>`;

        // Inspector Name
        const inspectorBadge = `
            <div class="flex items-center gap-1.5 font-medium ink-primary">
                <i class="ph ph-user-check ink-brand text-sm"></i>
                <span>${escapeHtml(r.inspector_name || '—')}</span>
            </div>
        `;

        // Sufficiency & Status Badge
        let statusBadge = '';
        if (r.status === 'SAFE') {
            statusBadge = `<span class="badge badge-online"><i class="ph ph-check-circle text-sm"></i>Đủ dung lượng</span>`;
        } else if (r.status === 'WARNING_LOW') {
            statusBadge = `<span class="badge badge-warning" title="Dung lượng thấp, cần lưu ý"><i class="ph ph-warning text-sm"></i>Cảnh báo thấp</span>`;
        } else {
            statusBadge = `<span class="badge badge-offline" title="Thiếu ${r.shortfall_gb} GB so với ca trực"><i class="ph ph-x-circle text-sm"></i>Thiếu ${r.shortfall_gb} GB</span>`;
        }

        // Hours remaining
        let hoursRemText = '';
        if (r.estimated_hours_remaining >= 999) {
            hoursRemText = '<span class="ink-online font-mono font-semibold">&gt; 1,000h</span>';
        } else if (r.estimated_hours_remaining < r.shift_duration_hours) {
            hoursRemText = `<span class="ink-error font-bold font-mono"><i class="ph ph-timer mr-1"></i>${r.estimated_hours_remaining}h (Hết trước ca)</span>`;
        } else {
            const days = (r.estimated_hours_remaining / 24).toFixed(1);
            hoursRemText = `<span class="ink-primary font-mono font-medium">${r.estimated_hours_remaining}h <span class="ink-muted text-xs">(${days} ngày)</span></span>`;
        }

        // Telegram Status
        const teleBadge = r.telegram_sent
            ? `<span class="ink-online text-[13px] font-medium inline-flex items-center gap-1" title="Đã gửi vào nhóm Telegram"><i class="ph ph-paper-plane-tilt text-sm"></i><span>Đã gửi</span></span>`
            : `<span class="ink-muted text-[13px]">Chưa gửi</span>`;

        return `
            <tr class="${!r.is_sufficient ? 'row-fault' : ''}">
                <td class="font-mono text-[13px] font-semibold ink-primary whitespace-nowrap">${escapeHtml(formattedDate)}</td>
                <td>${shiftBadge}</td>
                <td>${inspectorBadge}</td>
                <td class="whitespace-nowrap">
                    <div class="flex items-center gap-2">
                        <i class="ph ph-hard-drive ink-brand text-base"></i>
                        <span class="font-semibold ink-primary">${escapeHtml(r.nvr_name)}</span>
                        <span class="text-xs ink-muted font-mono hidden sm:inline">(${escapeHtml(r.nvr_ip)})</span>
                    </div>
                </td>
                <td class="col-num font-mono whitespace-nowrap">
                    <div class="${r.free_gb < 100 ? 'ink-error font-bold' : 'ink-online font-bold'}">${r.free_gb} GB</div>
                    <div class="text-xs ink-muted">/ ${r.total_gb} GB (${100 - r.pct_used}%)</div>
                </td>
                <td class="col-num font-mono font-semibold ink-brand whitespace-nowrap">
                    ~${r.burn_rate_gb_per_hour} GB/h
                </td>
                <td class="col-num font-mono whitespace-nowrap">
                    <div class="ink-primary font-medium">${r.required_gb_for_shift} GB</div>
                    <div class="text-xs ink-muted font-sans">${r.shift_duration_hours} tiếng</div>
                </td>
                <td>${statusBadge}</td>
                <td class="col-num whitespace-nowrap">${hoursRemText}</td>
                <td>${teleBadge}</td>
                <td class="text-right whitespace-nowrap">
                    <button type="button" onclick="openCameraMatrixModal(${r.nvr_id})" class="btn btn-secondary btn-sm px-2.5" title="Xem chi tiết ổ cứng & log camera">
                        <i class="ph ph-chart-pie-slice text-base ink-brand"></i>
                    </button>
                </td>
            </tr>
        `;
    }).join('');
}

/**
 * Execute Shift Storage Audit Now
 */
async function runShiftInspectionNow() {
    const btn = document.getElementById('btnInspectNow');
    const originalText = btn ? btn.innerHTML : '';
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<i class="ph ph-spinner-gap animate-spin text-base"></i><span>Đang kiểm tra...</span>';
    }

    try {
        const res = await apiRequest('/shifts/inspect-now', 'POST', {
            send_telegram: true
        });

        const isLight = document.documentElement.classList.contains('light');
        Swal.fire({
            icon: res.critical_count > 0 ? 'warning' : 'success',
            title: `Kiểm tra hoàn tất: ${res.shift_label}`,
            html: `
                <div class="text-left text-xs space-y-2 mt-2 font-sans">
                    <p>&bull; <b>Tổng đầu ghi:</b> ${res.total_nvrs}</p>
                    <p>&bull; <b>Đủ dung lượng an toàn:</b> <span class="text-emerald-400 font-bold">${res.safe_count}</span></p>
                    <p>&bull; <b>Cảnh báo thấp / Nguy cơ thiếu:</b> <span class="text-rose-400 font-bold">${res.warning_count}</span></p>
                    <p>&bull; <b>Gửi Telegram:</b> ${res.telegram_sent ? '<span class="text-emerald-400 font-bold">Đã gửi vào nhóm chung</span>' : '<span class="text-slate-400">Chưa kích hoạt hoặc không có bot</span>'}</p>
                </div>
            `,
            background: isLight ? '#ffffff' : '#101216',
            color: isLight ? '#111317' : '#f4f4f6',
            confirmButtonColor: '#d97706',
        });

        await loadShiftTableData();
    } catch (err) {
        console.error('Inspection failed:', err);
        showToast(`Lỗi kiểm tra ca trực: ${err.message}`, 'error');
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = originalText;
        }
    }
}

/**
 * Import state for 3-mode real shift data modal (excel / manual / live)
 */
const ShiftImportState = {
    mode: 'excel',
    previewData: null,
};

function _todayIsoDate() {
    const d = new Date();
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, '0');
    const day = String(d.getDate()).padStart(2, '0');
    return `${y}-${m}-${day}`;
}

function _detectDefaultShiftValue() {
    const hr = new Date().getHours();
    return (hr >= 7 && hr < 14) ? 'MORNING' : 'AFTERNOON';
}

async function apiMultipartRequest(endpoint, formData) {
    const token = AppState.token || localStorage.getItem('nvr_access_token');
    const resp = await fetch(`${API_BASE}${endpoint}`, {
        method: 'POST',
        headers: token ? { 'Authorization': `Bearer ${token}` } : {},
        body: formData,
    });
    const payload = await resp.json().catch(() => ({}));
    if (resp.status === 401 && typeof handleLogout === 'function') {
        handleLogout();
        throw new Error('Phiên đăng nhập đã hết hạn.');
    }
    if (!resp.ok) {
        const msg = payload.detail || payload.message || `HTTP ${resp.status}`;
        throw new Error(typeof msg === 'string' ? msg : JSON.stringify(msg));
    }
    return payload;
}

/**
 * Ensure Real Shift Import Modal exists in DOM (reload template if needed)
 */
async function ensureSeedSampleModalExists() {
    let modal = document.getElementById('seedSampleModal');
    if (!modal && typeof ViewRouter !== 'undefined') {
        try {
            const html = await ViewRouter.fetchTemplate('/static/components/modal-seed-sample.html');
            const mount = document.getElementById('modalsMount') || document.body;
            mount.insertAdjacentHTML('beforeend', html);
            modal = document.getElementById('seedSampleModal');
        } catch (err) {
            console.error('Failed to mount modal-seed-sample:', err);
        }
    }
    return modal;
}

function _populateNvrSelectOptions(selectEl, emptyLabel, preselectId) {
    if (!selectEl) return;
    selectEl.innerHTML = '';
    if (emptyLabel !== null) {
        const emptyOpt = document.createElement('option');
        emptyOpt.value = '';
        emptyOpt.textContent = emptyLabel;
        selectEl.appendChild(emptyOpt);
    }
    if (Array.isArray(AppState.nvrs)) {
        AppState.nvrs.forEach(n => {
            const opt = document.createElement('option');
            opt.value = n.id;
            opt.textContent = `${n.name} (${n.ip})`;
            if (preselectId && String(n.id) === String(preselectId)) {
                opt.selected = true;
            }
            selectEl.appendChild(opt);
        });
    }
}

function switchSeedImportTab(mode) {
    ShiftImportState.mode = mode;
    const modes = ['excel', 'manual', 'live'];
    modes.forEach(m => {
        const panel = document.getElementById(`seedPanel-${m}`);
        const btn = document.getElementById(`seedTabBtn-${m}`);
        const active = m === mode;
        if (panel) panel.classList.toggle('hidden', !active);
        if (btn) {
            if (active) {
                btn.className = 'px-3 py-2.5 rounded text-sm font-semibold flex items-center justify-center gap-2 transition bg-blue-600 text-white';
            } else {
                btn.className = 'px-3 py-2.5 rounded text-sm font-semibold flex items-center justify-center gap-2 transition ink-secondary hover:ink-primary';
            }
        }
    });

    const btnSubmit = document.getElementById('btnSubmitSeed');
    if (btnSubmit) {
        if (mode === 'excel') {
            btnSubmit.innerHTML = '<i class="ph ph-file-arrow-up text-base"></i><span>Nạp Dữ Liệu File & Tính GB/h</span>';
        } else if (mode === 'manual') {
            btnSubmit.innerHTML = '<i class="ph ph-floppy-disk text-base"></i><span>Lưu Các Ca Đã Nhập & Tính GB/h</span>';
        } else {
            btnSubmit.innerHTML = '<i class="ph ph-hard-drives text-base"></i><span>Quét Đầu Ghi & Lưu Dữ Liệu Thật</span>';
        }
    }
}

/**
 * Open Modal to Import Real Shift Data (Excel/CSV, Manual/Paste, Live NVR)
 */
async function openSeedSampleModal(initialMode = 'excel') {
    const modal = await ensureSeedSampleModalExists();
    if (!modal) {
        showToast('Không thể mở hộp thoại nạp dữ liệu.', 'warning');
        return;
    }

    const preselectId = ShiftState.nvrId || '';
    _populateNvrSelectOptions(
        document.getElementById('excelOnlyNvrSelect'),
        '-- Tất Cả Các Đầu Ghi Được Ghép Trong File --',
        preselectId
    );
    _populateNvrSelectOptions(
        document.getElementById('manualNvrSelect'),
        null,
        preselectId || (AppState.nvrs && AppState.nvrs[0] ? AppState.nvrs[0].id : '')
    );
    _populateNvrSelectOptions(
        document.getElementById('liveNvrSelect'),
        '-- Tất Cả Các Đầu Ghi Đang Hoạt Động --',
        preselectId
    );

    // Month / Year optional filters for Excel tab
    const mSelect = document.getElementById('excelFilterMonth');
    if (mSelect) {
        mSelect.innerHTML = '<option value="">Tất cả</option>';
        for (let m = 1; m <= 12; m++) {
            const opt = document.createElement('option');
            opt.value = m;
            opt.textContent = `Tháng ${m}`;
            mSelect.appendChild(opt);
        }
    }
    const ySelect = document.getElementById('excelFilterYear');
    if (ySelect) {
        ySelect.innerHTML = '<option value="">Tất cả</option>';
        const currentYear = new Date().getFullYear();
        for (let y = currentYear - 2; y <= currentYear + 2; y++) {
            const opt = document.createElement('option');
            opt.value = y;
            opt.textContent = `Năm ${y}`;
            ySelect.appendChild(opt);
        }
    }

    // Initialize Manual tab defaults if table is currently empty
    const manualBody = document.getElementById('manualRowsBody');
    if (manualBody && manualBody.children.length === 0) {
        addManualShiftRow({ inspection_date: _todayIsoDate(), shift_type: 'MORNING' });
        addManualShiftRow({ inspection_date: _todayIsoDate(), shift_type: 'AFTERNOON' });
    }
    updateManualNvrInfoHint();

    // Initialize Live capture defaults
    const liveDateEl = document.getElementById('liveDateInput');
    if (liveDateEl && !liveDateEl.value) liveDateEl.value = _todayIsoDate();
    const liveShiftEl = document.getElementById('liveShiftSelect');
    if (liveShiftEl) liveShiftEl.value = _detectDefaultShiftValue();
    const liveInspEl = document.getElementById('liveInspectorInput');
    if (liveInspEl && !liveInspEl.value) {
        liveInspEl.value = (AppState.currentUser && (AppState.currentUser.full_name || AppState.currentUser.username)) || 'Trực ban SOC';
    }

    switchSeedImportTab(initialMode || ShiftImportState.mode || 'excel');
    modal.classList.remove('hidden');
}

/**
 * Close Modal
 */
function closeSeedSampleModal() {
    const modal = document.getElementById('seedSampleModal');
    if (modal) modal.classList.add('hidden');
}

async function downloadShiftTemplateXlsx() {
    const onlyNvrId = document.getElementById('excelOnlyNvrSelect')?.value || '';
    const qs = onlyNvrId ? `?nvr_id=${encodeURIComponent(onlyNvrId)}` : '';
    const token = AppState.token || localStorage.getItem('nvr_access_token');

    try {
        const resp = await fetch(`${API_BASE}/shifts/import/template${qs}`, {
            headers: token ? { 'Authorization': `Bearer ${token}` } : {},
        });
        if (!resp.ok) {
            const err = await resp.json().catch(() => ({}));
            throw new Error(err.detail || `HTTP ${resp.status}`);
        }
        const blob = await resp.blob();
        const url = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = url;
        link.download = onlyNvrId ? `mau_so_truc_nvr_${onlyNvrId}.xlsx` : 'mau_so_truc_tat_ca_dau_ghi.xlsx';
        document.body.appendChild(link);
        link.click();
        link.remove();
        URL.revokeObjectURL(url);
        showToast('Đã tải file Excel mẫu theo danh sách đầu ghi!', 'success');
    } catch (err) {
        showToast(`Lỗi tải file mẫu: ${err.message}`, 'error');
    }
}

async function handleExcelFileSelected(keepSheetSelection = false) {
    const fileInput = document.getElementById('excelFileInput');
    const file = fileInput && fileInput.files ? fileInput.files[0] : null;

    const loadingEl = document.getElementById('excelPreviewLoading');
    const containerEl = document.getElementById('excelPreviewContainer');
    const warningsEl = document.getElementById('excelPreviewWarnings');
    const sheetWrap = document.getElementById('excelSheetSelectWrap');
    const sheetSel = document.getElementById('excelSheetSelect');

    if (!file) {
        ShiftImportState.previewData = null;
        if (containerEl) containerEl.classList.add('hidden');
        if (warningsEl) warningsEl.classList.add('hidden');
        if (sheetWrap) sheetWrap.classList.add('hidden');
        return;
    }

    if (loadingEl) loadingEl.classList.remove('hidden');
    if (containerEl) containerEl.classList.add('hidden');
    if (warningsEl) warningsEl.classList.add('hidden');

    try {
        const formData = new FormData();
        formData.append('file', file);
        const yFilter = document.getElementById('excelFilterYear')?.value;
        formData.append('default_year', yFilter || String(ShiftState.selectedYear || new Date().getFullYear()));
        if (keepSheetSelection && sheetSel && sheetSel.value) {
            formData.append('sheet_name', sheetSel.value);
        }

        const data = await apiMultipartRequest('/shifts/import/preview-file', formData);
        ShiftImportState.previewData = data;

        // Sheet selector if multi-sheet Excel
        if (sheetWrap && sheetSel && Array.isArray(data.sheet_names) && data.sheet_names.length > 1) {
            sheetSel.innerHTML = data.sheet_names.map(s =>
                `<option value="${escapeHtml(s)}" ${s === data.active_sheet ? 'selected' : ''}>${escapeHtml(s)}</option>`
            ).join('');
            sheetWrap.classList.remove('hidden');
        } else if (sheetWrap) {
            sheetWrap.classList.add('hidden');
        }

        // Warnings
        if (warningsEl) {
            if (Array.isArray(data.warnings) && data.warnings.length > 0) {
                warningsEl.innerHTML = `<div class="font-semibold mb-1"><i class="ph ph-warning mr-1"></i>Lưu ý khi đọc file (${data.warnings.length}):</div>`
                    + `<ul class="list-disc pl-4 space-y-0.5 text-[11px]">${data.warnings.slice(0, 6).map(w => `<li>${escapeHtml(w)}</li>`).join('')}</ul>`;
                warningsEl.classList.remove('hidden');
            } else {
                warningsEl.classList.add('hidden');
            }
        }

        const countBadge = document.getElementById('excelPreviewRowCountBadge');
        if (countBadge) {
            countBadge.textContent = `Đọc được ${data.total_rows} ca trực hợp lệ`;
        }

        // Column Mapping Table
        const mapBody = document.getElementById('excelColumnMappingBody');
        if (mapBody) {
            const nvrs = Array.isArray(data.nvrs) ? data.nvrs : [];
            mapBody.innerHTML = data.detected_columns.map(col => {
                let badgeHtml = '<span class="px-2 py-0.5 rounded bg-amber-500/15 text-amber-300 text-[10px] font-semibold">Chưa ghép</span>';
                if (col.match_confidence === 'exact') {
                    badgeHtml = '<span class="px-2 py-0.5 rounded bg-emerald-500/15 text-emerald-300 text-[10px] font-semibold">Khớp chính xác</span>';
                } else if (col.match_confidence === 'alias') {
                    badgeHtml = '<span class="px-2 py-0.5 rounded bg-sky-500/15 text-sky-300 text-[10px] font-semibold">Nhận diện viết tắt</span>';
                }

                const samples = Array.isArray(col.sample_values) && col.sample_values.length > 0
                    ? `${col.sample_values.map(s => escapeHtml(s)).join(', ')} (${col.non_empty_count} ca)`
                    : '<span class="text-slate-500">Không có số liệu</span>';

                const optionsHtml = [
                    '<option value="">-- Bỏ qua cột này --</option>',
                    ...nvrs.map(n => `<option value="${n.id}" ${String(n.id) === String(col.suggested_nvr_id) ? 'selected' : ''}>${escapeHtml(n.name)} (${escapeHtml(n.ip)})</option>`),
                ].join('');

                return `
                    <tr class="hover:bg-slate-800/30">
                        <td class="py-2 px-3 font-semibold text-white">${escapeHtml(col.header_name)}</td>
                        <td class="py-2 px-3">${badgeHtml}</td>
                        <td class="py-2 px-3 font-mono text-[11px] text-slate-300">${samples}</td>
                        <td class="py-2 px-3">
                            <select class="form-input text-xs py-1 px-2 w-full excel-col-map-select"
                                data-col-index="${col.col_index}" onchange="renderExcelPreviewTable()">
                                ${optionsHtml}
                            </select>
                        </td>
                    </tr>
                `;
            }).join('');
        }

        renderExcelPreviewTable();
        if (containerEl) containerEl.classList.remove('hidden');
    } catch (err) {
        ShiftImportState.previewData = null;
        showToast(`Lỗi đọc file: ${err.message}`, 'error');
    } finally {
        if (loadingEl) loadingEl.classList.add('hidden');
    }
}

function _collectCurrentColumnMapping() {
    const mapping = {};
    document.querySelectorAll('.excel-col-map-select').forEach(sel => {
        const colIdx = sel.getAttribute('data-col-index');
        mapping[colIdx] = sel.value ? parseInt(sel.value, 10) : null;
    });
    return mapping;
}

function renderExcelPreviewTable() {
    const data = ShiftImportState.previewData;
    if (!data) return;

    const headEl = document.getElementById('excelPreviewRowsHead');
    const bodyEl = document.getElementById('excelPreviewRowsBody');
    if (!headEl || !bodyEl) return;

    const mapping = _collectCurrentColumnMapping();
    const onlyNvrId = document.getElementById('excelOnlyNvrSelect')?.value || '';
    const nvrMap = {};
    (data.nvrs || []).forEach(n => { nvrMap[String(n.id)] = n; });

    const activeCols = (data.detected_columns || []).filter(col => {
        const targetId = mapping[String(col.col_index)];
        if (!targetId) return false;
        if (onlyNvrId && String(targetId) !== String(onlyNvrId)) return false;
        return true;
    });

    headEl.innerHTML = `
        <tr>
            <th class="py-2 px-2.5 whitespace-nowrap">Ngày</th>
            <th class="py-2 px-2.5 whitespace-nowrap">Ca Trực</th>
            <th class="py-2 px-2.5 whitespace-nowrap">Người KT</th>
            ${activeCols.map(c => {
                const mappedNvr = nvrMap[String(mapping[String(c.col_index)])];
                const label = mappedNvr ? mappedNvr.name : c.header_name;
                return `<th class="py-2 px-2.5 whitespace-nowrap text-sky-300">${escapeHtml(label)} <span class="text-[10px] text-slate-500 font-normal">(${escapeHtml(c.header_name)})</span></th>`;
            }).join('')}
        </tr>
    `;

    const rows = Array.isArray(data.preview_rows) ? data.preview_rows : [];
    if (rows.length === 0) {
        bodyEl.innerHTML = `<tr><td colspan="${3 + Math.max(1, activeCols.length)}" class="p-4 text-center text-slate-500">Không có dòng dữ liệu hợp lệ.</td></tr>`;
        return;
    }

    if (activeCols.length === 0) {
        bodyEl.innerHTML = `<tr><td colspan="4" class="p-4 text-center text-amber-400">Chưa có cột nào được ghép vào đầu ghi mục tiêu. Vui lòng chọn đầu ghi ở bảng ghép cột phía trên.</td></tr>`;
        return;
    }

    bodyEl.innerHTML = rows.map(row => {
        const shiftBadge = row.shift_type === 'MORNING'
            ? '<span class="text-sky-300">Sáng (07h)</span>'
            : '<span class="text-indigo-300">Chiều (14h)</span>';
        const cellsHtml = activeCols.map(c => {
            const cell = row.cells ? row.cells[String(c.col_index)] : null;
            if (!cell) return '<td class="py-1.5 px-2.5 text-slate-600">—</td>';
            const totTxt = cell.total_gb ? `${cell.total_gb} GB` : '?';
            return `<td class="py-1.5 px-2.5 font-mono text-emerald-300 whitespace-nowrap">${cell.free_gb} / ${totTxt}</td>`;
        }).join('');

        return `
            <tr class="hover:bg-slate-800/30">
                <td class="py-1.5 px-2.5 font-mono text-white whitespace-nowrap">${escapeHtml(row.inspection_date)}</td>
                <td class="py-1.5 px-2.5 whitespace-nowrap">${shiftBadge}</td>
                <td class="py-1.5 px-2.5 text-slate-300 whitespace-nowrap">${escapeHtml(row.inspector_name || '—')}</td>
                ${cellsHtml}
            </tr>
        `;
    }).join('');
}

function updateManualNvrInfoHint() {
    const sel = document.getElementById('manualNvrSelect');
    const hint = document.getElementById('manualNvrHintBadge');
    if (!sel || !hint) return;
    const nvr = Array.isArray(AppState.nvrs)
        ? AppState.nvrs.find(n => String(n.id) === String(sel.value))
        : null;
    if (!nvr) {
        hint.textContent = 'Chưa chọn đầu ghi';
        return;
    }
    if (nvr.storage_error) {
        hint.textContent = nvr.storage_error;
        return;
    }
    let totalBytes = nvr.total_bytes || 0;
    let usedBytes = nvr.used_bytes || 0;
    if (!totalBytes && Array.isArray(nvr.hdd_status)) {
        nvr.hdd_status.forEach(d => {
            totalBytes += Number(d.total_bytes || 0);
            usedBytes += Number(d.used_bytes || 0);
        });
    }
    const freeBytes = nvr.free_bytes !== undefined ? nvr.free_bytes : Math.max(0, totalBytes - usedBytes);
    const totGb = totalBytes > 0 ? (totalBytes / (1024 ** 3)).toFixed(0) : (nvr.total_gb ? Number(nvr.total_gb).toFixed(0) : '?');
    const freeGb = totalBytes > 0 || nvr.free_bytes !== undefined
        ? (freeBytes / (1024 ** 3)).toFixed(0)
        : (nvr.free_gb !== undefined ? Number(nvr.free_gb).toFixed(0) : '?');
    hint.textContent = `HDD hiện tại: Còn ${freeGb} / ${totGb} GB`;
}

function addManualShiftRow(defaults = {}) {
    const tbody = document.getElementById('manualRowsBody');
    if (!tbody) return;

    const dateVal = defaults.inspection_date || _todayIsoDate();
    const shiftVal = defaults.shift_type || 'MORNING';
    const inspVal = defaults.inspector_name || '';
    const capVal = defaults.raw_capacity || '';

    const tr = document.createElement('tr');
    tr.className = 'hover:bg-slate-800/20';
    tr.innerHTML = `
        <td class="py-1.5 px-2">
            <input type="date" class="form-input text-xs py-1 px-2 w-full manual-row-date" value="${escapeHtml(dateVal)}" />
        </td>
        <td class="py-1.5 px-2">
            <select class="form-input text-xs py-1 px-2 w-full manual-row-shift">
                <option value="MORNING" ${shiftVal === 'MORNING' ? 'selected' : ''}>Ca Sáng (07h)</option>
                <option value="AFTERNOON" ${shiftVal === 'AFTERNOON' ? 'selected' : ''}>Ca Chiều (14h)</option>
            </select>
        </td>
        <td class="py-1.5 px-2">
            <input type="text" class="form-input text-xs py-1 px-2 w-full manual-row-inspector" placeholder="Tên người kiểm tra" value="${escapeHtml(inspVal)}" />
        </td>
        <td class="py-1.5 px-2">
            <input type="text" class="form-input text-xs py-1 px-2 w-full font-mono manual-row-capacity" placeholder="Còn/Tổng GB hoặc GB trống" value="${escapeHtml(capVal)}" />
        </td>
        <td class="py-1.5 px-2 text-center">
            <button type="button" onclick="this.closest('tr').remove()" class="text-rose-400 hover:text-rose-300 p-1" title="Xóa dòng">
                <i class="ph ph-trash text-base"></i>
            </button>
        </td>
    `;
    tbody.appendChild(tr);
}

function resetManualShiftRows() {
    const tbody = document.getElementById('manualRowsBody');
    if (tbody) tbody.innerHTML = '';
}

function _normalizePasteDateToIso(raw) {
    const s = (raw || '').trim();
    if (/^\d{4}-\d{2}-\d{2}$/.test(s)) return s;
    const m = s.match(/^(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?$/);
    if (!m) return _todayIsoDate();
    const d = m[1].padStart(2, '0');
    const mo = m[2].padStart(2, '0');
    let y = m[3] || String(new Date().getFullYear());
    if (y.length === 2) y = `20${y}`;
    return `${y}-${mo}-${d}`;
}

function _normalizePasteShift(raw) {
    const s = (raw || '').toLowerCase();
    if (s.includes('chiều') || s.includes('chieu') || s.includes('afternoon') || s.includes('14')) {
        return 'AFTERNOON';
    }
    return 'MORNING';
}

function parseManualPasteIntoTable() {
    const textarea = document.getElementById('manualPasteInput');
    const text = textarea ? textarea.value.trim() : '';
    if (!text) {
        showToast('Vui lòng dán dữ liệu vào ô phía trên trước khi phân tích.', 'warning');
        return;
    }

    const lines = text.split(/\r?\n/).map(l => l.trim()).filter(Boolean);
    let added = 0;

    lines.forEach(line => {
        const delim = line.includes('\t') ? '\t' : (line.includes('|') ? '|' : (line.includes(';') ? ';' : ','));
        const parts = line.split(delim).map(p => p.trim());
        if (parts.length < 2) return;

        // Skip pasted header row if present
        if (parts[0].toLowerCase().includes('ngày') || parts[0].toLowerCase().includes('date')) return;

        let isoDate = _normalizePasteDateToIso(parts[0]);
        let shiftVal = 'MORNING';
        let inspector = '';
        let capacity = '';

        if (parts.length === 2) {
            capacity = parts[1];
        } else if (parts.length === 3) {
            shiftVal = _normalizePasteShift(parts[1]);
            capacity = parts[2];
        } else if (parts.length >= 5 && (parts[2].toLowerCase().includes('h') || /^\d{1,2}:/.test(parts[2]))) {
            // Format matching physical log sheet: Date | Buổi | Thời gian | Người KT | Capacity
            shiftVal = _normalizePasteShift(`${parts[1]} ${parts[2]}`);
            inspector = parts[3];
            capacity = parts.slice(4).join(' + ');
        } else {
            shiftVal = _normalizePasteShift(parts[1]);
            inspector = parts[2];
            capacity = parts[3];
        }

        if (!capacity) return;
        if (added === 0) {
            // Replace blank starter rows on first paste parse
            const existingCaps = Array.from(document.querySelectorAll('.manual-row-capacity')).map(el => el.value.trim());
            if (existingCaps.every(v => v === '')) {
                resetManualShiftRows();
            }
        }
        addManualShiftRow({
            inspection_date: isoDate,
            shift_type: shiftVal,
            inspector_name: inspector,
            raw_capacity: capacity,
        });
        added += 1;
    });

    if (added > 0) {
        showToast(`Đã phân tích ${added} dòng vào bảng chỉnh sửa!`, 'success');
    } else {
        showToast('Không tách được dòng hợp lệ. Hãy ngăn cách các cột bằng Tab, | hoặc ;.', 'warning');
    }
}

async function _showImportResultDialog(res) {
    let calHtml = '';
    if (res.calibration && Array.isArray(res.calibration.details)) {
        calHtml = `
            <div class="mt-3 text-left font-sans">
                <p class="text-xs text-sky-300 font-bold mb-2">
                    <i class="ph ph-calculator mr-1"></i>Kết Quả Tự Động Tính Tốc Độ Tiêu Hao Thực Tế:
                </p>
                <div class="max-h-56 overflow-y-auto border border-slate-700 rounded-lg text-xs">
                    <table class="w-full text-left border-collapse">
                        <thead>
                            <tr class="bg-slate-800 text-slate-300 border-b border-slate-700">
                                <th class="p-2">Đầu Ghi</th>
                                <th class="p-2 text-right">Tốc Độ Tính Được</th>
                                <th class="p-2 text-right">Mẫu Hợp Lệ</th>
                            </tr>
                        </thead>
                        <tbody>
                            ${res.calibration.details.map(c => `
                                <tr class="border-b border-slate-800 hover:bg-slate-800/40">
                                    <td class="p-2 font-medium text-white">${escapeHtml(c.nvr_name)}</td>
                                    <td class="p-2 text-right font-mono font-bold text-amber-400">${c.calibrated_gb_per_hour} GB/h</td>
                                    <td class="p-2 text-right text-slate-400 font-mono">${c.sample_count} cặp ca</td>
                                </tr>
                            `).join('')}
                        </tbody>
                    </table>
                </div>
                <p class="text-[11px] text-emerald-400 mt-2">
                    <i class="ph ph-check mr-1"></i>Đã lưu các mức tiêu hao GB/h mới vào hệ thống để dự báo các ca tiếp theo!
                </p>
            </div>
        `;
    }

    await Swal.fire({
        title: 'Nạp Dữ Liệu Thật Thành Công!',
        html: `
            <div class="text-left text-xs space-y-1">
                <p>${escapeHtml(res.message)}</p>
                ${calHtml}
            </div>
        `,
        icon: 'success',
        background: '#111827',
        color: '#f8fafc',
        confirmButtonColor: '#3b82f6',
    });
}

/**
 * Submit Active Real-Data Import Mode & Auto-calibrate Burn Rate
 */
async function submitSeedSampleData() {
    const mode = ShiftImportState.mode || 'excel';
    const btnSubmit = document.getElementById('btnSubmitSeed');
    const originalText = btnSubmit ? btnSubmit.innerHTML : '';
    if (btnSubmit) {
        btnSubmit.disabled = true;
        btnSubmit.innerHTML = '<i class="ph ph-spinner-gap animate-spin text-base"></i><span>Đang nạp dữ liệu thật & tính GB/h...</span>';
    }

    try {
        let res;
        let jumpMonth = null;
        let jumpYear = null;

        if (mode === 'excel') {
            const fileInput = document.getElementById('excelFileInput');
            const file = fileInput && fileInput.files ? fileInput.files[0] : null;
            if (!file) {
                throw new Error('Vui lòng chọn file Excel (.xlsx) hoặc CSV trước khi nạp.');
            }
            const mapping = _collectCurrentColumnMapping();
            const onlyNvrId = document.getElementById('excelOnlyNvrSelect')?.value || '';
            const hasMappedTarget = Object.values(mapping).some(v => v !== null && (!onlyNvrId || String(v) === String(onlyNvrId)));
            if (!hasMappedTarget) {
                throw new Error('Chưa có cột nào được ghép vào đầu ghi mục tiêu.');
            }

            const fMonth = document.getElementById('excelFilterMonth')?.value || '';
            const fYear = document.getElementById('excelFilterYear')?.value || '';
            const sheetName = document.getElementById('excelSheetSelect')?.value || '';
            const replaceExisting = Boolean(document.getElementById('excelReplaceExisting')?.checked);

            const formData = new FormData();
            formData.append('file', file);
            formData.append('column_mapping', JSON.stringify(mapping));
            if (sheetName) formData.append('sheet_name', sheetName);
            if (onlyNvrId) formData.append('only_nvr_id', onlyNvrId);
            if (fMonth) formData.append('filter_month', fMonth);
            if (fYear) formData.append('filter_year', fYear);
            formData.append('replace_existing', replaceExisting ? 'true' : 'false');

            res = await apiMultipartRequest('/shifts/import/file', formData);

            // Switch table view to imported month/year if present in preview
            if (fMonth && fYear) {
                jumpMonth = parseInt(fMonth, 10);
                jumpYear = parseInt(fYear, 10);
            } else if (ShiftImportState.previewData && Array.isArray(ShiftImportState.previewData.preview_rows) && ShiftImportState.previewData.preview_rows.length > 0) {
                const firstDate = ShiftImportState.previewData.preview_rows[0].inspection_date;
                const dParts = String(firstDate).split('-');
                if (dParts.length === 3) {
                    jumpYear = parseInt(dParts[0], 10);
                    jumpMonth = parseInt(dParts[1], 10);
                }
            }
        } else if (mode === 'manual') {
            const nvrIdVal = document.getElementById('manualNvrSelect')?.value;
            if (!nvrIdVal) {
                throw new Error('Vui lòng chọn đầu ghi cần nhập dữ liệu.');
            }
            const replaceExisting = Boolean(document.getElementById('manualReplaceExisting')?.checked);
            const rowEls = Array.from(document.querySelectorAll('#manualRowsBody tr'));
            const rows = [];
            rowEls.forEach(tr => {
                const d = tr.querySelector('.manual-row-date')?.value?.trim();
                const s = tr.querySelector('.manual-row-shift')?.value?.trim();
                const insp = tr.querySelector('.manual-row-inspector')?.value?.trim() || '';
                const cap = tr.querySelector('.manual-row-capacity')?.value?.trim();
                if (d && s && cap) {
                    rows.push({
                        inspection_date: d,
                        shift_type: s,
                        inspector_name: insp || null,
                        raw_capacity: cap,
                    });
                }
            });
            if (rows.length === 0) {
                throw new Error('Vui lòng nhập ít nhất 1 dòng có Ngày và Dung lượng hợp lệ.');
            }

            res = await apiRequest('/shifts/import/manual', 'POST', {
                nvr_id: parseInt(nvrIdVal, 10),
                replace_existing: replaceExisting,
                rows: rows,
            });
            const dParts = rows[0].inspection_date.split('-');
            if (dParts.length === 3) {
                jumpYear = parseInt(dParts[0], 10);
                jumpMonth = parseInt(dParts[1], 10);
            }
        } else {
            const liveNvrVal = document.getElementById('liveNvrSelect')?.value || '';
            const liveDate = document.getElementById('liveDateInput')?.value || _todayIsoDate();
            const liveShift = document.getElementById('liveShiftSelect')?.value || _detectDefaultShiftValue();
            const liveInspector = document.getElementById('liveInspectorInput')?.value?.trim() || 'Trực ban SOC';
            const replaceExisting = Boolean(document.getElementById('liveReplaceExisting')?.checked);
            const sendTelegram = Boolean(document.getElementById('liveSendTelegram')?.checked);

            res = await apiRequest('/shifts/import/live-nvr', 'POST', {
                nvr_id: liveNvrVal ? parseInt(liveNvrVal, 10) : null,
                inspection_date: liveDate,
                shift_type: liveShift,
                inspector_name: liveInspector,
                replace_existing: replaceExisting,
                send_telegram: sendTelegram,
            });
            const dParts = liveDate.split('-');
            if (dParts.length === 3) {
                jumpYear = parseInt(dParts[0], 10);
                jumpMonth = parseInt(dParts[1], 10);
            }
        }

        closeSeedSampleModal();
        await _showImportResultDialog(res);

        if (jumpMonth && jumpYear) {
            const fMonthEl = document.getElementById('shiftFilterMonth');
            const fYearEl = document.getElementById('shiftFilterYear');
            if (fMonthEl) fMonthEl.value = jumpMonth;
            if (fYearEl) fYearEl.value = jumpYear;
        }
        await loadShiftTableData();
    } catch (err) {
        console.error('Import failed:', err);
        showToast(`Lỗi nạp dữ liệu: ${err.message}`, 'error');
    } finally {
        if (btnSubmit) {
            btnSubmit.disabled = false;
            btnSubmit.innerHTML = originalText;
        }
    }
}

/**
 * Auto-calibrate Burn Rates from Inspection History
 */
async function autoCalibrateBurnRates() {
    const btn = document.getElementById('btnCalibrate');
    const originalText = btn ? btn.innerHTML : '';
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<i class="ph ph-spinner-gap animate-spin text-base"></i><span>Đang tính toán...</span>';
    }

    try {
        const targetNvrId = ShiftState.nvrId ? parseInt(ShiftState.nvrId) : null;
        const res = await apiRequest('/shifts/auto-calibrate-burn-rates', 'POST', {
            nvr_id: targetNvrId
        });

        let listHtml = '';
        if (Array.isArray(res.details)) {
            listHtml = res.details.map(d => `
                <tr class="border-b border-slate-800">
                    <td class="p-2 font-bold text-white">${escapeHtml(d.nvr_name)}</td>
                    <td class="p-2 text-right font-mono font-bold text-amber-400">~${d.calibrated_gb_per_hour} GB/h</td>
                    <td class="p-2 text-right font-mono text-slate-400">${d.sample_count} cặp ca</td>
                </tr>
            `).join('');
        }

        await Swal.fire({
            title: 'Học Tốc Độ Tiêu Hao Hoàn Tất!',
            icon: 'success',
            html: `
                <div class="text-left text-xs space-y-2 mt-2">
                    <p class="text-slate-300">Đã phân tích lịch sử biến thiên dung lượng của các ca trực:</p>
                    <div class="max-h-60 overflow-y-auto border border-slate-700 rounded-lg">
                        <table class="w-full text-left text-xs">
                            <thead class="bg-slate-800 text-slate-300">
                                <tr>
                                    <th class="p-2">Đầu Ghi</th>
                                    <th class="p-2 text-right">GB/h Thực Tế</th>
                                    <th class="p-2 text-right">Số Ca Đo</th>
                                </tr>
                            </thead>
                            <tbody>${listHtml}</tbody>
                        </table>
                    </div>
                    <p class="text-emerald-400 text-[11px] font-semibold mt-2 flex items-center gap-1.5">
                        <i class="ph ph-check-circle text-sm"></i>
                        <span>Tốc độ này sẽ tự động được sử dụng trong các lần kiểm tra ca trực và thông báo Telegram!</span>
                    </p>
                </div>
            `,
            background: document.documentElement.classList.contains('light') ? '#ffffff' : '#101216',
            color: document.documentElement.classList.contains('light') ? '#111317' : '#f4f4f6',
            confirmButtonColor: '#d97706',
        });

        await loadShiftTableData();
    } catch (err) {
        console.error('Calibrate error:', err);
        showToast(`Lỗi tính toán tốc độ: ${err.message}`, 'error');
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = originalText;
        }
    }
}

/**
 * Clear All Shift Inspection Records
 */
async function confirmClearShiftData() {
    const isFilteredNvr = ShiftState.nvrId && ShiftState.nvrId !== '';
    const nvrObj = isFilteredNvr && Array.isArray(AppState.nvrs)
        ? AppState.nvrs.find(n => String(n.id) === String(ShiftState.nvrId))
        : null;

    const confirmTitle = isFilteredNvr && nvrObj
        ? `Xóa Lịch Sử Đầu Ghi ${nvrObj.name}?`
        : 'Xóa Toàn Bộ Lịch Sử Ca Trực?';

    const confirmText = isFilteredNvr && nvrObj
        ? `Hệ thống sẽ chỉ xóa các bản ghi kiểm tra ca trực của đầu ghi "${nvrObj.name}". Các đầu ghi khác vẫn được giữ nguyên.`
        : 'Hành động này sẽ xóa toàn bộ các bản ghi kiểm tra ca trực hiện có trong hệ thống.';

    const confirm = await Swal.fire({
        title: confirmTitle,
        text: confirmText,
        icon: 'warning',
        showCancelButton: true,
        confirmButtonText: 'Đồng ý xóa',
        cancelButtonText: 'Hủy',
        confirmButtonColor: '#ef4444',
        cancelButtonColor: '#475569',
        background: '#111827',
        color: '#f8fafc',
    });

    if (!confirm.isConfirmed) return;

    try {
        let url = '/shifts/clear-history';
        if (isFilteredNvr) {
            url += `?nvr_id=${encodeURIComponent(ShiftState.nvrId)}`;
        }
        const res = await apiRequest(url, 'DELETE');
        showToast(res.message || 'Đã xóa dữ liệu ca trực thành công!', 'info');
        await loadShiftTableData();
    } catch (err) {
        showToast(`Lỗi xóa dữ liệu: ${err.message}`, 'error');
    }
}

/**
 * Dispatch Telegram Shift Report Now
 */
async function sendShiftReportTelegramNow() {
    const btn = document.getElementById('btnSendTelegram');
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<i class="ph ph-spinner-gap animate-spin text-base"></i><span>Đang gửi...</span>';
    }

    try {
        const res = await apiRequest('/settings/telegram/send-test-report', 'POST');
        if (res.success) {
            showToast('Đã gửi báo cáo ca trực vào nhóm Telegram thành công!', 'success');
        } else {
            showToast(res.message || 'Không thể gửi Telegram. Vui lòng kiểm tra cấu hình!', 'warning');
        }
        await loadShiftTableData();
    } catch (err) {
        showToast(`Lỗi gửi Telegram: ${err.message}`, 'error');
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = '<i class="ph ph-paper-plane-tilt ink-online text-base"></i><span>Gửi Telegram</span>';
        }
    }
}
