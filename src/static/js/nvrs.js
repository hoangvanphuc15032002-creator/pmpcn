/**
 * Enterprise NVR Management System - NVRs & Dahua HDD Manager Module
 */

const NvrPageState = {
    page: 1,
    pageSize: 12,
    total: 0,
    totalPages: 1,
    items: [],
    searchTimer: null,
    activeDetailNvrId: null,
};

async function loadNvrsList(showLoading = true, resetPage = false) {
    const container = document.getElementById('nvrsGridContainer');
    if (resetPage) NvrPageState.page = 1;

    if (showLoading && container) {
        container.innerHTML = `
            <div class="col-span-full py-16 text-center text-slate-400">
                <i class="ph ph-spinner-gap animate-spin text-2xl ink-brand mb-2 block"></i>
                <p class="text-xs">Đang tải danh sách thiết bị NVR...</p>
            </div>
        `;
    }

    try {
        const searchVal = (document.getElementById('nvrSearchInput')?.value || '').trim();
        const statusVal = document.getElementById('nvrStatusFilter')?.value || 'ALL';
        const skip = (NvrPageState.page - 1) * NvrPageState.pageSize;

        let url = `/nvrs?skip=${skip}&limit=${NvrPageState.pageSize}`;
        if (searchVal) url += `&search=${encodeURIComponent(searchVal)}`;
        if (statusVal && statusVal !== 'ALL') url += `&status=${encodeURIComponent(statusVal)}`;

        const data = await apiRequest(url);
        const items = data.items || [];
        const total = Number(data.total ?? items.length);

        NvrPageState.items = items;
        NvrPageState.total = total;
        NvrPageState.totalPages = Math.max(1, Math.ceil(total / NvrPageState.pageSize));

        // Keep AppState.nvrs populated for dropdowns in other modules when unfiltered
        if (!searchVal && statusVal === 'ALL' && total <= NvrPageState.pageSize && NvrPageState.page === 1) {
            AppState.nvrs = items;
        } else if (!Array.isArray(AppState.nvrs) || AppState.nvrs.length === 0) {
            apiRequest('/nvrs?limit=100').then(all => {
                if (all && Array.isArray(all.items)) AppState.nvrs = all.items;
            }).catch(() => { });
        }

        renderNvrsList(items);

        // Live-refresh floating Detail Modal if currently open
        if (NvrPageState.activeDetailNvrId) {
            const refreshed = items.find(n => n.id === NvrPageState.activeDetailNvrId)
                || (AppState.nvrs || []).find(n => n.id === NvrPageState.activeDetailNvrId);
            if (refreshed) {
                renderNvrDetailModal(refreshed);
            } else {
                closeNvrDetailModal();
            }
        }

        renderPaginationBar('nvrsPaginationBar', {
            page: NvrPageState.page,
            pageSize: NvrPageState.pageSize,
            total: NvrPageState.total,
            totalPages: NvrPageState.totalPages,
            itemLabel: 'đầu ghi NVR',
            pageSizeOptions: [9, 12, 24, 50],
            onPageChange: (nextPage) => {
                NvrPageState.page = nextPage;
                loadNvrsList(false, false);
            },
            onPageSizeChange: (nextSize) => {
                NvrPageState.pageSize = nextSize;
                NvrPageState.page = 1;
                loadNvrsList(false, false);
            },
        });
    } catch (err) {
        renderPaginationBar('nvrsPaginationBar', { total: 0 });
        if (container) {
            container.innerHTML = `
                <div class="col-span-full py-12 text-center text-rose-400">
                    <i class="ph ph-warning-circle text-2xl mb-2 block"></i>
                    <p class="text-xs">Không thể kết nối danh sách NVR: ${escapeHtml(err.message)}</p>
                </div>
            `;
        }
    }
}

function filterNvrsList() {
    clearTimeout(NvrPageState.searchTimer);
    NvrPageState.searchTimer = setTimeout(() => {
        loadNvrsList(false, true);
    }, 250);
}

function _getNvrStatusVisual(nvr) {
    const checkStorageEnabled = nvr.check_storage !== false;
    const storagePermErr = checkStorageEnabled
        ? (nvr.storage_error || (
            Array.isArray(nvr.hdd_status)
                ? (nvr.hdd_status.find(d => d && d.permission_denied)?.error_message || null)
                : null
        ))
        : null;

    let rackStateCls = 'rack-online';
    let statusBadge = `<span class="badge badge-online"><span class="status-dot online"></span>ONLINE</span>`;
    if (nvr.status === 'OFFLINE') {
        rackStateCls = 'rack-offline';
        statusBadge = `<span class="badge badge-offline"><span class="status-dot offline"></span>OFFLINE</span>`;
    } else if (storagePermErr) {
        rackStateCls = 'rack-warning';
        statusBadge = `<span class="badge badge-warning" title="${escapeHtml(storagePermErr)}"><span class="status-dot warning"></span>HTTP 403</span>`;
    } else if (nvr.status === 'WARNING') {
        rackStateCls = 'rack-warning';
        statusBadge = `<span class="badge badge-warning"><span class="status-dot warning"></span>WARNING</span>`;
    } else if (nvr.status === 'ERROR') {
        rackStateCls = 'rack-error';
        statusBadge = `<span class="badge badge-offline"><span class="status-dot offline"></span>HDD ERROR</span>`;
    }
    return { checkStorageEnabled, storagePermErr, rackStateCls, statusBadge };
}

function _summarizeNvrDrives(nvr) {
    const drives = Array.isArray(nvr.hdd_status)
        ? nvr.hdd_status.filter(d => d && !d.permission_denied && Number(d.total_bytes || 0) > 0)
        : [];
    let totalBytes = 0;
    let usedBytes = 0;
    let hasErr = false;
    drives.forEach(d => {
        totalBytes += Number(d.total_bytes || 0);
        usedBytes += Number(d.used_bytes || 0);
        if (d.is_error) hasErr = true;
    });
    const freeBytes = Math.max(0, totalBytes - usedBytes);
    const totalG = totalBytes > 0 ? Math.round(totalBytes / (1024 ** 3)) : 0;
    const freeG = totalBytes > 0 ? Math.round(freeBytes / (1024 ** 3)) : 0;
    const pctUsed = totalBytes > 0 ? Math.min(100, Math.round((usedBytes / totalBytes) * 1000) / 10) : 0;
    const pctFree = totalBytes > 0 ? Math.max(0, Math.round((100 - pctUsed) * 10) / 10) : 0;
    return { count: drives.length, totalBytes, freeBytes, totalG, freeG, pctUsed, pctFree, hasErr };
}

function renderNvrsList(nvrs = NvrPageState.items) {
    const container = document.getElementById('nvrsGridContainer');
    if (!container) return;

    if (!nvrs || nvrs.length === 0) {
        container.innerHTML = `
            <div class="col-span-full surface-panel p-12 text-center ink-muted">
                <i class="ph ph-video-camera-slash text-4xl mb-3 block opacity-70"></i>
                <p class="text-sm font-medium ink-secondary">Không tìm thấy thiết bị NVR nào phù hợp</p>
                ${hasRole([ROLES.SUPER_ADMIN, ROLES.ADMIN]) ? `
                    <button onclick="openNvrModal()" class="btn btn-primary mt-4">
                        <i class="ph ph-plus text-base"></i><span>Thêm NVR Mới</span>
                    </button>
                ` : ''}
            </div>
        `;
        return;
    }

    const isAdmin = hasRole([ROLES.SUPER_ADMIN, ROLES.ADMIN]);

    container.innerHTML = nvrs.map(nvr => {
        const { checkStorageEnabled, storagePermErr, rackStateCls, statusBadge } = _getNvrStatusVisual(nvr);
        const drv = _summarizeNvrDrives(nvr);

        const offCnt = Array.isArray(nvr.offline_channels) ? nvr.offline_channels.length : 0;
        const cfgCnt = Number(nvr.channel_count) || 0;
        const onCnt = Math.max(0, cfgCnt - offCnt);
        const totalSlots = Number(nvr.total_channels) || 32;

        // Compact 1-block Storage Summary (uniform height across all cards)
        let compactStorageHtml = '';
        if (!checkStorageEnabled) {
            compactStorageHtml = `
                <div class="surface-subtle rounded-md px-3 py-2 flex items-center justify-between gap-2 text-xs">
                    <span class="ink-secondary flex items-center gap-1.5 truncate">
                        <i class="ph ph-video-camera ink-brand text-sm flex-shrink-0"></i>
                        <span class="truncate">Chỉ giám sát Camera</span>
                    </span>
                    <span class="badge badge-info text-[11px] py-0.5 px-1.5 flex-shrink-0">Bỏ qua HDD</span>
                </div>
            `;
        } else if (storagePermErr) {
            compactStorageHtml = `
                <div class="status-box-warning rounded-md px-3 py-2 flex items-center justify-between gap-2 text-xs">
                    <span class="flex items-center gap-1.5 truncate font-medium">
                        <i class="ph ph-lock text-sm flex-shrink-0"></i>
                        <span class="truncate">Thiếu quyền đọc HDD (HTTP 403)</span>
                    </span>
                </div>
            `;
        } else if (drv.count > 0) {
            const barColor = drv.pctFree < 10
                ? '#fb7185'
                : (drv.pctFree < 20 ? '#fb923c' : (drv.pctFree < 40 ? '#facc15' : (drv.pctFree < 70 ? '#818cf8' : '#38bdf8')));
            compactStorageHtml = `
                <div class="surface-subtle rounded-md px-3 py-2 space-y-1.5">
                    <div class="flex items-center justify-between gap-2 text-xs">
                        <span class="ink-secondary flex items-center gap-1.5 truncate">
                            <i class="ph ph-hard-drives ink-brand text-sm flex-shrink-0"></i>
                            <span class="font-medium">${drv.count} ổ cứng</span>
                            ${drv.hasErr ? '<span class="badge badge-offline text-[10px] py-0 px-1">Lỗi</span>' : ''}
                        </span>
                        <span class="font-mono whitespace-nowrap">
                            <strong class="ink-primary">${drv.freeG.toLocaleString('vi-VN')}G</strong>
                            <span class="ink-muted">/${drv.totalG.toLocaleString('vi-VN')}G</span>
                            <span class="ink-brand font-semibold ml-1">(${drv.pctFree}%)</span>
                        </span>
                    </div>
                    <div class="w-full rounded-full h-1.5 overflow-hidden" style="background-color: var(--border-default);">
                        <div class="h-1.5 rounded-full transition-all duration-300" style="width: ${drv.pctUsed}%; background-color: ${barColor};"></div>
                    </div>
                </div>
            `;
        } else {
            compactStorageHtml = `
                <div class="surface-subtle rounded-md px-3 py-2 flex items-center justify-between gap-2 text-xs ink-muted">
                    <span class="flex items-center gap-1.5 truncate">
                        <i class="ph ph-hard-drive text-sm flex-shrink-0"></i>
                        <span class="truncate">Chưa nhận diện ổ cứng</span>
                    </span>
                    <span class="font-mono">--</span>
                </div>
            `;
        }

        // Compact 1-line Camera Summary
        const camBoxCls = (offCnt > 0 || nvr.last_camera_error) ? 'status-box-error' : 'surface-subtle';
        const compactCamHtml = `
            <div class="${camBoxCls} rounded-md px-3 py-2 flex items-center justify-between gap-2 text-xs">
                <div class="flex items-center gap-2 font-mono min-w-0 truncate">
                    <i class="ph ph-video-camera ${offCnt > 0 ? 'ink-error' : 'ink-online'} text-sm flex-shrink-0"></i>
                    <span class="ink-online font-bold">${onCnt} On</span>
                    <span class="${offCnt > 0 ? 'ink-error font-bold' : 'ink-muted'}">${offCnt} Off</span>
                    <span class="ink-muted">/ ${totalSlots}</span>
                </div>
                <button type="button" onclick="openCameraMonitorForNvr(${nvr.id}, 'configured')"
                    class="ink-brand hover:underline font-medium flex-shrink-0 inline-flex items-center gap-0.5">
                    <span>Ma trận</span>
                    <i class="ph ph-arrow-right text-xs"></i>
                </button>
            </div>
        `;

        return `
            <article class="rack-unit-card ${rackStateCls} p-4 pl-5 flex flex-col justify-between gap-3">
                <!-- 1. Compact Header -->
                <div class="flex items-start justify-between gap-2.5">
                    <div class="min-w-0">
                        <div class="flex items-center gap-1.5 flex-wrap">
                            <button type="button" onclick="openNvrDetailModal(${nvr.id})"
                                class="font-display text-[16px] font-bold ink-primary hover:underline text-left truncate"
                                title="Mở chi tiết thiết bị">
                                ${escapeHtml(nvr.name)}
                            </button>
                            ${!checkStorageEnabled ? `<span class="badge badge-info text-[10.5px] py-0.5 px-1.5">Chỉ Cam</span>` : ''}
                            ${nvr.used_protocol ? `<span class="badge badge-neutral font-mono text-[10.5px] py-0.5 px-1.5">${escapeHtml(nvr.used_protocol)}</span>` : ''}
                        </div>
                        <p class="text-xs ink-muted font-mono mt-0.5 truncate" title="${escapeHtml(nvr.scheme || 'http')}://${escapeHtml(nvr.ip)}:${nvr.port}${nvr.location ? ' · ' + escapeHtml(nvr.location) : ''}">
                            ${escapeHtml(nvr.ip)}:${nvr.port}${nvr.location ? ` · <span class="font-sans">${escapeHtml(nvr.location)}</span>` : ''}
                        </p>
                    </div>
                    <div class="flex-shrink-0">${statusBadge}</div>
                </div>

                <!-- 2. Compact Telemetry (Camera + Storage) -->
                <div class="space-y-2">
                    ${compactCamHtml}
                    ${compactStorageHtml}
                </div>

                <!-- 3. Clean Action Footer -->
                <div class="pt-2.5 section-divider flex items-center justify-between gap-2">
                    <button type="button" onclick="openNvrDetailModal(${nvr.id})" class="btn btn-primary btn-sm">
                        <i class="ph ph-info text-base"></i>
                        <span>Chi tiết</span>
                    </button>

                    <div class="flex items-center gap-1.5">
                        ${isAdmin ? `
                            <button type="button" onclick="triggerNvrPoll(${nvr.id}, this)" id="btnPoll-${nvr.id}" class="btn btn-secondary btn-sm px-2.5" title="${checkStorageEnabled ? 'Quét camera & dung lượng ổ cứng ngay' : 'Quét camera ngay'}">
                                <i class="ph ph-arrows-clockwise text-base"></i>
                                <span class="hidden sm:inline">Quét</span>
                            </button>
                            <button type="button" onclick="openNvrModal(${nvr.id})" class="btn btn-secondary btn-sm px-2.5" title="Chỉnh sửa cấu hình">
                                <i class="ph ph-pencil-simple text-base"></i>
                                <span class="hidden sm:inline">Sửa</span>
                            </button>
                        ` : `
                            <span class="text-[11px] ink-muted font-mono truncate">${formatDate(nvr.last_polled_at)}</span>
                        `}
                    </div>
                </div>
            </article>
        `;
    }).join('');
}

function openNvrDetailModal(nvrId) {
    const nvr = (NvrPageState.items || []).find(n => n.id === nvrId)
        || (AppState.nvrs || []).find(n => n.id === nvrId);
    if (!nvr) {
        showToast('Không tìm thấy thông tin thiết bị NVR.', 'warning');
        return;
    }

    const modal = document.getElementById('modalNvrDetail');
    if (!modal) {
        showToast('Không tìm thấy cửa sổ chi tiết. Vui lòng nhấn Ctrl + F5.', 'error');
        return;
    }

    NvrPageState.activeDetailNvrId = nvr.id;
    renderNvrDetailModal(nvr);
    modal.classList.remove('hidden');
}

function closeNvrDetailModal() {
    NvrPageState.activeDetailNvrId = null;
    const modal = document.getElementById('modalNvrDetail');
    if (modal) modal.classList.add('hidden');
}

function renderNvrDetailModal(nvr) {
    const { checkStorageEnabled, storagePermErr, statusBadge } = _getNvrStatusVisual(nvr);
    const isAdmin = hasRole([ROLES.SUPER_ADMIN, ROLES.ADMIN]);

    const titleEl = document.getElementById('nvrDetailTitle');
    const idBadgeEl = document.getElementById('nvrDetailIdBadge');
    const statusBadgeEl = document.getElementById('nvrDetailStatusBadge');
    const extraBadgesEl = document.getElementById('nvrDetailExtraBadges');
    const subtitleEl = document.getElementById('nvrDetailSubtitle');
    const bodyEl = document.getElementById('nvrDetailBody');
    const footerLeftEl = document.getElementById('nvrDetailFooterLeft');
    const footerRightEl = document.getElementById('nvrDetailFooterRight');

    if (titleEl) titleEl.textContent = nvr.name;
    if (idBadgeEl) idBadgeEl.textContent = `#${nvr.id}`;
    if (statusBadgeEl) statusBadgeEl.innerHTML = statusBadge;
    if (extraBadgesEl) {
        extraBadgesEl.innerHTML = `
            ${!checkStorageEnabled ? `<span class="badge badge-info text-xs"><i class="ph ph-video-camera text-xs"></i>Chỉ giám sát Cam</span>` : ''}
            ${nvr.used_protocol ? `<span class="badge badge-online font-mono text-xs">${escapeHtml(nvr.used_protocol)}</span>` : ''}
            ${nvr.model ? `<span class="badge badge-neutral font-mono text-xs">${escapeHtml(nvr.model)}</span>` : ''}
        `;
    }
    if (subtitleEl) {
        subtitleEl.innerHTML = `<i class="ph ph-map-pin ink-muted mr-1"></i>${escapeHtml(nvr.location || 'Chưa thiết lập vị trí')} &middot; <span class="font-mono text-xs">Cập nhật: ${formatDate(nvr.last_polled_at)}</span>`;
    }

    // Build full Dahua Local Store Table (same full detail, now cleanly housed inside the floating modal)
    let hddContentHtml = '';
    if (!checkStorageEnabled) {
        hddContentHtml = `
            <div class="dahua-store-panel p-4 flex flex-wrap items-center justify-between gap-3">
                <div class="flex items-start gap-2.5 min-w-0">
                    <i class="ph ph-arrows-clockwise ink-brand text-lg flex-shrink-0 mt-0.5"></i>
                    <div class="min-w-0">
                        <div class="text-sm font-semibold ink-primary">Không kiểm tra dung lượng ổ cứng</div>
                        <p class="text-[13px] ink-secondary mt-0.5 leading-relaxed">
                            Đầu ghi đang ở chế độ chỉ giám sát Camera (bỏ qua quét HDD, cảnh báo treo ổ, báo cáo ca trực &amp; xuất báo cáo ổ ghi).
                        </p>
                    </div>
                </div>
                ${isAdmin ? `
                    <button type="button" onclick="toggleNvrCheckStorage(${nvr.id}, true)" id="btnToggleStorage-${nvr.id}" class="btn btn-secondary btn-sm flex-shrink-0">
                        <i class="ph ph-hard-drives text-base ink-brand"></i><span>Bật kiểm tra HDD</span>
                    </button>
                ` : ''}
            </div>
        `;
    } else if (storagePermErr) {
        hddContentHtml = `
            <div class="p-4 rounded-md status-box-warning space-y-2">
                <div class="flex flex-wrap items-center justify-between gap-2">
                    <span class="text-sm font-semibold flex items-center gap-2">
                        <i class="ph ph-lock text-base"></i>
                        <span>${escapeHtml(storagePermErr)}</span>
                    </span>
                    ${isAdmin ? `
                        <div class="flex items-center gap-2 flex-shrink-0">
                            <button type="button" onclick="toggleNvrCheckStorage(${nvr.id}, false)" id="btnToggleStorage-${nvr.id}" class="btn btn-secondary btn-sm py-1 min-h-[30px] text-xs">
                                <i class="ph ph-eye-slash text-sm"></i><span>Tắt KT ổ cứng</span>
                            </button>
                            <button type="button" onclick="debugStorage(${nvr.id})" class="btn btn-secondary btn-sm py-1 min-h-[30px] text-xs">
                                <i class="ph ph-stethoscope text-sm ink-brand"></i><span>Chẩn đoán</span>
                            </button>
                        </div>
                    ` : ''}
                </div>
                <p class="text-[13px] leading-relaxed">
                    Tài khoản <code class="font-semibold">${escapeHtml(nvr.username)}</code> trên đầu ghi bị từ chối quyền đọc HDD (<code>Authority:check failure</code>). Hãy cấp quyền <strong>Store Management</strong> hoặc đổi sang tài khoản Admin để xem dung lượng thật.
                </p>
            </div>
        `;
    } else if (Array.isArray(nvr.hdd_status) && nvr.hdd_status.length > 0) {
        const rows = nvr.hdd_status.map((d, idx) => {
            const info = parseDahuaDrive(d, idx);
            const drvBadge = info.isErr
                ? `<span class="badge badge-offline"><i class="ph ph-warning-circle text-sm"></i>${escapeHtml(info.statusText)}</span>`
                : `<span class="badge badge-online"><i class="ph ph-check-circle text-sm"></i>${escapeHtml(info.statusText)}</span>`;

            const barColor = info.pctUsed >= 90 ? 'var(--status-error)' : (info.pctUsed >= 80 ? 'var(--status-warning)' : 'var(--brand-primary)');

            let partsHtml = '';
            const toggleId = `detail-part-nvr-${nvr.id}-${idx}`;
            if (info.partitions.length > 0) {
                const partRows = info.partitions.map((p, pIdx) => {
                    const pTotG = (Number(p.total_bytes || 0) / (1024 ** 3)).toFixed(2);
                    const pFreeG = (Number(p.free_bytes || 0) / (1024 ** 3)).toFixed(2);
                    return `
                        <div class="flex items-center justify-between text-xs py-1.5 px-2.5 rounded surface-subtle font-mono">
                            <span class="ink-secondary">${escapeHtml(p.path || `p${pIdx}`)}</span>
                            <span>Trống: <strong class="ink-online">${pFreeG}G</strong> / ${pTotG}G</span>
                        </div>
                    `;
                }).join('');

                partsHtml = `
                    <div class="mt-2 pt-2 border-t" style="border-color: var(--border-default);">
                        <button onclick="toggleCollapse('${toggleId}')" type="button" class="text-xs ink-brand hover:underline font-medium flex items-center justify-between w-full">
                            <span>Chi tiết ${info.partitions.length} phân vùng</span>
                            <i class="ph ph-caret-down text-xs transition-transform" id="icon-${toggleId}"></i>
                        </button>
                        <div id="${toggleId}" class="hidden space-y-1.5 mt-2">${partRows}</div>
                    </div>
                `;
            }

            return `
                <tr>
                    <td class="font-semibold ink-primary">
                        <div class="flex items-center gap-2">
                            <i class="ph ph-hard-drive ink-brand text-base"></i>
                            <span class="font-bold">${escapeHtml(info.devName)}</span>
                            <span class="text-xs ink-muted font-mono">(${escapeHtml(info.path)})</span>
                        </div>
                    </td>
                    <td><span class="badge badge-neutral font-mono">${escapeHtml(info.op)}</span></td>
                    <td>${drvBadge}</td>
                    <td class="space-metric">${escapeHtml(info.freeTotalSpace)}</td>
                </tr>
                <tr>
                    <td colspan="4" class="p-3" style="background-color: var(--bg-subtle);">
                        <div class="w-full rounded-full h-2 overflow-hidden" style="background-color: var(--border-default);">
                            <div class="h-2 rounded-full transition-all duration-500" style="width: ${info.pctUsed}%; background-color: ${barColor};"></div>
                        </div>
                        <div class="flex items-center justify-between text-xs ink-secondary font-mono mt-1.5">
                            <span>Đã dùng: <strong class="ink-primary">${info.usedG}G</strong> (${info.pctUsed}%)</span>
                            <span>Còn trống: <strong class="ink-online">${info.freeG}G</strong></span>
                        </div>
                        ${partsHtml}
                    </td>
                </tr>
            `;
        }).join('');

        hddContentHtml = `
            <div class="dahua-store-panel">
                <div class="dahua-store-header">
                    <span class="text-[13px] font-semibold ink-primary flex items-center gap-2">
                        <i class="ph ph-database ink-brand text-base"></i>
                        <span>Quản lý ổ cứng (Local Store · ${nvr.hdd_status.length} ổ)</span>
                    </span>
                    ${isAdmin ? `
                        <div class="flex items-center gap-3">
                            <button type="button" onclick="toggleNvrCheckStorage(${nvr.id}, false)" id="btnToggleStorage-${nvr.id}" class="text-[13px] ink-secondary hover:ink-primary hover:underline font-medium flex items-center gap-1" title="Chuyển sang chế độ chỉ giám sát Camera">
                                <i class="ph ph-eye-slash text-sm"></i><span>Tắt KT ổ cứng</span>
                            </button>
                            <button type="button" onclick="debugStorage(${nvr.id})" class="text-[13px] ink-brand hover:underline font-medium flex items-center gap-1">
                                <i class="ph ph-stethoscope text-sm"></i><span>Chẩn đoán</span>
                            </button>
                        </div>
                    ` : ''}
                </div>
                <div class="overflow-x-auto">
                    <table class="dahua-store-table">
                        <thead>
                            <tr>
                                <th>Tên ổ đĩa</th>
                                <th>Chế độ</th>
                                <th>Trạng thái</th>
                                <th>Trống / Tổng</th>
                            </tr>
                        </thead>
                        <tbody>${rows}</tbody>
                    </table>
                </div>
            </div>
        `;
    } else {
        hddContentHtml = `
            <div class="dahua-store-panel p-4 text-sm ink-muted flex flex-wrap items-center justify-between gap-2">
                <span class="flex items-center gap-2"><i class="ph ph-hard-drive text-base"></i>Chưa nhận diện ổ cứng (No Disk)</span>
                ${isAdmin ? `
                    <div class="flex items-center gap-3">
                        <button type="button" onclick="toggleNvrCheckStorage(${nvr.id}, false)" id="btnToggleStorage-${nvr.id}" class="ink-secondary hover:ink-primary hover:underline text-sm font-medium inline-flex items-center gap-1">
                            <i class="ph ph-eye-slash text-sm"></i><span>Tắt KT ổ cứng</span>
                        </button>
                        <button type="button" onclick="debugStorage(${nvr.id})" class="ink-brand hover:underline text-sm font-medium">Chẩn đoán</button>
                    </div>
                ` : ''}
            </div>
        `;
    }

    const offCnt = Array.isArray(nvr.offline_channels) ? nvr.offline_channels.length : 0;
    const cfgCnt = Number(nvr.channel_count) || 0;
    const onCnt = Math.max(0, cfgCnt - offCnt);
    const totalSlots = Number(nvr.total_channels) || 32;
    const webUrl = `${nvr.scheme || 'http'}://${nvr.ip}:${nvr.port}`;

    if (bodyEl) {
        bodyEl.innerHTML = `
            <!-- Network & Account Info Grid -->
            <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div class="surface-subtle rounded-md px-3.5 py-2.5 flex items-center justify-between gap-2 text-[13px]">
                    <div class="min-w-0">
                        <span class="text-xs ink-muted block">Địa chỉ kết nối</span>
                        <strong class="font-mono ink-brand font-semibold truncate block mt-0.5">${escapeHtml(webUrl)}</strong>
                    </div>
                    <a href="${escapeHtml(webUrl)}" target="_blank" rel="noopener" class="btn btn-secondary btn-sm py-1 min-h-[28px] text-xs flex-shrink-0">
                        <span>Mở Web</span>
                        <i class="ph ph-arrow-square-out text-sm"></i>
                    </a>
                </div>
                <div class="surface-subtle rounded-md px-3.5 py-2.5 flex items-center justify-between gap-2 text-[13px]">
                    <div class="min-w-0">
                        <span class="text-xs ink-muted block">Tài khoản &amp; Giao thức quét</span>
                        <strong class="font-mono ink-primary font-semibold block mt-0.5">${escapeHtml(nvr.username)} &middot; <span class="uppercase">${escapeHtml(nvr.protocol || 'auto')}</span></strong>
                    </div>
                    <span class="text-xs font-mono ink-muted flex-shrink-0">${nvr.last_scan_latency_ms ? `${nvr.last_scan_latency_ms}ms` : ''}</span>
                </div>
            </div>

            <!-- Camera Health Summary Strip -->
            <div class="flex flex-wrap items-center justify-between gap-2 text-sm px-3.5 py-2.5 rounded-md ${offCnt > 0 || nvr.last_camera_error ? 'status-box-error' : 'surface-subtle'}">
                <div class="flex items-center gap-3 font-mono text-[13px]">
                    <span class="font-sans font-semibold ink-primary inline-flex items-center gap-1.5"><i class="ph ph-video-camera ink-brand text-base"></i>Tình trạng Camera</span>
                    <span class="ink-online font-bold">${onCnt} Online</span>
                    <span class="${offCnt > 0 ? 'ink-error font-bold' : 'ink-muted'}">${offCnt} Offline</span>
                    <span class="ink-muted">/ ${totalSlots} kênh</span>
                </div>
                <button type="button" onclick="closeNvrDetailModal(); openCameraMonitorForNvr(${nvr.id}, 'configured')" class="text-[13px] ink-brand hover:underline font-semibold inline-flex items-center gap-1">
                    <span>Xem ma trận 32 kênh</span>
                    <i class="ph ph-arrow-right text-sm"></i>
                </button>
            </div>
            ${nvr.last_camera_error ? `<div class="text-[13px] status-box-warning rounded-md px-3.5 py-2 flex items-center gap-2"><i class="ph ph-warning text-base flex-shrink-0"></i><span>${escapeHtml(nvr.last_camera_error)}</span></div>` : ''}

            <!-- Full HDD Local Store Panel -->
            ${hddContentHtml}
        `;
    }

    if (footerLeftEl) {
        footerLeftEl.innerHTML = isAdmin ? `
            <button type="button" onclick="triggerNvrPoll(${nvr.id}, this)" class="btn btn-secondary btn-sm" title="${checkStorageEnabled ? 'Quét lại camera & dung lượng ổ cứng trực tiếp' : 'Quét lại trạng thái camera trực tiếp'}">
                <i class="ph ph-arrows-clockwise text-base"></i><span>Quét ngay</span>
            </button>
            ${checkStorageEnabled ? `
                <button type="button" onclick="debugStorage(${nvr.id})" class="btn btn-secondary btn-sm" title="Chẩn đoán CGI ổ cứng">
                    <i class="ph ph-stethoscope text-base ink-brand"></i><span>Chẩn đoán HDD</span>
                </button>
            ` : ''}
        ` : '';
    }

    if (footerRightEl) {
        footerRightEl.innerHTML = `
            ${isAdmin ? `
                <button type="button" onclick="closeNvrDetailModal(); openNvrModal(${nvr.id})" class="btn btn-secondary btn-sm">
                    <i class="ph ph-pencil-simple text-base"></i><span>Chỉnh sửa</span>
                </button>
                <button type="button" data-nvr-id="${nvr.id}" data-nvr-name="${escapeHtml(nvr.name)}" onclick="deleteNvr(Number(this.dataset.nvrId), this.dataset.nvrName)" class="btn btn-danger btn-sm">
                    <i class="ph ph-trash text-base"></i><span>Xóa</span>
                </button>
            ` : ''}
            <button type="button" onclick="closeNvrDetailModal()" class="btn btn-primary btn-sm">Đóng</button>
        `;
    }
}

document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && NvrPageState.activeDetailNvrId) {
        closeNvrDetailModal();
    }
});

function toggleCollapse(id) {
    const el = document.getElementById(id);
    const icon = document.getElementById(`icon-${id}`);
    if (!el) return;
    if (el.classList.contains('hidden')) {
        el.classList.remove('hidden');
        if (icon) icon.classList.add('rotate-180');
    } else {
        el.classList.add('hidden');
        if (icon) icon.classList.remove('rotate-180');
    }
}

// Modal Handlers (Create / Edit NVR)
function openNvrModal(nvrId = null) {
    if (!hasRole([ROLES.SUPER_ADMIN, ROLES.ADMIN])) return;

    const modal = document.getElementById('modalNvr');
    const form = document.getElementById('formNvr');
    const title = document.getElementById('modalNvrTitle');

    form.reset();
    document.getElementById('nvrIdInput').value = '';

    const pwdInput = document.getElementById('nvrPasswordInput');
    pwdInput.type = 'password';
    const toggleIcon = document.getElementById('iconToggleNvrPwd');
    if (toggleIcon) toggleIcon.className = 'ph ph-eye text-sm';

    const diagBox = document.getElementById('nvrTestDiagnosticBox');
    if (diagBox) {
        diagBox.classList.add('hidden');
        diagBox.innerHTML = '';
    }

    if (nvrId) {
        const nvr = (NvrPageState.items || []).find(n => n.id === nvrId)
            || (AppState.nvrs || []).find(n => n.id === nvrId)
            || (typeof CamMonitorState !== 'undefined' && CamMonitorState.overview?.nvrs
                ? (() => {
                    const c = CamMonitorState.overview.nvrs.find(x => x.nvr_id === nvrId);
                    return c ? { id: c.nvr_id, name: c.name, ip: c.ip, port: c.port, scheme: c.scheme, protocol: c.protocol, model: c.model, total_channels: c.total_slots, username: 'admin', location: c.location } : null;
                })()
                : null);
        if (!nvr) return;

        title.textContent = `Chỉnh Sửa NVR: ${nvr.name}`;
        document.getElementById('nvrIdInput').value = nvr.id;
        document.getElementById('nvrNameInput').value = nvr.name;
        document.getElementById('nvrModelInput').value = nvr.model || '';
        document.getElementById('nvrSchemeInput').value = nvr.scheme || 'http';
        document.getElementById('nvrIpInput').value = nvr.ip;
        document.getElementById('nvrPortInput').value = nvr.port;
        document.getElementById('nvrProtocolInput').value = nvr.protocol || 'auto';
        document.getElementById('nvrTotalChannelsInput').value = nvr.total_channels || 32;
        document.getElementById('nvrUsernameInput').value = nvr.username || 'admin';
        pwdInput.value = '';
        pwdInput.placeholder = 'Giữ nguyên mật khẩu hiện tại nếu để trống';
        document.getElementById('nvrLocationInput').value = nvr.location || '';
        const checkStorageEl = document.getElementById('nvrCheckStorageInput');
        if (checkStorageEl) checkStorageEl.checked = nvr.check_storage !== false;
    } else {
        title.textContent = 'Thêm Thiết Bị NVR Mới';
        document.getElementById('nvrModelInput').value = '';
        document.getElementById('nvrSchemeInput').value = 'http';
        document.getElementById('nvrPortInput').value = '80';
        document.getElementById('nvrProtocolInput').value = 'auto';
        document.getElementById('nvrTotalChannelsInput').value = '32';
        document.getElementById('nvrUsernameInput').value = 'admin';
        pwdInput.placeholder = 'Nhập mật khẩu NVR';
        const checkStorageEl = document.getElementById('nvrCheckStorageInput');
        if (checkStorageEl) checkStorageEl.checked = true;
    }

    modal.classList.remove('hidden');
}

function closeNvrModal() {
    document.getElementById('modalNvr').classList.add('hidden');
}

function toggleNvrPasswordVisibility() {
    const input = document.getElementById('nvrPasswordInput');
    const icon = document.getElementById('iconToggleNvrPwd');
    if (!input) return;
    if (input.type === 'password') {
        input.type = 'text';
        if (icon) icon.className = 'ph ph-eye-slash text-sm text-amber-400';
    } else {
        input.type = 'password';
        if (icon) icon.className = 'ph ph-eye text-sm';
    }
}

async function testNvrConnectionFromModal() {
    const id = document.getElementById('nvrIdInput').value;
    const ip = document.getElementById('nvrIpInput').value.trim();
    const port = parseInt(document.getElementById('nvrPortInput').value, 10);
    const scheme = document.getElementById('nvrSchemeInput')?.value || 'http';
    const protocol = document.getElementById('nvrProtocolInput')?.value || 'auto';
    const totalChannels = parseInt(document.getElementById('nvrTotalChannelsInput')?.value || '32', 10);
    const username = document.getElementById('nvrUsernameInput').value.trim();
    const password = document.getElementById('nvrPasswordInput').value;

    if (!ip) {
        showToast('Vui lòng nhập địa chỉ IP/Hostname trước khi thử kết nối', 'warning');
        return;
    }
    if (!password && !id) {
        showToast('Vui lòng nhập mật khẩu để kiểm tra kết nối', 'warning');
        return;
    }

    const btn = document.getElementById('btnTestNvrConn');
    const origHtml = btn.innerHTML;
    btn.disabled = true;
    btn.innerHTML = '<i class="ph ph-spinner-gap animate-spin text-base"></i><span>Đang kiểm tra...</span>';

    const diagBox = document.getElementById('nvrTestDiagnosticBox');
    if (diagBox) {
        diagBox.className = 'rounded-lg p-3 text-xs border border-sky-500/30 bg-sky-950/20 text-sky-300 space-y-1';
        diagBox.innerHTML = '<i class="ph ph-spinner-gap animate-spin mr-1.5"></i>Đang kiểm tra kết nối Web RPC2 / CGI, trạng thái camera và ổ cứng...';
    }

    try {
        const payload = {
            ip,
            port: isNaN(port) ? 80 : port,
            scheme,
            protocol,
            total_channels: isNaN(totalChannels) ? 32 : totalChannels,
            username: username || 'admin',
        };
        if (password) {
            payload.password = password;
        }
        if (id) {
            payload.nvr_id = parseInt(id, 10);
        }

        const res = await apiRequest('/nvrs/test-connection', {
            method: 'POST',
            body: JSON.stringify(payload)
        });

        // Auto-fill detected model & redirected HTTPS scheme into the form!
        if (res.detected_model) {
            const modelEl = document.getElementById('nvrModelInput');
            if (modelEl && !modelEl.value.trim()) {
                modelEl.value = res.detected_model;
            }
        }
        if (res.used_scheme === 'https' && scheme === 'http') {
            const schemeEl = document.getElementById('nvrSchemeInput');
            if (schemeEl) schemeEl.value = 'https';
        }

        if (diagBox) {
            if (res.success) {
                const cs = res.camera_summary || {};
                const camLine = res.camera_ok
                    ? `<div class="ink-online"><i class="ph ph-video-camera mr-1.5"></i>Camera (${escapeHtml(res.used_protocol || 'OK')}, ${res.latency_ms || 0}ms): <strong>${cs.online || 0} Online</strong> · <strong class="${(cs.offline || 0) > 0 ? 'ink-error' : 'ink-secondary'}">${cs.offline || 0} Offline</strong> · ${(cs.empty || 0) + (cs.disabled || 0)} Trống/Tắt</div>`
                    : `<div class="ink-warning"><i class="ph ph-warning mr-1.5"></i>Camera: ${escapeHtml(res.camera_error || 'Chưa đọc được trạng thái camera')}</div>`;
                const hddLine = res.storage_ok
                    ? `<div class="ink-online"><i class="ph ph-hard-drive mr-1.5"></i>Ổ cứng: Đọc thành công (${res.hdd_count || 0} ổ đĩa)</div>`
                    : (res.storage_error
                        ? `<div class="ink-warning"><i class="ph ph-lock mr-1.5"></i>Ổ cứng: ${escapeHtml(res.storage_error)}</div>`
                        : `<div class="ink-secondary"><i class="ph ph-hard-drive mr-1.5"></i>Ổ cứng: Chưa phát hiện ổ đĩa</div>`);

                diagBox.className = 'rounded-md p-3.5 text-sm status-box-online space-y-1';
                diagBox.innerHTML = `
                    <div class="font-bold ink-online">
                        <i class="ph ph-check-circle mr-1.5"></i>Kết nối thành công${res.detected_model ? ` · Model: <span class="font-mono ink-primary">${escapeHtml(res.detected_model)}</span>` : ''}
                    </div>
                    ${camLine}
                    ${hddLine}
                `;
            } else {
                diagBox.className = 'rounded-md p-3.5 text-sm status-box-error space-y-1';
                diagBox.innerHTML = `
                    <div class="font-bold ink-error"><i class="ph ph-x-circle mr-1.5"></i>Kết nối thất bại</div>
                    <div>${escapeHtml(res.message)}</div>
                    <div class="text-left text-xs text-slate-400">Gợi ý: Kiểm tra IP/cổng Web (khác cổng TCP 37777), thử đổi HTTP/HTTPS hoặc bật nút Hiện mật khẩu để rà soát lại.</div>
                `;
            }
        }
    } catch (err) {
        if (diagBox) {
            diagBox.className = 'rounded-lg p-3 text-xs border border-rose-500/40 bg-rose-950/20 text-rose-300';
            diagBox.innerHTML = `<i class="ph ph-x-circle mr-1.5"></i>Lỗi kiểm tra kết nối: ${escapeHtml(err.message)}`;
        }
    } finally {
        btn.disabled = false;
        btn.innerHTML = origHtml;
    }
}

async function handleNvrFormSubmit(event) {
    event.preventDefault();
    const id = document.getElementById('nvrIdInput').value;
    const name = document.getElementById('nvrNameInput').value.trim();
    const model = document.getElementById('nvrModelInput')?.value.trim() || '';
    const scheme = document.getElementById('nvrSchemeInput')?.value || 'http';
    const ip = document.getElementById('nvrIpInput').value.trim();
    const port = parseInt(document.getElementById('nvrPortInput').value, 10);
    const protocol = document.getElementById('nvrProtocolInput')?.value || 'auto';
    const total_channels = parseInt(document.getElementById('nvrTotalChannelsInput')?.value || '32', 10) || 32;
    const username = document.getElementById('nvrUsernameInput').value.trim();
    const password = document.getElementById('nvrPasswordInput').value;
    const location = document.getElementById('nvrLocationInput').value.trim();
    const checkStorageEl = document.getElementById('nvrCheckStorageInput');
    const check_storage = checkStorageEl ? Boolean(checkStorageEl.checked) : true;

    const payload = { name, ip, port, scheme, protocol, total_channels, username, location, check_storage };
    if (model) {
        payload.model = model;
    }
    if (password) {
        payload.password = password;
    }

    const submitBtn = document.getElementById('btnSubmitNvr');
    submitBtn.disabled = true;
    submitBtn.innerHTML = '<i class="ph ph-spinner-gap animate-spin text-base"></i><span>Đang lưu &amp; đồng bộ...</span>';

    try {
        if (id) {
            await apiRequest(`/nvrs/${id}`, { method: 'PUT', body: JSON.stringify(payload) });
            showToast('Cập nhật NVR & đồng bộ camera thành công');
        } else {
            await apiRequest('/nvrs', { method: 'POST', body: JSON.stringify(payload) });
            showToast('Thêm NVR mới & quét trạng thái camera thành công');
        }

        closeNvrModal();
        AppState._nvrStorageGridIds = '';
        loadNvrsList(false);
        if (typeof loadDashboardData === 'function') {
            loadDashboardData(false);
        }
        if (typeof loadCameraMonitorOverview === 'function') {
            loadCameraMonitorOverview(false);
        }
    } catch (err) {
        Swal.fire({
            icon: 'error',
            title: 'Lỗi lưu NVR',
            text: err.message,
            background: '#111827',
            color: '#f8fafc',
        });
    } finally {
        submitBtn.disabled = false;
        submitBtn.innerHTML = '<span>Lưu &amp; Đồng Bộ Ngay</span>';
    }
}

async function toggleNvrCheckStorage(nvrId, enableStorage) {
    if (!hasRole([ROLES.SUPER_ADMIN, ROLES.ADMIN])) return;

    const btn = document.getElementById(`btnToggleStorage-${nvrId}`);
    const origHtml = btn ? btn.innerHTML : '';
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<i class="ph ph-spinner-gap animate-spin text-sm"></i><span>Đang lưu...</span>';
    }

    try {
        const updated = await apiRequest(`/nvrs/${nvrId}`, {
            method: 'PUT',
            body: JSON.stringify({ check_storage: Boolean(enableStorage) }),
        });
        const label = updated && updated.name ? updated.name : `NVR #${nvrId}`;
        showToast(
            enableStorage
                ? `Đã bật kiểm tra dung lượng ổ cứng cho ${label}`
                : `Đã tắt kiểm tra dung lượng cho ${label} (chỉ giám sát Camera)`,
            'success'
        );
        AppState._nvrStorageGridIds = '';
        await loadNvrsList(false);
        if (typeof loadDashboardData === 'function') {
            loadDashboardData(false);
        }
    } catch (err) {
        showToast(`Không thể cập nhật cấu hình kiểm tra dung lượng: ${err.message}`, 'error');
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = origHtml;
        }
    }
}

async function deleteNvr(nvrId, nvrName) {
    if (!hasRole([ROLES.SUPER_ADMIN, ROLES.ADMIN])) return;

    const confirm = await Swal.fire({
        title: 'Xác nhận xóa NVR?',
        html: `Bạn có chắc muốn xóa <b>${escapeHtml(nvrName)}</b> (#${nvrId})?<br><span class="text-xs text-rose-400">Toàn bộ lịch sử cảnh báo sẽ bị xóa vĩnh viễn.</span>`,
        icon: 'warning',
        showCancelButton: true,
        confirmButtonColor: '#ef4444',
        cancelButtonColor: '#334155',
        confirmButtonText: 'Đồng ý xóa',
        cancelButtonText: 'Hủy',
        background: '#111827',
        color: '#f8fafc',
    });

    if (!confirm.isConfirmed) return;

    try {
        await apiRequest(`/nvrs/${nvrId}`, { method: 'DELETE' });
        if (NvrPageState.activeDetailNvrId === nvrId) {
            closeNvrDetailModal();
        }
        showToast('Đã xóa NVR thành công');
        loadNvrsList();
    } catch (err) {
        Swal.fire({ icon: 'error', title: 'Lỗi xóa', text: err.message, background: '#111827', color: '#f8fafc' });
    }
}

async function triggerNvrPoll(nvrId, triggerBtn = null) {
    const btn = triggerBtn || document.getElementById(`btnPoll-${nvrId}`);
    const origHtml = btn ? btn.innerHTML : '';
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<i class="ph ph-spinner-gap animate-spin text-base"></i>';
    }

    try {
        const res = await apiRequest(`/nvrs/${nvrId}/poll?storage_only=false`, { method: 'POST' });
        if (res && res.storage_error) {
            await Swal.fire({
                icon: 'warning',
                title: 'Cảnh báo quyền đọc ổ cứng (HTTP 403)',
                html: `
                    <div class="text-left text-xs text-slate-200 space-y-2">
                        <p><b>${escapeHtml(res.nvr_name)}:</b> ${escapeHtml(res.message || res.storage_error)}</p>
                        <p class="text-slate-400">Đầu ghi từ chối trả dung lượng HDD cho tài khoản hiện tại. Vui lòng cấp quyền <b>Storage / HDD</b> hoặc đổi sang tài khoản <b>Admin</b> trong mục chỉnh sửa NVR.</p>
                    </div>
                `,
                background: '#111827',
                color: '#f8fafc',
                confirmButtonColor: '#f59e0b',
            });
        } else if (res && !res.is_online) {
            showToast(res.message || 'Đầu ghi đang offline', 'warning');
        } else {
            showToast(res.message || 'Đã cập nhật camera & dung lượng ổ cứng NVR thành công');
        }
        loadNvrsList(false);
        if (typeof loadCameraMonitorOverview === 'function') {
            loadCameraMonitorOverview(false);
        }
    } catch (err) {
        Swal.fire({ icon: 'error', title: 'Lỗi quét', text: err.message, background: '#111827', color: '#f8fafc' });
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = origHtml || '<i class="ph ph-arrows-clockwise text-base"></i><span>Quét</span>';
        }
    }
}

/**
 * Refresh HDD Storage Capacity Across All Configured NVRs
 */
async function refreshAllNvrsStorage(triggerBtn = null) {
    const buttons = [
        document.getElementById('btnDashRefreshAllNvrs'),
        document.getElementById('btnNvrsRefreshAll'),
    ].filter(Boolean);
    if (triggerBtn && !buttons.includes(triggerBtn)) {
        buttons.push(triggerBtn);
    }

    const origStates = buttons.map(b => ({ el: b, html: b.innerHTML }));
    buttons.forEach(b => {
        b.disabled = true;
        b.innerHTML = '<i class="ph ph-spinner-gap animate-spin text-base"></i><span>Đang tải ổ cứng...</span>';
    });

    try {
        const res = await apiRequest('/nvrs/poll-all-storage', 'POST');
        const msg = res.message || `Đã làm mới dung lượng ổ cứng ${res.online || 0}/${res.total_nvrs || 0} đầu ghi!`;
        const permDeniedCount = Number(res.permission_denied_count || 0);
        const hasIssue = (res.offline || 0) > 0 || (res.hdd_errors || 0) > 0 || permDeniedCount > 0;

        if (permDeniedCount > 0 && Array.isArray(res.permission_denied_nvrs)) {
            await Swal.fire({
                icon: 'warning',
                title: `Cảnh báo thiếu quyền đọc ổ cứng (${permDeniedCount} đầu ghi)`,
                html: `
                    <div class="text-left text-xs text-slate-200 space-y-2">
                        <p>Kết nối đọc được dung lượng: <b class="text-emerald-400">${res.storage_ok_count || 0}/${res.total_nvrs || 0}</b> đầu ghi.</p>
                        <div class="p-2.5 rounded-lg bg-amber-950/30 border border-amber-500/40 text-amber-200 space-y-1">
                            <p class="font-bold"><i class="ph ph-lock mr-1"></i>HTTP 403 (Thiếu quyền đọc ổ cứng):</p>
                            <ul class="list-disc pl-4 font-mono">
                                ${res.permission_denied_nvrs.map(name => `<li>${escapeHtml(name)}</li>`).join('')}
                            </ul>
                        </div>
                        <p class="text-slate-400">Vui lòng cấp quyền <b>Storage / HDD</b> cho user đang cấu hình trên các đầu ghi trên hoặc dùng tài khoản Admin.</p>
                    </div>
                `,
                background: '#111827',
                color: '#f8fafc',
                confirmButtonColor: '#f59e0b',
            });
        } else {
            showToast(msg, hasIssue ? 'warning' : 'success');
        }

        if (AppState.currentTab === 'dashboard' && typeof loadDashboardData === 'function') {
            await loadDashboardData(false);
        } else if (AppState.currentTab === 'nvrs') {
            await loadNvrsList(false);
        } else {
            await loadNvrsList(false);
        }
    } catch (err) {
        console.error('Bulk storage refresh failed:', err);
        showToast(`Lỗi làm mới đầu ghi: ${err.message}`, 'error');
    } finally {
        origStates.forEach(s => {
            s.el.disabled = false;
            s.el.innerHTML = s.html;
        });
    }
}

async function debugStorage(nvrId) {
    Swal.fire({
        title: 'Đang kiểm tra ổ cứng...',
        html: '<i class="ph ph-spinner-gap animate-spin text-3xl ink-brand my-3 block"></i><p class="text-sm ink-secondary">Đang truy vấn CGI Dahua...</p>',
        showConfirmButton: false,
        background: '#111827',
        color: '#f8fafc',
    });

    try {
        const res = await apiRequest(`/nvrs/${nvrId}/storage-debug`);
        const drivesCount = (res.final_parsed_drives || []).length;

        let drivesHtml = '<div class="space-y-3 my-3 text-left">';
        if (drivesCount > 0) {
            drivesHtml += `<p class="text-sm font-semibold ink-online mb-2"><i class="ph ph-check-circle mr-1.5"></i>Bảng thông số Dahua HDD Manager (${drivesCount} ổ đĩa):</p>`;
            res.final_parsed_drives.forEach((d, idx) => {
                const info = parseDahuaDrive(d, idx);
                drivesHtml += `
                    <div class="p-3 rounded-lg bg-slate-900 border border-slate-800 text-xs font-mono space-y-2">
                        <div class="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs font-mono items-center pb-2 border-b border-slate-800">
                            <div>
                                <span class="text-[10px] text-slate-500 block uppercase font-sans">Device Name</span>
                                <span class="text-amber-300 font-bold text-sm mt-0.5 block">${escapeHtml(info.devName)}</span>
                            </div>
                            <div>
                                <span class="text-[10px] text-slate-500 block uppercase font-sans">HDD Operation</span>
                                <span class="inline-block mt-0.5 px-2 py-0.5 rounded bg-slate-800 border border-slate-700 text-slate-300 text-xs">${escapeHtml(info.op)}</span>
                            </div>
                            <div>
                                <span class="text-[10px] text-slate-500 block uppercase font-sans">Status</span>
                                <span class="inline-block mt-0.5 px-2 py-0.5 rounded ${info.isErr ? 'bg-rose-500/20 text-rose-400' : 'bg-emerald-500/20 text-emerald-400'} font-bold text-xs">${escapeHtml(info.statusText)}</span>
                            </div>
                            <div>
                                <span class="text-[10px] text-slate-500 block uppercase font-sans">Free/Total Space</span>
                                <span class="text-sky-300 font-bold text-sm block mt-0.5">${escapeHtml(info.freeTotalSpace)}</span>
                            </div>
                        </div>
                        <div class="flex items-center justify-between text-[11px] text-slate-300 pt-1">
                            <span>Đã dùng: <strong class="text-sky-400">${info.usedG}G (${info.pctUsed}%)</strong></span>
                            <span>Trống: <strong class="text-emerald-400">${info.freeG}G</strong></span>
                        </div>
                    </div>
                `;
            });
        } else if (res.storage_error) {
            const probeLines = Object.entries(res.probes || {}).map(([ep, info]) => {
                const code = info.status_code || 'ERR';
                const shortEp = ep.replace('/cgi-bin/', '');
                return `<div class="flex items-center justify-between text-[11px] font-mono py-0.5 border-b border-slate-800/60">
                    <span class="text-slate-400 truncate pr-2">${escapeHtml(shortEp)}</span>
                    <span class="${code === 403 || code === 401 ? 'text-amber-400 font-bold' : 'text-slate-400'}">HTTP ${escapeHtml(String(code))}</span>
                </div>`;
            }).join('');

            drivesHtml += `
                <div class="p-3 rounded-lg bg-amber-950/30 border border-amber-500/40 text-amber-200 space-y-2">
                    <p class="text-sm font-bold flex items-center gap-1.5">
                        <i class="ph ph-lock text-base"></i>
                        <span>${escapeHtml(res.storage_error)}</span>
                    </p>
                    <p class="text-[11px] text-slate-300">Tài khoản đầu ghi không có quyền đọc endpoint lưu trữ (<code>Authority:check failure</code>). Hãy cấp quyền <b>Storage</b> hoặc dùng tài khoản Admin.</p>
                    <div class="pt-1">${probeLines}</div>
                </div>
            `;
        } else {
            drivesHtml += '<p class="text-xs text-amber-400 mb-1">Không tìm thấy ổ đĩa từ các endpoint CGI.</p>';
        }
        drivesHtml += '</div>';

        Swal.fire({
            title: `HDD Manager: ${escapeHtml(res.nvr_name)}`,
            html: drivesHtml,
            icon: drivesCount > 0 ? 'success' : (res.storage_error ? 'warning' : 'info'),
            confirmButtonText: 'Đóng',
            confirmButtonColor: '#2563eb',
            background: '#111827',
            color: '#f8fafc',
            width: '640px',
        });

        loadNvrsList(false);
    } catch (err) {
        Swal.fire({
            icon: 'error',
            title: 'Lỗi chẩn đoán',
            text: err.message,
            background: '#111827',
            color: '#f8fafc',
        });
    }
}

