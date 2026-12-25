/**
 * Enterprise NVR Operations — Dashboard & Unified Wallboard Module
 * High-readability Enterprise UI (Light-First + Dark Operations Mode)
 */

async function loadDashboardData(showLoading = true) {
    if (!hasRole([ROLES.SUPER_ADMIN, 'ADMIN', 'MANAGER'])) return;

    const refreshIcon = document.getElementById('btnRefreshIcon');
    if (refreshIcon && showLoading) refreshIcon.classList.add('animate-spin');

    try {
        const [stats, nvrsData] = await Promise.all([
            apiRequest('/dashboard/stats'),
            apiRequest('/nvrs?limit=100').catch(() => ({ items: [] })),
        ]);

        AppState.dashboardStats = stats;
        AppState.nvrs = nvrsData.items || [];

        const breakdownItems = stats.nvr_storage_breakdown || AppState.nvrs || [];

        // Fallback resilience: if backend process hasn't restarted yet (old /dashboard/stats without camera_channels),
        // seamlessly fetch /cameras/overview and merge live per-NVR camera statuses into breakdownItems.
        const hasPerNvrCameraPayload = breakdownItems.some(
            item => Array.isArray(item.camera_channels) && item.camera_channels.length > 0
        );
        if (breakdownItems.length > 0 && !hasPerNvrCameraPayload) {
            const camOverview = AppState._pendingCamOverview
                || await apiRequest('/cameras/overview').catch(() => null);
            AppState._pendingCamOverview = null;
            if (camOverview) {
                _mergeCameraOverviewIntoDashboard(stats, breakdownItems, camOverview);
            }
        } else {
            AppState._pendingCamOverview = null;
        }

        // 1. Master KPI Strip
        const elTotalNvrs = document.getElementById('kpiTotalNvrs');
        const elOnlineNvrs = document.getElementById('kpiOnlineNvrs');
        const elOfflineNvrs = document.getElementById('kpiOfflineNvrs');
        const elTotalCams = document.getElementById('kpiTotalCameras');
        const elOfflineCams = document.getElementById('kpiOfflineCameras');

        if (elTotalNvrs) elTotalNvrs.textContent = stats.total_nvrs;
        if (elOnlineNvrs) elOnlineNvrs.textContent = stats.online_nvrs;
        if (elOfflineNvrs) elOfflineNvrs.textContent = stats.offline_nvrs;
        if (elTotalCams) elTotalCams.textContent = stats.total_channels;
        if (elOfflineCams) {
            elOfflineCams.textContent = `${stats.offline_cameras} Kênh`;
            elOfflineCams.className = stats.offline_cameras > 0
                ? 'kpi-value ink-error'
                : 'kpi-value ink-online';
        }
        if (typeof updateSidebarOfflineCamBadge === 'function') {
            updateSidebarOfflineCamBadge(stats.offline_cameras);
        }

        // 2. Storage Aggregation (Dahua binary GiB — only NVRs with check_storage enabled)
        let totalBytes = 0;
        let usedBytes = 0;
        AppState.nvrs.forEach(nvr => {
            if (nvr.check_storage === false) return;
            if (Array.isArray(nvr.hdd_status)) {
                nvr.hdd_status.forEach(d => {
                    totalBytes += (Number(d.total_bytes) || 0);
                    usedBytes += (Number(d.used_bytes) || 0);
                });
            }
        });
        const freeBytes = Math.max(0, totalBytes - usedBytes);
        const totalG = (totalBytes / (1024 ** 3)).toFixed(2);
        const freeG = (freeBytes / (1024 ** 3)).toFixed(2);
        const pctUsed = totalBytes > 0 ? Math.min(100, Math.round((usedBytes / totalBytes) * 1000) / 10) : 0;

        const kpiStorageCapacityEl = document.getElementById('kpiStorageCapacity');
        const kpiStorageFreeEl = document.getElementById('kpiStorageFree');
        const kpiStorageBarEl = document.getElementById('kpiStorageBar');
        const kpiStorageBadgeEl = document.getElementById('kpiStorageBadge');

        const permDeniedNvrs = breakdownItems.filter(item => item.check_storage !== false && Boolean(item.storage_error));
        const cameraOnlyCount = breakdownItems.filter(item => item.check_storage === false).length;
        const storageMonitoredCount = breakdownItems.length - cameraOnlyCount;

        const kpiNvrGroupSplitEl = document.getElementById('kpiNvrGroupSplit');
        if (kpiNvrGroupSplitEl) {
            if (cameraOnlyCount > 0 && storageMonitoredCount > 0) {
                kpiNvrGroupSplitEl.textContent = `${storageMonitoredCount} Ổ cứng & Cam · ${cameraOnlyCount} Chỉ Camera`;
            } else if (cameraOnlyCount > 0) {
                kpiNvrGroupSplitEl.textContent = `${cameraOnlyCount} đầu ghi chỉ giám sát Camera`;
            } else {
                kpiNvrGroupSplitEl.textContent = 'Đầu ghi Dahua đang quản lý tập trung';
            }
        }

        if (kpiStorageCapacityEl) {
            kpiStorageCapacityEl.textContent = totalBytes > 0 ? `${totalG}G` : '--';
        }
        if (kpiStorageFreeEl) {
            kpiStorageFreeEl.textContent = totalBytes > 0
                ? (permDeniedNvrs.length > 0 ? `Trống: ${freeG}G (${permDeniedNvrs.length} ĐG 403)` : `Trống: ${freeG}G`)
                : (permDeniedNvrs.length > 0 ? `${permDeniedNvrs.length} ĐG thiếu quyền` : 'Trống: --');
        }
        if (kpiStorageBarEl) {
            kpiStorageBarEl.style.width = `${pctUsed}%`;
            kpiStorageBarEl.style.backgroundColor = pctUsed >= 90
                ? '#fb7185'
                : (pctUsed >= 80 ? '#fbbf24' : '#38bdf8');
        }
        if (kpiStorageBadgeEl) {
            if (stats.hdd_error_count > 0) {
                kpiStorageBadgeEl.className = 'badge badge-offline';
                kpiStorageBadgeEl.textContent = `${stats.hdd_error_count} Ổ LỖI`;
            } else if (permDeniedNvrs.length > 0) {
                kpiStorageBadgeEl.className = 'badge badge-warning';
                kpiStorageBadgeEl.textContent = `${permDeniedNvrs.length} ĐG HTTP 403`;
            } else {
                kpiStorageBadgeEl.className = 'badge badge-online';
                kpiStorageBadgeEl.textContent = 'Hoạt động tốt';
            }
        }

        // 3. Storage & Camera Header Counters + Wallboard Fault Ticker
        const storageCountEl = document.getElementById('storageBreakdownCount');
        const storageTotalSysEl = document.getElementById('storageBreakdownTotalSys');
        if (storageCountEl) {
            storageCountEl.textContent = cameraOnlyCount > 0
                ? `${breakdownItems.length} Đầu ghi (${storageMonitoredCount} HDD · ${cameraOnlyCount} Cam)`
                : `${breakdownItems.length} Đầu ghi`;
        }
        if (storageTotalSysEl) {
            storageTotalSysEl.textContent = totalBytes > 0 ? `${freeG}G / ${totalG}G` : '--';
        }
        renderWallboardCameraSummary(stats, breakdownItems);

        // 4. Render Per-NVR Unified Storage & Camera Cards
        renderDashboardNvrStorage(breakdownItems);

        // 5. Uptime
        const uptimeEl = document.getElementById('kpiUptime');
        if (uptimeEl) uptimeEl.textContent = `${stats.system_uptime_percentage}%`;

        // 5b. Vivid Fullscreen Wallboard Telemetry HUD
        renderWallboardTelemetryHud(stats, breakdownItems, {
            totalBytes,
            usedBytes,
            freeBytes,
            totalG,
            freeG,
            pctUsed,
            storageMonitoredCount,
            cameraOnlyCount,
            permDeniedCount: permDeniedNvrs.length,
        });

        // 6. Tables & Alerts
        renderRecentAlerts(stats.recent_alerts || []);
        loadDashboardOfflineCameraLogs();
        loadDashboardHourlyBurnRates();

        // 7. Update timestamps
        const timeStr = new Date().toLocaleTimeString('vi-VN', { hour12: false });
        const topbarClock = document.getElementById('topbarClock');
        if (topbarClock) topbarClock.textContent = timeStr;
        const wallboardClock = document.getElementById('wallboardClock');
        if (wallboardClock) wallboardClock.textContent = timeStr;
    } catch (err) {
        console.error('Failed to load dashboard data:', err);
    } finally {
        if (refreshIcon) refreshIcon.classList.remove('animate-spin');
    }
}

// Kept as safe no-op for any legacy callers (redundant overview donut charts were removed per design audit)
function renderDashboardCharts() {}

function renderRecentAlerts(alerts) {
    const tbody = document.getElementById('recentAlertsTableBody');
    if (!tbody) return;

    const alertsHash = JSON.stringify((alerts || []).slice(0, 5).map(a => `${a.id}-${a.is_resolved}`));
    if (AppState._lastAlertsHash === alertsHash) {
        return;
    }
    AppState._lastAlertsHash = alertsHash;

    if (!alerts || alerts.length === 0) {
        tbody.innerHTML = `
            <tr>
                <td colspan="5" class="table-state-cell">
                    <i class="ph ph-check-circle ink-online text-xl mr-2 align-middle"></i>
                    <span>Hệ thống hoạt động ổn định, không có cảnh báo mới.</span>
                </td>
            </tr>
        `;
        return;
    }

    tbody.innerHTML = alerts.slice(0, 5).map(a => {
        let badgeClass = 'badge-info';
        if (a.severity === 'CRITICAL') badgeClass = 'badge-offline';
        else if (a.severity === 'WARNING') badgeClass = 'badge-warning';

        return `
            <tr>
                <td class="font-mono text-[13px] ink-secondary whitespace-nowrap">${formatDate(a.created_at)}</td>
                <td class="font-semibold ink-primary whitespace-nowrap">${escapeHtml(a.nvr_name || 'Hệ thống')}</td>
                <td><span class="badge ${badgeClass}">${escapeHtml(a.severity)}</span></td>
                <td class="font-mono text-[13px] font-semibold ink-primary whitespace-nowrap">${escapeHtml(a.event_type)}</td>
                <td class="ink-secondary max-w-md truncate" title="${escapeHtml(a.message)}">${escapeHtml(a.message)}</td>
            </tr>
        `;
    }).join('');
}

const DashPagination = {
    storagePage: 1,
    storagePageSize: 12,
    camOnlyPage: 1,
    camOnlyPageSize: 16,
    fleetFilter: 'all', // 'all' | 'storage' | 'camera_only' | 'fault'
    fleetSearch: '',
    lastBreakdownItems: [],
    camLogsPage: 1,
    camLogsPageSize: 10,
    camLogsTotal: 0,
    camLogsTotalPages: 1,
    burnPage: 1,
    burnPageSize: 10,
    lastBurnRates: [],
};

function _pickBalancedCols(count, maxCols) {
    if (count <= 0) return 3;
    const cappedMax = Math.max(3, maxCols);
    if (count <= cappedMax) return Math.max(3, count);
    const rows = Math.ceil(count / cappedMax);
    return Math.max(3, Math.ceil(count / rows));
}

function _isDashNvrFaulty(item) {
    if (!item) return false;
    const st = (item.status || '').toUpperCase();
    if (st === 'OFFLINE' || st === 'ERROR') return true;
    if ((Number(item.cameras_offline) || 0) > 0 || (Number(item.cameras_warning) || 0) > 0) return true;
    if (item.check_storage !== false) {
        if (item.storage_error) return true;
        if (Array.isArray(item.drives) && item.drives.some(d => d && (d.permission_denied || d.is_error))) return true;
        const totB = Number(item.total_bytes) || 0;
        const usedB = Number(item.used_bytes) || 0;
        if (totB > 0) {
            const freePct = (Math.max(0, totB - usedB) / totB) * 100;
            if (freePct < 10) return true;
        }
        const hrs = Number(item.hours_remaining);
        if (Number.isFinite(hrs) && Number(item.burn_rate_gb_h) > 0 && hrs < 17) return true;
    }
    return false;
}

function _matchesDashFleetSearch(item, q) {
    if (!q) return true;
    const hay = `${item.nvr_name || item.name || ''} ${item.ip || ''}:${item.port || ''} ${item.location || ''}`.toLowerCase();
    return hay.includes(q);
}

function setDashboardFleetFilter(filterMode) {
    DashPagination.fleetFilter = filterMode || 'all';
    DashPagination.storagePage = 1;
    DashPagination.camOnlyPage = 1;
    renderDashboardNvrStorage(DashPagination.lastBreakdownItems || []);
}

function onDashboardFleetSearch(rawVal) {
    DashPagination.fleetSearch = String(rawVal || '').trim().toLowerCase();
    DashPagination.storagePage = 1;
    DashPagination.camOnlyPage = 1;
    const clearBtn = document.getElementById('btnClearDashFleetSearch');
    if (clearBtn) clearBtn.classList.toggle('hidden', !DashPagination.fleetSearch);
    renderDashboardNvrStorage(DashPagination.lastBreakdownItems || []);
}

function clearDashboardFleetSearch() {
    const inp = document.getElementById('dashFleetSearchInput');
    if (inp) inp.value = '';
    onDashboardFleetSearch('');
}

function _syncDashFleetFilterUI(allItems) {
    const storageCount = allItems.filter(i => i.check_storage !== false).length;
    const camOnlyCount = allItems.length - storageCount;
    const faultCount = allItems.filter(_isDashNvrFaulty).length;

    const setText = (id, v) => {
        const el = document.getElementById(id);
        if (el) el.textContent = String(v);
    };
    setText('dashFilterCountAll', allItems.length);
    setText('dashFilterCountStorage', storageCount);
    setText('dashFilterCountCamOnly', camOnlyCount);
    setText('dashFilterCountFault', faultCount);

    const faultCountEl = document.getElementById('dashFilterCountFault');
    if (faultCountEl) {
        if (faultCount > 0) {
            faultCountEl.style.backgroundColor = 'var(--status-error-bg)';
            faultCountEl.style.color = 'var(--status-error-ink)';
        } else {
            faultCountEl.style.backgroundColor = 'var(--bg-subtle)';
            faultCountEl.style.color = '';
        }
    }

    const active = DashPagination.fleetFilter || 'all';
    const map = [
        ['dashFilterBtnAll', 'all'],
        ['dashFilterBtnStorage', 'storage'],
        ['dashFilterBtnCamOnly', 'camera_only'],
        ['dashFilterBtnFault', 'fault'],
    ];
    map.forEach(([id, key]) => {
        const btn = document.getElementById(id);
        if (btn) btn.classList.toggle('active', active === key);
    });
}

function _buildStorageCardTemplate(item) {
    const nvrId = item.nvr_id || item.id;
    const nvrName = item.nvr_name || item.name || 'NVR';
    const ip = item.ip || '';
    const port = item.port || 80;
    const location = item.location || '';

    return `
        <article id="cardNvrStorage_${nvrId}" class="nvr-storage-card surface-panel p-3.5 flex flex-col justify-between gap-2.5">
            <!-- 1. Card Header: NVR Name, Status & Quick Camera Chip -->
            <div class="nvr-storage-card-header flex items-start justify-between gap-2 pb-2 border-b" style="border-color: var(--border-default);">
                <div class="min-w-0">
                    <div class="flex items-center gap-1.5 flex-wrap">
                        <span id="nvrColorDot_${nvrId}" class="w-2.5 h-2.5 rounded-full flex-shrink-0" style="background-color: #38bdf8;"></span>
                        <h3 class="font-display text-[15px] font-bold ink-primary truncate hover:underline cursor-pointer" onclick="exitStorageFullscreenIfActive(); switchTab('nvrs')">${escapeHtml(nvrName)}</h3>
                        <span id="nvrBadge_${nvrId}"></span>
                    </div>
                    <p class="text-xs ink-muted font-mono mt-0.5 truncate">${escapeHtml(ip)}:${port}${location ? ` · ${escapeHtml(location)}` : ''}</p>
                </div>
                <button type="button" id="nvrCamHeaderChip_${nvrId}"
                    onclick="exitStorageFullscreenIfActive(); openCameraMonitorForNvr(${nvrId}, 'configured')"
                    class="badge badge-neutral cursor-pointer flex-shrink-0 font-mono"
                    title="Mở ma trận camera chi tiết của đầu ghi này">
                    <i class="ph ph-video-camera text-xs"></i>
                    <span id="nvrCamHeaderChipText_${nvrId}">--/--</span>
                </button>
            </div>

            <!-- 2. Storage Cockpit Row (Side-by-Side Donut + Clean Telemetry) -->
            <div class="flex items-center gap-2.5" id="nvrChartWrapper_${nvrId}">
                <div class="nvr-storage-donut-wrap relative flex-shrink-0 flex items-center justify-center">
                    <canvas id="chartStorageNvr_${nvrId}"></canvas>
                    <div class="absolute inset-0 flex flex-col items-center justify-center pointer-events-none px-1 text-center">
                        <span id="nvrPctLabel_${nvrId}" class="text-[9.5px] ink-muted font-medium leading-none">Trống</span>
                        <span id="nvrPct_${nvrId}" class="text-[14px] font-bold ink-online font-mono leading-none mt-0.5">--%</span>
                        <span id="nvrCenterTime_${nvrId}" class="text-[10px] font-mono font-semibold ink-secondary mt-0.5 leading-none">--</span>
                    </div>
                </div>

                <div class="flex-1 min-w-0 space-y-1">
                    <div id="nvrFreeBox_${nvrId}" class="flex items-center justify-between gap-1.5 px-2 py-0.5 rounded text-xs status-box-online">
                        <span id="nvrFreeLabel_${nvrId}" class="font-medium truncate">Trống:</span>
                        <span class="font-mono whitespace-nowrap">
                            <strong id="nvrFree_${nvrId}" class="font-bold text-[12.5px]">--G</strong>
                            <span class="opacity-75 text-[10.5px]">/<span id="nvrTot_${nvrId}">--G</span></span>
                        </span>
                    </div>

                    <div class="grid grid-cols-2 gap-1.5">
                        <div class="surface-subtle px-2 py-0.5 flex flex-col justify-between min-w-0">
                            <span class="text-[10.5px] ink-muted truncate">Tiêu hao</span>
                            <span id="nvrBurnRate_${nvrId}" class="font-mono text-[11.5px] font-bold ink-primary truncate">-- GB/h</span>
                        </div>
                        <div id="nvrTimeBox_${nvrId}" class="status-box-online rounded-md px-2 py-0.5 flex flex-col justify-between min-w-0">
                            <span id="nvrTimeLabel_${nvrId}" class="text-[10.5px] font-medium truncate">Còn ghi</span>
                            <div id="nvrTimeRem_${nvrId}" class="font-mono text-[11.5px] font-bold leading-tight truncate">--</div>
                        </div>
                    </div>

                    <div id="nvrRunway_${nvrId}" class="text-[11px] font-medium px-2 py-0.5 rounded status-box-neutral flex items-center justify-between gap-1 truncate">
                        <span class="truncate">Đang tính ca trực...</span>
                    </div>
                </div>
            </div>

            <!-- 3. Camera Live Status Section (Summary + Micro 32-Ch LED Bar + Status Line) -->
            <div class="pt-1.5 border-t space-y-1.5" style="border-color: var(--border-default);">
                <div class="nvr-storage-cam-label-row flex items-center justify-between gap-2 text-xs">
                    <div class="flex items-center gap-1.5 min-w-0">
                        <i class="ph ph-video-camera ink-muted text-sm flex-shrink-0"></i>
                        <span class="font-semibold ink-primary whitespace-nowrap">Camera</span>
                        <span id="nvrCamStatText_${nvrId}" class="font-mono text-xs ink-secondary truncate">--</span>
                    </div>
                    <button type="button" onclick="exitStorageFullscreenIfActive(); openCameraMonitorForNvr(${nvrId}, 'configured')"
                        class="text-xs font-semibold ink-brand hover:underline whitespace-nowrap flex-shrink-0">
                        Ma trận &rarr;
                    </button>
                </div>

                <div id="nvrCamMatrix_${nvrId}" class="dash-cam-led-grid" aria-label="Ma trận kênh camera"></div>

                <div id="nvrCamFaults_${nvrId}" class="nvr-fault-strip text-xs px-2.5 py-1 rounded status-box-neutral flex items-center justify-between gap-1.5 min-h-[26px] overflow-hidden">
                    <span class="truncate">Đang đồng bộ kênh camera...</span>
                </div>
            </div>

            <!-- 4. Clean Card Footer (Normal View) -->
            <div class="nvr-storage-card-footer pt-1.5 border-t flex items-center justify-between gap-2 text-xs" style="border-color: var(--border-default);">
                <span class="ink-muted font-mono truncate">Đã dùng: <span id="nvrUsed_${nvrId}" class="ink-secondary">--G</span></span>
                <div class="flex items-center gap-3 flex-shrink-0">
                    <button type="button" onclick="exitStorageFullscreenIfActive(); openCameraMonitorForNvr(${nvrId}, 'configured')" class="ink-secondary hover:ink-primary hover:underline font-medium transition">
                        Camera
                    </button>
                    <button type="button" onclick="exitStorageFullscreenIfActive(); switchTab('nvrs')" class="ink-brand hover:underline font-semibold inline-flex items-center gap-0.5 transition">
                        <span>Ổ cứng</span>
                        <i class="ph ph-arrow-right text-xs"></i>
                    </button>
                </div>
            </div>
        </article>
    `;
}

function _buildCamOnlyCardTemplate(item) {
    const nvrId = item.nvr_id || item.id;
    const nvrName = item.nvr_name || item.name || 'NVR';
    const ip = item.ip || '';
    const port = item.port || 80;
    const location = item.location || '';

    return `
        <article id="cardNvrStorage_${nvrId}" class="nvr-camonly-card surface-panel p-3 flex flex-col justify-between gap-2">
            <!-- 1. Compact Header: Status Dot + Name + Camera Ratio Chip -->
            <div class="flex items-start justify-between gap-2">
                <div class="min-w-0">
                    <div class="flex items-center gap-1.5 min-w-0">
                        <span id="nvrColorDot_${nvrId}" class="w-2 h-2 rounded-full flex-shrink-0" style="background-color: var(--status-online);"></span>
                        <h4 class="font-display text-[14px] font-bold ink-primary truncate hover:underline cursor-pointer"
                            onclick="exitStorageFullscreenIfActive(); openCameraMonitorForNvr(${nvrId}, 'configured')"
                            title="${escapeHtml(nvrName)} (${escapeHtml(ip)}:${port})">${escapeHtml(nvrName)}</h4>
                        <span id="nvrBadge_${nvrId}"></span>
                    </div>
                    <p class="text-[11.5px] ink-muted font-mono truncate mt-0.5">${escapeHtml(ip)}:${port}${location ? ` · ${escapeHtml(location)}` : ''}</p>
                </div>
                <button type="button" id="nvrCamHeaderChip_${nvrId}"
                    onclick="exitStorageFullscreenIfActive(); openCameraMonitorForNvr(${nvrId}, 'configured')"
                    class="badge badge-neutral cursor-pointer flex-shrink-0 font-mono text-[11px] py-0.5 px-2"
                    title="Mở chi tiết ma trận camera của đầu ghi này">
                    <i class="ph ph-video-camera text-xs"></i>
                    <span id="nvrCamHeaderChipText_${nvrId}">--/--</span>
                </button>
            </div>

            <!-- 2. Thin Camera Health Progress Bar -->
            <div class="camonly-health-track" aria-hidden="true">
                <div id="nvrCamHealthBar_${nvrId}" class="camonly-health-fill" style="width: 0%; background-color: var(--status-online);"></div>
            </div>

            <!-- 3. Crisp 32-Ch Interactive LED Matrix -->
            <div id="nvrCamMatrix_${nvrId}" class="dash-cam-led-grid" aria-label="Ma trận kênh camera"></div>

            <!-- 4. Compact 1-Line Fault / Stable Strip -->
            <div id="nvrCamFaults_${nvrId}" class="nvr-fault-strip text-xs px-2 py-1 rounded status-box-neutral flex items-center justify-between gap-1.5 min-h-[24px] overflow-hidden">
                <span class="truncate">Đang đồng bộ kênh camera...</span>
            </div>

            <!-- 5. Compact Footer (Hidden in Fullscreen Wallboard) -->
            <div class="nvr-camonly-card-footer pt-1.5 border-t flex items-center justify-between gap-2 text-[11.5px]" style="border-color: var(--border-default);">
                <span id="nvrCamStatText_${nvrId}" class="font-mono ink-secondary truncate">--</span>
                <div class="flex items-center gap-2.5 flex-shrink-0">
                    <button type="button" onclick="exitStorageFullscreenIfActive(); openCameraMonitorForNvr(${nvrId}, 'configured')" class="ink-brand hover:underline font-semibold transition">
                        Ma trận &rarr;
                    </button>
                    <button type="button" onclick="exitStorageFullscreenIfActive(); switchTab('nvrs')" class="ink-muted hover:ink-primary hover:underline font-medium transition">
                        Cấu hình
                    </button>
                </div>
            </div>
        </article>
    `;
}

function _updateDashCardCameraSection(item) {
    const nvrId = item.nvr_id || item.id;
    const status = (item.status || 'OFFLINE').toUpperCase();
    const isNvrOffline = status === 'OFFLINE';
    const checkStorageEnabled = item.check_storage !== false;

    const camsOnline = Number(item.cameras_online) || 0;
    const camsOffline = Number(item.cameras_offline) || 0;
    const camsWarning = Number(item.cameras_warning) || 0;
    const camsConfigured = (item.cameras_configured !== undefined && item.cameras_configured !== null)
        ? Number(item.cameras_configured)
        : (camsOnline + camsOffline + camsWarning);
    const offlineList = Array.isArray(item.offline_camera_list) ? item.offline_camera_list : [];
    const channels = Array.isArray(item.camera_channels) ? item.camera_channels : [];

    const cardEl = document.getElementById(`cardNvrStorage_${nvrId}`);
    if (cardEl) {
        cardEl.classList.toggle('nvr-card-cam-fault', camsOffline > 0);
        if (!checkStorageEnabled) {
            cardEl.classList.toggle('nvr-card-offline', isNvrOffline);
        }
    }

    // Header Camera Ratio Chip
    const camHeaderChip = document.getElementById(`nvrCamHeaderChip_${nvrId}`);
    const camHeaderChipText = document.getElementById(`nvrCamHeaderChipText_${nvrId}`);
    if (camHeaderChip && camHeaderChipText) {
        if (isNvrOffline) {
            camHeaderChip.className = 'badge badge-offline cursor-pointer flex-shrink-0 font-mono text-[11px] py-0.5 px-2';
            camHeaderChipText.textContent = 'NVR Off';
            camHeaderChip.onclick = () => {
                exitStorageFullscreenIfActive();
                openCameraMonitorForNvr(nvrId, 'configured');
            };
        } else if (camsOffline > 0) {
            camHeaderChip.className = 'badge badge-offline cursor-pointer flex-shrink-0 font-mono text-[11px] py-0.5 px-2';
            camHeaderChipText.textContent = `${camsOnline}/${camsConfigured} · ${camsOffline} Off`;
            camHeaderChip.onclick = () => {
                exitStorageFullscreenIfActive();
                openCameraMonitorForNvr(nvrId, 'offline');
            };
        } else if (camsWarning > 0) {
            camHeaderChip.className = 'badge badge-warning cursor-pointer flex-shrink-0 font-mono text-[11px] py-0.5 px-2';
            camHeaderChipText.textContent = `${camsOnline}/${camsConfigured} · ${camsWarning} CB`;
            camHeaderChip.onclick = () => {
                exitStorageFullscreenIfActive();
                openCameraMonitorForNvr(nvrId, 'offline');
            };
        } else if (camsConfigured > 0) {
            camHeaderChip.className = checkStorageEnabled
                ? 'badge badge-info cursor-pointer flex-shrink-0 font-mono text-[11px] py-0.5 px-2'
                : 'badge badge-online cursor-pointer flex-shrink-0 font-mono text-[11px] py-0.5 px-2';
            camHeaderChipText.textContent = `${camsOnline}/${camsConfigured} On`;
            camHeaderChip.onclick = () => {
                exitStorageFullscreenIfActive();
                openCameraMonitorForNvr(nvrId, 'configured');
            };
        } else {
            camHeaderChip.className = 'badge badge-neutral cursor-pointer flex-shrink-0 font-mono text-[11px] py-0.5 px-2';
            camHeaderChipText.textContent = '0 Cam';
            camHeaderChip.onclick = () => {
                exitStorageFullscreenIfActive();
                openCameraMonitorForNvr(nvrId, 'configured');
            };
        }
    }

    // Camera-Only Health Progress Bar & Accent Dot
    if (!checkStorageEnabled) {
        const healthBarEl = document.getElementById(`nvrCamHealthBar_${nvrId}`);
        const colorDotEl = document.getElementById(`nvrColorDot_${nvrId}`);
        const onlinePct = camsConfigured > 0 ? Math.round((camsOnline / camsConfigured) * 100) : 0;
        const barColor = (isNvrOffline || camsOffline > 0)
            ? '#fb7185'
            : (camsWarning > 0 ? '#fbbf24' : (camsConfigured > 0 ? '#4ade80' : 'var(--border-medium)'));
        if (healthBarEl) {
            healthBarEl.style.width = isNvrOffline ? '100%' : `${camsConfigured > 0 ? Math.max(onlinePct, 6) : 0}%`;
            healthBarEl.style.backgroundColor = barColor;
        }
        if (colorDotEl) {
            colorDotEl.style.backgroundColor = barColor;
        }
    }

    const camStatText = document.getElementById(`nvrCamStatText_${nvrId}`);
    if (camStatText) {
        if (isNvrOffline) {
            camStatText.innerHTML = '<span class="ink-error font-semibold">Mất kết nối đầu ghi</span>';
        } else if (camsConfigured === 0) {
            camStatText.innerHTML = '<span class="ink-muted">Chưa có kênh</span>';
        } else if (camsOffline > 0) {
            camStatText.innerHTML = `<span class="ink-brand font-bold">${camsOnline}</span>/<span class="ink-primary">${camsConfigured}</span> <span class="ink-error font-bold">(${camsOffline} mất hình)</span>`;
        } else if (camsWarning > 0) {
            camStatText.innerHTML = `<span class="ink-brand font-bold">${camsOnline}</span>/<span class="ink-primary">${camsConfigured}</span> <span class="ink-warning font-bold">(${camsWarning} cảnh báo)</span>`;
        } else {
            camStatText.innerHTML = `<span class="${checkStorageEnabled ? 'ink-brand' : 'ink-online'} font-semibold">${camsOnline}/${camsConfigured} Online</span>`;
        }
    }

    // Micro 32-Ch LED Bar
    const matrixEl = document.getElementById(`nvrCamMatrix_${nvrId}`);
    if (matrixEl) {
        const chMap = {};
        const displayChannels = channels.length > 0
            ? channels
            : Array.from({ length: Number(item.cameras_total_slots) || 32 }, (_, idx) => ({
                ch: idx + 1,
                st: 'UNASSIGNED',
                name: `Kênh ${idx + 1}`,
                ip: '',
                model: '',
            }));

        const camSig = displayChannels.map(c => `${c.ch}:${c.st}:${c.name || ''}`).join('|');
        displayChannels.forEach(c => {
            chMap[c.ch] = { nvrId, ...c };
        });
        AppState._dashCamChannelMap[nvrId] = chMap;

        if (matrixEl.dataset.camSig !== camSig) {
            matrixEl.dataset.camSig = camSig;
            matrixEl.innerHTML = displayChannels.map(c => {
                const st = (c.st || 'UNASSIGNED').toUpperCase();
                const stLower = st.toLowerCase();
                const chPad = String(c.ch).padStart(2, '0');
                const stLabel = st === 'ONLINE'
                    ? 'Online (Bấm xem ảnh trực tiếp)'
                    : (st === 'OFFLINE'
                        ? 'MẤT TÍN HIỆU (Bấm kiểm tra)'
                        : (st === 'WARNING' ? 'Cảnh báo' : (st === 'DISABLED' ? 'Đã tắt' : 'Kênh trống')));
                const tip = `CH${chPad} · ${c.name || ('Kênh ' + c.ch)}${c.ip ? ' · ' + c.ip : ''} · ${stLabel}`;
                return `<button type="button" class="dash-cam-led st-${stLower}" title="${escapeHtml(tip)}" onclick="onDashCamLedClick(${nvrId}, ${c.ch})">${chPad}</button>`;
            }).join('');
        }
    }

    // Uniform 1-line fault / stable strip
    const faultsEl = document.getElementById(`nvrCamFaults_${nvrId}`);
    if (faultsEl) {
        if (isNvrOffline) {
            faultsEl.className = 'nvr-fault-strip status-box-error text-xs font-medium px-2.5 py-1 rounded flex items-center justify-between gap-1.5 min-h-[24px] overflow-hidden cursor-pointer';
            faultsEl.onclick = () => {
                exitStorageFullscreenIfActive();
                switchTab('nvrs');
            };
            faultsEl.innerHTML = '<span class="truncate"><i class="ph ph-plugs mr-1"></i>Đầu ghi không phản hồi mạng</span><span class="font-mono font-bold flex-shrink-0">OFFLINE</span>';
        } else if (offlineList.length > 0) {
            const isOnlyWarn = camsOffline === 0 && camsWarning > 0;
            faultsEl.className = `nvr-fault-strip ${isOnlyWarn ? 'status-box-warning' : 'status-box-error'} text-xs font-mono px-2 py-1 rounded flex items-center justify-between gap-1.5 min-h-[24px] overflow-hidden cursor-pointer`;
            faultsEl.onclick = () => {
                exitStorageFullscreenIfActive();
                openCameraMonitorForNvr(nvrId, 'offline');
            };

            const showCount = 3;
            const tags = offlineList.slice(0, showCount).map(c => {
                const chStr = `CH${String(c.channel_no).padStart(2, '0')}`;
                const nm = c.name && c.name.toLowerCase() !== `kênh ${c.channel_no}` && c.name.toLowerCase() !== chStr.toLowerCase()
                    ? ` ${c.name.length > 9 ? c.name.slice(0, 8) + '…' : c.name}`
                    : '';
                return `<span class="px-1.5 py-[1px] rounded font-semibold whitespace-nowrap" style="background-color: var(--bg-surface); border: 1px solid currentColor;">${chStr}${escapeHtml(nm)}</span>`;
            }).join('');
            const moreTag = offlineList.length > showCount
                ? `<span class="font-bold whitespace-nowrap">+${offlineList.length - showCount}</span>`
                : '';
            faultsEl.innerHTML = `<div class="flex items-center gap-1 min-w-0 overflow-hidden"><span class="status-dot ${isOnlyWarn ? 'warning' : 'offline'}"></span>${tags}${moreTag}</div>`;
        } else if (camsConfigured > 0) {
            faultsEl.className = 'nvr-fault-strip surface-subtle ink-secondary text-xs font-medium px-2.5 py-1 rounded flex items-center justify-between gap-1.5 min-h-[24px] overflow-hidden';
            faultsEl.onclick = null;
            const okInk = checkStorageEnabled ? 'ink-brand' : 'ink-online';
            faultsEl.innerHTML = `<span class="truncate"><i class="ph ph-check-circle ${okInk} mr-1"></i>Tất cả ${camsConfigured} camera ổn định</span><span class="font-mono font-semibold ${okInk} flex-shrink-0">100%</span>`;
        } else {
            faultsEl.className = 'nvr-fault-strip status-box-neutral text-xs px-2.5 py-1 rounded flex items-center justify-between gap-1.5 min-h-[24px] overflow-hidden';
            faultsEl.onclick = null;
            faultsEl.innerHTML = '<span class="truncate">Chưa đồng bộ camera · Bấm Quét Camera</span>';
        }
    }
}

function _updateZoneHeaderStats(zone, zoneItems) {
    const cnt = zoneItems.length;
    const onCams = zoneItems.reduce((s, i) => s + (Number(i.cameras_online) || 0), 0);
    const offCams = zoneItems.reduce((s, i) => s + (Number(i.cameras_offline) || 0), 0);
    const cfgCams = zoneItems.reduce((s, i) => s + (Number(i.cameras_configured) || 0), 0);

    if (zone === 'storage') {
        const cntEl = document.getElementById('dashZoneStorageCount');
        const camEl = document.getElementById('dashZoneStorageCamStat');
        const capEl = document.getElementById('dashZoneStorageCapStat');
        if (cntEl) cntEl.textContent = `${cnt} đầu ghi`;
        if (camEl) {
            camEl.className = offCams > 0 ? 'badge badge-offline font-mono text-xs' : 'badge badge-neutral font-mono text-xs';
            camEl.textContent = offCams > 0
                ? `${onCams}/${cfgCams} Cam · ${offCams} Off`
                : `${onCams}/${cfgCams} Cam Online`;
        }
        if (capEl) {
            let totB = 0;
            let usedB = 0;
            zoneItems.forEach(i => {
                totB += Number(i.total_bytes) || 0;
                usedB += Number(i.used_bytes) || 0;
            });
            const freeB = Math.max(0, totB - usedB);
            capEl.textContent = totB > 0
                ? `Trống ${(freeB / (1024 ** 3)).toFixed(0)}G / ${(totB / (1024 ** 3)).toFixed(0)}G`
                : '';
        }
    } else {
        const cntEl = document.getElementById('dashZoneCamOnlyCount');
        const camEl = document.getElementById('dashZoneCamOnlyCamStat');
        if (cntEl) cntEl.textContent = `${cnt} đầu ghi`;
        if (camEl) {
            camEl.className = offCams > 0 ? 'badge badge-offline font-mono text-xs' : 'badge badge-online font-mono text-xs';
            camEl.textContent = offCams > 0
                ? `${onCams}/${cfgCams} Cam · ${offCams} Off`
                : `${onCams}/${cfgCams} Cam Online`;
        }
    }
}

function _mergeCameraOverviewIntoDashboard(stats, breakdownItems, camOverview) {
    if (!camOverview || !Array.isArray(camOverview.nvrs)) return;
    const byNvrId = new Map();
    camOverview.nvrs.forEach(n => {
        byNvrId.set(Number(n.nvr_id), n);
    });

    breakdownItems.forEach(item => {
        const nvrId = Number(item.nvr_id || item.id);
        const camNvr = byNvrId.get(nvrId);
        if (!camNvr) return;

        const channels = Array.isArray(camNvr.channels) ? camNvr.channels : [];
        const totalSlots = Number(camNvr.total_slots) || Math.max(32, channels.length);
        const byCh = new Map();
        channels.forEach(c => byCh.set(Number(c.channel_no), c));

        const compactChannels = [];
        for (let chNo = 1; chNo <= totalSlots; chNo++) {
            const c = byCh.get(chNo);
            if (c) {
                compactChannels.push({
                    ch: chNo,
                    st: (c.status || 'UNASSIGNED').toUpperCase(),
                    name: c.name || `Kênh ${chNo}`,
                    ip: c.camera_ip || c.ip || '',
                    model: c.device_type || '',
                });
            } else {
                compactChannels.push({
                    ch: chNo,
                    st: 'UNASSIGNED',
                    name: `Kênh ${chNo}`,
                    ip: '',
                    model: '',
                });
            }
        }

        const offlineList = channels
            .filter(c => {
                const st = (c.status || '').toUpperCase();
                return st === 'OFFLINE' || st === 'WARNING';
            })
            .map(c => ({
                channel_no: c.channel_no,
                name: c.name || `CH${String(c.channel_no).padStart(2, '0')}`,
                status: (c.status || 'OFFLINE').toUpperCase(),
                ip: c.camera_ip || c.ip || '',
                device_type: c.device_type || '',
            }));

        item.cameras_online = Number(camNvr.online) || 0;
        item.cameras_offline = Number(camNvr.offline) || 0;
        item.cameras_warning = Number(camNvr.warning) || 0;
        item.cameras_configured = Number(camNvr.configured) || (item.cameras_online + item.cameras_offline + item.cameras_warning);
        item.cameras_total_slots = totalSlots;
        item.offline_camera_list = offlineList;
        item.camera_channels = compactChannels;
    });

    if (camOverview.totals) {
        stats.online_cameras = Number(camOverview.totals.online) || 0;
        stats.offline_cameras = Number(camOverview.totals.offline) || 0;
        stats.warning_cameras = Number(camOverview.totals.warning) || 0;
        if (Number(camOverview.totals.configured) > 0) {
            stats.total_channels = Number(camOverview.totals.configured);
        }
    }
}

// Soft enterprise palette for Synology / macOS-style Wallboard HDD segmented bar
const WB_HDD_SEG_PALETTE = [
    '#38bdf8', // Soft Sky
    '#818cf8', // Soft Indigo
    '#2dd4bf', // Soft Teal
    '#a78bfa', // Soft Violet
    '#fbbf24', // Soft Amber
    '#fb923c', // Soft Orange
    '#60a5fa', // Soft Blue
    '#f472b6', // Soft Rose Pink
    '#22d3ee', // Soft Cyan
    '#fb7185', // Soft Coral
];

function _formatCompactGiB(val) {
    const n = Number(val) || 0;
    if (n >= 1000) return `${Math.round(n)}G`;
    if (n >= 100) return `${n.toFixed(1).replace(/\.0$/, '')}G`;
    return `${n.toFixed(2).replace(/\.00$/, '')}G`;
}

function _focusWallboardNvrCard(nvrId) {
    if (!nvrId) return;
    const card = document.getElementById(`cardNvrStorage_${nvrId}`);
    if (!card) return;
    card.scrollIntoView({ behavior: 'smooth', block: 'center', inline: 'nearest' });
    card.classList.add('wb-card-highlight');
    if (card._wbHighlightTimer) clearTimeout(card._wbHighlightTimer);
    card._wbHighlightTimer = setTimeout(() => {
        card.classList.remove('wb-card-highlight');
    }, 1600);
}

function _bindWbHddSegmentInteractions(barEl, legendEl) {
    if (!barEl || barEl._wbHddBound) return;
    barEl._wbHddBound = true;

    const showReadout = (target) => {
        if (!legendEl || !target) return;
        const kind = target.dataset.segKind;
        if (kind === 'nvr') {
            const name = target.dataset.name || 'NVR';
            const usedG = target.dataset.usedG || '--';
            const totalG = target.dataset.totalG || '--';
            const nvrPct = target.dataset.nvrPct || '0';
            const sharePct = target.dataset.sharePct || '0';
            const freeG = target.dataset.freeG || '--';
            const color = target.dataset.color || '#38bdf8';
            legendEl.innerHTML = `
                <span class="inline-flex items-center gap-1.5 min-w-0 truncate">
                    <span class="wb-hdd-dot" style="background-color: ${escapeHtml(color)};"></span>
                    <strong class="ink-primary truncate">${escapeHtml(name)}</strong>
                    <span class="font-mono ink-secondary truncate">${escapeHtml(usedG)}/${escapeHtml(totalG)} (${escapeHtml(nvrPct)}%)</span>
                </span>
                <span class="font-mono ink-muted whitespace-nowrap flex-shrink-0">Trống ${escapeHtml(freeG)} · ${escapeHtml(sharePct)}%</span>
            `;
        } else if (kind === 'free') {
            const freeG = target.dataset.freeG || '--';
            const totalG = target.dataset.totalG || '--';
            const freePct = target.dataset.freePct || '0';
            legendEl.innerHTML = `
                <span class="inline-flex items-center gap-1.5 min-w-0 truncate">
                    <span class="wb-hdd-dot wb-hdd-dot-free"></span>
                    <strong class="ink-primary">Dung lượng còn trống</strong>
                    <span class="font-mono ink-secondary truncate">${escapeHtml(freeG)} / ${escapeHtml(totalG)}</span>
                </span>
                <span class="font-mono ink-brand font-semibold whitespace-nowrap flex-shrink-0">${escapeHtml(freePct)}% trống</span>
            `;
        }
    };

    const restoreDefault = () => {
        if (legendEl && legendEl._wbDefaultHtml !== undefined) {
            legendEl.innerHTML = legendEl._wbDefaultHtml;
        }
    };

    barEl.addEventListener('mouseover', (e) => {
        const seg = e.target.closest('[data-seg-kind]');
        if (seg) showReadout(seg);
    });
    barEl.addEventListener('mouseleave', restoreDefault);
    barEl.addEventListener('click', (e) => {
        const seg = e.target.closest('[data-nvr-id]');
        if (seg && seg.dataset.nvrId) {
            _focusWallboardNvrCard(Number(seg.dataset.nvrId));
        }
    });

    if (legendEl && !legendEl._wbLegendBound) {
        legendEl._wbLegendBound = true;
        legendEl.addEventListener('click', (e) => {
            const item = e.target.closest('[data-nvr-id]');
            if (item && item.dataset.nvrId) {
                _focusWallboardNvrCard(Number(item.dataset.nvrId));
            }
        });
    }
}

function _setSvgRingPct(el, pct, color) {
    if (!el) return;
    const circumference = 163.36; // 2 * PI * 26
    const clamped = Math.max(0, Math.min(100, Number(pct) || 0));
    el.style.strokeDashoffset = (circumference * (1 - clamped / 100)).toFixed(2);
    if (color) el.style.stroke = color;
}

function renderWallboardTelemetryHud(stats, breakdownItems, storageMeta) {
    const hud = document.getElementById('wallboardTelemetryHud');
    if (!hud || !stats) return;
    if (storageMeta) AppState._lastWallboardHudMeta = storageMeta;
    const effectiveMeta = storageMeta || AppState._lastWallboardHudMeta || {};

    const isDark = document.documentElement.classList.contains('dark');
    const items = Array.isArray(breakdownItems) ? breakdownItems : [];

    // 1. NVR Fleet Pod + Interactive Per-NVR Status Node Strip
    const totalNvrs = Number(stats.total_nvrs) || items.length;
    const onlineNvrs = Number(stats.online_nvrs) || 0;
    const warningNvrs = Number(stats.warning_nvrs) || 0;
    const offlineNvrs = Number(stats.offline_nvrs) || 0;
    const activeNvrs = Math.min(totalNvrs, onlineNvrs + warningNvrs);
    const nvrPct = totalNvrs > 0 ? Math.round((activeNvrs / totalNvrs) * 100) : 100;
    const nvrColor = offlineNvrs > 0 ? '#fb7185' : (warningNvrs > 0 ? '#fbbf24' : '#38bdf8');

    _setSvgRingPct(document.getElementById('wbHudNvrRing'), nvrPct, nvrColor);
    const nvrTotalEl = document.getElementById('wbHudNvrTotalVal');
    const nvrHeroEl = document.getElementById('wbHudNvrHeroVal');
    const nvrOnEl = document.getElementById('wbHudNvrOnline');
    const nvrOffEl = document.getElementById('wbHudNvrOffline');
    const nvrSplitEl = document.getElementById('wbHudNvrSplit');
    const nvrPod = document.getElementById('wbHudPodNvr');
    if (nvrTotalEl) nvrTotalEl.textContent = totalNvrs > 0 ? `${nvrPct}%` : '--%';
    if (nvrHeroEl) nvrHeroEl.textContent = String(totalNvrs);
    if (nvrOnEl) nvrOnEl.textContent = String(onlineNvrs);
    if (nvrOffEl) nvrOffEl.textContent = String(offlineNvrs);
    if (nvrSplitEl) {
        const sCnt = effectiveMeta.storageMonitoredCount !== undefined ? effectiveMeta.storageMonitoredCount : items.filter(i => i.check_storage !== false).length;
        const cCnt = effectiveMeta.cameraOnlyCount !== undefined ? effectiveMeta.cameraOnlyCount : items.filter(i => i.check_storage === false).length;
        nvrSplitEl.textContent = cCnt > 0
            ? `${sCnt} HDD · ${cCnt} Cam`
            : `${sCnt} HDD & Cam`;
    }
    if (nvrPod) {
        nvrPod.classList.remove('wb-hud-accent-brand', 'wb-hud-accent-warning', 'wb-hud-accent-error');
        nvrPod.classList.add(offlineNvrs > 0 ? 'wb-hud-accent-error' : (warningNvrs > 0 ? 'wb-hud-accent-warning' : 'wb-hud-accent-brand'));
    }

    const nodesEl = document.getElementById('wbHudNvrNodes');
    if (nodesEl) {
        if (!nodesEl._wbNodeClickBound) {
            nodesEl._wbNodeClickBound = true;
            nodesEl.addEventListener('click', (e) => {
                const node = e.target.closest('[data-nvr-id]');
                if (node && node.dataset.nvrId) {
                    _focusWallboardNvrCard(Number(node.dataset.nvrId));
                }
            });
        }
        nodesEl.innerHTML = items.map(nvr => {
            const nvrId = nvr.nvr_id || nvr.id;
            const st = (nvr.status || 'OFFLINE').toUpperCase();
            const isStorage = nvr.check_storage !== false;
            const hasCamFault = (Number(nvr.cameras_offline) || 0) > 0;
            let cls = isStorage ? 'st-hdd' : 'st-cam';
            if (st === 'OFFLINE' || st === 'ERROR' || hasCamFault) cls = 'st-off';
            else if (st === 'WARNING') cls = 'st-warn';
            const name = nvr.nvr_name || nvr.name || 'NVR';
            const camTxt = `${Number(nvr.cameras_online) || 0}/${Number(nvr.cameras_configured) || 0} Cam`;
            const roleTxt = isStorage ? 'Ổ cứng & Cam' : 'Chỉ Cam';
            return `<span class="wb-hud-node ${cls}" data-nvr-id="${nvrId}" title="${escapeHtml(`${name} (${roleTxt}) · ${st} · ${camTxt} — Bấm để nhảy tới đầu ghi`)}"></span>`;
        }).join('');
    }

    // 2. Camera Signal & Fault Radar Pod
    const totalCh = Number(stats.total_channels) || 0;
    const offCam = Number(stats.offline_cameras) || 0;
    const warnCam = Number(stats.warning_cameras) || 0;
    const onCam = (stats.online_cameras !== undefined && stats.online_cameras !== null)
        ? Number(stats.online_cameras)
        : Math.max(0, totalCh - offCam - warnCam);
    const camPct = totalCh > 0 ? Math.round((onCam / totalCh) * 1000) / 10 : 100;
    const camRingColor = offCam > 0 ? '#fb7185' : (warnCam > 0 ? '#fbbf24' : '#34d399');

    _setSvgRingPct(document.getElementById('wbHudCamRing'), camPct, camRingColor);
    const camRingPctEl = document.getElementById('wbHudCamRingPct');
    const camOffValEl = document.getElementById('wbHudCamOfflineVal');
    const camRatioEl = document.getElementById('wbHudCamOnlineRatio');
    const camPod = document.getElementById('wbHudPodCam');
    const camIcon = document.getElementById('wbHudCamIcon');
    const camIconWrap = document.getElementById('wbHudCamIconWrap');
    const camBarFill = document.getElementById('wbHudCamBarFill');
    const camFootNote = document.getElementById('wbHudCamFootNote');

    if (camRingPctEl) camRingPctEl.textContent = totalCh > 0 ? `${Math.round(camPct)}%` : '--%';
    if (camOffValEl) {
        camOffValEl.textContent = `${offCam} Kênh`;
        camOffValEl.className = `wb-hud-value ${offCam > 0 ? 'ink-error' : (warnCam > 0 ? 'ink-warning' : 'ink-online')}`;
    }
    if (camRatioEl) camRatioEl.textContent = `${onCam}/${totalCh}`;
    if (camIcon) {
        camIcon.className = offCam > 0
            ? 'ph ph-video-camera-slash text-xs'
            : 'ph ph-video-camera text-xs';
    }
    if (camIconWrap) {
        camIconWrap.className = `wb-hud-icon-pill ${offCam > 0 ? 'wb-icon-error' : (warnCam > 0 ? 'wb-icon-warning' : 'wb-icon-online')}`;
    }
    if (camBarFill) {
        camBarFill.style.width = `${totalCh > 0 ? camPct : 0}%`;
        camBarFill.style.backgroundColor = camRingColor;
    }
    if (camFootNote) {
        camFootNote.textContent = offCam > 0
            ? `Phát hiện ${offCam} kênh mất hình — Bấm thẻ để lọc ngay`
            : (warnCam > 0 ? `${warnCam} kênh đang cảnh báo tín hiệu` : 'Tín hiệu camera toàn hệ thống ổn định');
    }
    if (camPod) {
        camPod.classList.toggle('wb-hud-alert-active', offCam > 0);
        camPod.classList.remove('wb-hud-accent-online', 'wb-hud-accent-warning', 'wb-hud-accent-error');
        camPod.classList.add(offCam > 0 ? 'wb-hud-accent-error' : (warnCam > 0 ? 'wb-hud-accent-warning' : 'wb-hud-accent-online'));
    }

    // 3. Storage Infrastructure Pod (Synology / macOS-Style Segmented Usage Bar)
    const storageSegs = [];
    let segTotalBytes = 0;
    let segUsedBytes = 0;
    items.forEach((nvr) => {
        if (nvr.check_storage === false) return;
        let nvrTot = Number(nvr.total_bytes) || 0;
        let nvrUsed = Number(nvr.used_bytes) || 0;
        if (nvrTot === 0 && Array.isArray(nvr.drives)) {
            nvr.drives.forEach(d => {
                nvrTot += (Number(d.total_bytes) || 0);
                nvrUsed += (Number(d.used_bytes) || 0);
            });
        }
        if (nvrTot === 0 && Number(nvr.total_space_g) > 0) {
            nvrTot = Number(nvr.total_space_g) * (1024 ** 3);
            const nvrFreeFromG = Number(nvr.free_space_g) || 0;
            nvrUsed = Math.max(0, nvrTot - nvrFreeFromG * (1024 ** 3));
        }
        if (nvrTot > 0) {
            nvrUsed = Math.max(0, Math.min(nvrTot, nvrUsed));
            segTotalBytes += nvrTot;
            segUsedBytes += nvrUsed;
            storageSegs.push({
                nvrId: nvr.nvr_id || nvr.id,
                name: nvr.nvr_name || nvr.name || 'NVR',
                totalBytes: nvrTot,
                usedBytes: nvrUsed,
                freeBytes: Math.max(0, nvrTot - nvrUsed),
            });
        }
    });

    const totalBytes = segTotalBytes > 0 ? segTotalBytes : (Number(effectiveMeta.totalBytes) || 0);
    const usedBytes = segTotalBytes > 0 ? segUsedBytes : (Number(effectiveMeta.usedBytes) || 0);
    const freeBytes = Math.max(0, totalBytes - usedBytes);
    const totalGNum = totalBytes / (1024 ** 3);
    const usedGNum = usedBytes / (1024 ** 3);
    const freeGNum = freeBytes / (1024 ** 3);
    const totalGFull = totalGNum.toFixed(2);
    const usedGFull = usedGNum.toFixed(2);
    const freeGFull = freeGNum.toFixed(2);
    const pctUsed = totalBytes > 0 ? Math.min(100, Math.round((usedBytes / totalBytes) * 1000) / 10) : 0;
    const pctFree = totalBytes > 0 ? Math.max(0, Math.round((freeBytes / totalBytes) * 1000) / 10) : 0;
    const permDeniedCount = Number(effectiveMeta.permDeniedCount) || 0;
    const hddErrCount = Number(stats.hdd_error_count) || 0;

    const hddTheme = _getNvrChartTheme(pctFree, hddErrCount > 0 || (totalBytes === 0 && permDeniedCount > 0), isDark);
    const hddRingColor = hddErrCount > 0 ? '#fb7185' : hddTheme.ring;

    _setSvgRingPct(document.getElementById('wbHudHddRing'), totalBytes > 0 ? pctUsed : 0, hddRingColor);
    const hddGaugeEl = document.getElementById('wbHudHddGauge');
    const hddUsedPctEl = document.getElementById('wbHudHddUsedPct');
    const hddUsedValEl = document.getElementById('wbHudHddUsedVal');
    const hddTotalEl = document.getElementById('wbHudHddTotalVal');
    const hddFreeEl = document.getElementById('wbHudHddFreeVal');
    const hddSegmentsEl = document.getElementById('wbHudHddSegments');
    const hddLegendEl = document.getElementById('wbHudHddLegend');
    const hddBadgeEl = document.getElementById('wbHudHddBadge');
    const hddPod = document.getElementById('wbHudPodHdd');

    if (hddGaugeEl) {
        hddGaugeEl.title = totalBytes > 0
            ? `Đã sử dụng ${pctUsed}% (${usedGFull}G / ${totalGFull}G) · Còn trống ${pctFree}% (${freeGFull}G)`
            : 'Chưa có dữ liệu dung lượng ổ cứng';
    }
    if (hddUsedPctEl) {
        hddUsedPctEl.textContent = totalBytes > 0 ? `${Math.round(pctUsed)}%` : '--%';
        hddUsedPctEl.style.color = totalBytes > 0 ? hddTheme.ink : '';
    }
    if (hddUsedValEl) {
        hddUsedValEl.textContent = totalBytes > 0 ? _formatCompactGiB(usedGNum) : '--';
    }
    if (hddTotalEl) {
        hddTotalEl.textContent = totalBytes > 0 ? `/ ${_formatCompactGiB(totalGNum)}` : '/ --';
    }
    if (hddFreeEl) {
        hddFreeEl.textContent = totalBytes > 0
            ? `Trống ${_formatCompactGiB(freeGNum)}`
            : (permDeniedCount > 0 ? `${permDeniedCount} ĐG 403` : 'Trống: --');
        hddFreeEl.style.color = totalBytes > 0 ? hddTheme.ink : '';
    }

    if (hddSegmentsEl && hddLegendEl) {
        _bindWbHddSegmentInteractions(hddSegmentsEl, hddLegendEl);

        if (totalBytes <= 0) {
            hddSegmentsEl.innerHTML = '<span class="wb-hdd-seg-free" style="flex: 1 1 0%;"></span>';
            const emptyLegend = permDeniedCount > 0
                ? `<span class="ink-warning truncate">${permDeniedCount} đầu ghi thiếu quyền đọc ổ cứng (HTTP 403)</span>`
                : '<span class="ink-muted truncate">Chưa có dữ liệu dung lượng ổ cứng</span>';
            hddLegendEl._wbDefaultHtml = emptyLegend;
            hddLegendEl.innerHTML = emptyLegend;
        } else {
            // Sort highest storage consumers first (Synology / macOS convention)
            const activeSegs = storageSegs
                .filter(s => s.usedBytes > 0)
                .sort((a, b) => b.usedBytes - a.usedBytes)
                .map((s, idx) => {
                    const color = WB_HDD_SEG_PALETTE[idx % WB_HDD_SEG_PALETTE.length];
                    const nvrUsedG = s.usedBytes / (1024 ** 3);
                    const nvrTotG = s.totalBytes / (1024 ** 3);
                    const nvrFreeG = s.freeBytes / (1024 ** 3);
                    const nvrPct = s.totalBytes > 0 ? Math.round((s.usedBytes / s.totalBytes) * 1000) / 10 : 0;
                    const sharePct = Math.round((s.usedBytes / totalBytes) * 1000) / 10;
                    return {
                        ...s,
                        color,
                        nvrPct,
                        sharePct,
                        usedCompact: _formatCompactGiB(nvrUsedG),
                        totalCompact: _formatCompactGiB(nvrTotG),
                        freeCompact: _formatCompactGiB(nvrFreeG),
                        usedFull: nvrUsedG.toFixed(1),
                        totalFull: nvrTotG.toFixed(1),
                        freeFull: nvrFreeG.toFixed(1),
                    };
                });

            const segHtmlParts = activeSegs.map((s) => {
                const weight = Math.max(1, Math.round((s.usedBytes / totalBytes) * 10000));
                const tip = `${s.name}: Đã dùng ${s.usedFull}G / ${s.totalFull}G (${s.nvrPct}%) · Chiếm ${s.sharePct}% hệ thống · Trống ${s.freeFull}G — Bấm để xem đầu ghi`;
                return `<span class="wb-hdd-seg" style="flex: ${weight} 1 0%; background-color: ${s.color};" data-seg-kind="nvr" data-nvr-id="${s.nvrId}" data-name="${escapeHtml(s.name)}" data-used-g="${escapeHtml(s.usedCompact)}" data-total-g="${escapeHtml(s.totalCompact)}" data-free-g="${escapeHtml(s.freeCompact)}" data-nvr-pct="${s.nvrPct}" data-share-pct="${s.sharePct}" data-color="${s.color}" title="${escapeHtml(tip)}"></span>`;
            });

            if (freeBytes > 0) {
                const freeWeight = Math.max(1, Math.round((freeBytes / totalBytes) * 10000));
                const freeTip = `Dung lượng còn trống: ${freeGFull}G / ${totalGFull}G (${pctFree}%)`;
                segHtmlParts.push(
                    `<span class="wb-hdd-seg-free" style="flex: ${freeWeight} 1 0%;" data-seg-kind="free" data-free-g="${escapeHtml(_formatCompactGiB(freeGNum))}" data-total-g="${escapeHtml(_formatCompactGiB(totalGNum))}" data-free-pct="${pctFree}" title="${escapeHtml(freeTip)}"></span>`
                );
            }
            hddSegmentsEl.innerHTML = segHtmlParts.join('');

            // Build concise matching micro-legend (top 3 consumers + remaining count + Free %)
            let defaultLegendHtml = '';
            if (activeSegs.length === 0) {
                defaultLegendHtml = `
                    <span class="inline-flex items-center gap-1.5 ink-muted">
                        <span class="wb-hdd-dot wb-hdd-dot-free"></span>
                        <span>Toàn bộ dung lượng còn trống</span>
                    </span>
                    <span class="font-mono ink-brand font-semibold whitespace-nowrap">100% trống</span>
                `;
            } else {
                const maxShow = 3;
                const shown = activeSegs.slice(0, maxShow);
                const extra = activeSegs.length - shown.length;
                const itemsHtml = shown.map((s) => {
                    const shortName = s.name.length > 9 ? `${s.name.slice(0, 8)}…` : s.name;
                    return `<span class="wb-hdd-legend-item" data-nvr-id="${s.nvrId}" title="${escapeHtml(`${s.name}: Đã dùng ${s.usedFull}G (${s.nvrPct}%) — Bấm để xem đầu ghi`)}"><span class="wb-hdd-dot" style="background-color: ${s.color};"></span><span class="truncate">${escapeHtml(shortName)}</span><span class="font-mono opacity-80">${Math.round(s.nvrPct)}%</span></span>`;
                }).join('');
                const extraHtml = extra > 0 ? `<span class="font-mono ink-muted">+${extra}</span>` : '';
                defaultLegendHtml = `
                    <span class="wb-hdd-legend-list">${itemsHtml}${extraHtml}</span>
                    <span class="inline-flex items-center gap-1 font-mono ink-muted whitespace-nowrap flex-shrink-0">
                        <span class="wb-hdd-dot wb-hdd-dot-free"></span>
                        <span>Trống ${Math.round(pctFree)}%</span>
                    </span>
                `;
            }
            hddLegendEl._wbDefaultHtml = defaultLegendHtml;
            hddLegendEl.innerHTML = defaultLegendHtml;
        }
    }

    if (hddBadgeEl) {
        if (hddErrCount > 0) {
            hddBadgeEl.className = 'badge badge-offline text-[10.5px] py-0 px-1.5';
            hddBadgeEl.textContent = `${hddErrCount} Ổ LỖI`;
        } else if (permDeniedCount > 0) {
            hddBadgeEl.className = 'badge badge-warning text-[10.5px] py-0 px-1.5';
            hddBadgeEl.textContent = `${permDeniedCount} ĐG 403`;
        } else {
            hddBadgeEl.className = 'badge badge-online text-[10.5px] py-0 px-1.5';
            hddBadgeEl.textContent = 'Hoạt động tốt';
        }
    }
    if (hddPod) {
        hddPod.classList.remove('wb-hud-accent-sky', 'wb-hud-accent-warning', 'wb-hud-accent-error');
        hddPod.classList.add(hddErrCount > 0 ? 'wb-hud-accent-error' : (permDeniedCount > 0 || pctFree < 20 ? 'wb-hud-accent-warning' : 'wb-hud-accent-sky'));
    }

    // 4. System Availability Pod (Calm, steady)
    const uptimeVal = Number(stats.system_uptime_percentage);
    const uptimePct = Number.isFinite(uptimeVal) ? uptimeVal : 100;
    const uptimeColor = uptimePct >= 95 ? '#34d399' : (uptimePct >= 80 ? '#fbbf24' : '#fb7185');
    const uptimeInk = uptimePct >= 95 ? 'ink-online' : (uptimePct >= 80 ? 'ink-warning' : 'ink-error');

    _setSvgRingPct(document.getElementById('wbHudUptimeRing'), uptimePct, uptimeColor);
    const upValEl = document.getElementById('wbHudUptimeVal');
    const upStateEl = document.getElementById('wbHudUptimeState');
    const upHeartEl = document.getElementById('wbHudHeartIcon');
    const upIconWrap = document.getElementById('wbHudUptimeIconWrap');
    const upBarFill = document.getElementById('wbHudUptimeBarFill');
    const upPod = document.getElementById('wbHudPodUptime');

    if (upValEl) {
        upValEl.textContent = `${uptimePct}%`;
        upValEl.className = `wb-hud-value ${uptimeInk}`;
    }
    if (upStateEl) {
        upStateEl.textContent = uptimePct >= 95 ? 'Ổn định 24/7' : (uptimePct >= 80 ? 'Cần theo dõi' : 'Gián đoạn');
        upStateEl.className = `badge text-[10.5px] py-0 px-1.5 ${uptimePct >= 95 ? 'badge-online' : (uptimePct >= 80 ? 'badge-warning' : 'badge-offline')}`;
    }
    if (upHeartEl) upHeartEl.className = `ph ph-shield-check text-2xl ${uptimeInk}`;
    if (upIconWrap) {
        upIconWrap.className = `wb-hud-icon-pill ${uptimePct >= 95 ? 'wb-icon-online' : (uptimePct >= 80 ? 'wb-icon-warning' : 'wb-icon-error')}`;
    }
    if (upBarFill) {
        upBarFill.style.width = `${Math.max(0, Math.min(100, uptimePct))}%`;
        upBarFill.style.backgroundColor = uptimeColor;
    }
    if (upPod) {
        upPod.classList.remove('wb-hud-accent-online', 'wb-hud-accent-warning', 'wb-hud-accent-error');
        upPod.classList.add(uptimePct >= 95 ? 'wb-hud-accent-online' : (uptimePct >= 80 ? 'wb-hud-accent-warning' : 'wb-hud-accent-error'));
    }
}

function renderWallboardCameraSummary(stats, breakdownItems) {
    const pill = document.getElementById('wallboardCamSummaryPill');
    const pillText = document.getElementById('wallboardCamSummaryText');
    const totalCh = Number(stats.total_channels) || 0;
    const offCam = Number(stats.offline_cameras) || 0;
    const warnCam = Number(stats.warning_cameras) || 0;
    const onCam = (stats.online_cameras !== undefined && stats.online_cameras !== null)
        ? Number(stats.online_cameras)
        : Math.max(0, totalCh - offCam - warnCam);

    if (pill && pillText) {
        if (offCam > 0) {
            pill.className = 'badge badge-offline cursor-pointer hover:opacity-90 transition';
            pillText.textContent = `${onCam}/${totalCh} Online · ${offCam} Mất hình`;
            pill.onclick = () => {
                exitStorageFullscreenIfActive();
                openCameraMonitorForNvr(null, 'offline');
            };
        } else if (warnCam > 0) {
            pill.className = 'badge badge-warning cursor-pointer hover:opacity-90 transition';
            pillText.textContent = `${onCam}/${totalCh} Online · ${warnCam} Cảnh báo`;
            pill.onclick = () => {
                exitStorageFullscreenIfActive();
                openCameraMonitorForNvr(null, 'offline');
            };
        } else if (totalCh > 0) {
            pill.className = 'badge badge-info cursor-pointer hover:opacity-90 transition';
            pillText.textContent = `${onCam}/${totalCh} Camera Online (100%)`;
            pill.onclick = () => {
                exitStorageFullscreenIfActive();
                openCameraMonitorForNvr(null, 'configured');
            };
        } else {
            pill.className = 'badge badge-neutral cursor-pointer hover:opacity-90 transition';
            pillText.textContent = 'Chưa quét Camera';
            pill.onclick = () => {
                exitStorageFullscreenIfActive();
                openCameraMonitorForNvr(null, 'configured');
            };
        }
    }

    // Live Offline / Warning Camera Fault Ticker
    const ticker = document.getElementById('wallboardOfflineTicker');
    const tickerLabel = document.getElementById('wallboardOfflineTickerLabel');
    const tickerItems = document.getElementById('wallboardOfflineTickerItems');
    if (!ticker || !tickerItems) return;

    const allFaults = [];
    (breakdownItems || []).forEach(nvr => {
        const nvrId = nvr.nvr_id || nvr.id;
        const nvrName = nvr.nvr_name || nvr.name || 'NVR';
        const list = Array.isArray(nvr.offline_camera_list) ? nvr.offline_camera_list : [];
        list.forEach(c => {
            allFaults.push({
                nvrId,
                nvrName,
                ch: c.channel_no,
                name: c.name || `CH${String(c.channel_no).padStart(2, '0')}`,
                status: (c.status || 'OFFLINE').toUpperCase(),
            });
        });
    });

    if (allFaults.length === 0) {
        ticker.classList.add('hidden');
        tickerItems.innerHTML = '';
        return;
    }

    ticker.classList.remove('hidden');
    if (tickerLabel) {
        tickerLabel.textContent = `${allFaults.length} Camera sự cố:`;
    }

    const maxChips = 18;
    const visibleFaults = allFaults.slice(0, maxChips);
    const chipsHtml = visibleFaults.map(f => {
        const chStr = `CH${String(f.ch).padStart(2, '0')}`;
        const isWarn = f.status === 'WARNING';
        const badgeCls = isWarn ? 'badge badge-warning' : 'badge badge-offline';
        const shortName = f.name && f.name.toLowerCase() !== `kênh ${f.ch}` && f.name.toLowerCase() !== chStr.toLowerCase()
            ? ` · ${f.name}`
            : '';
        return `
            <button type="button"
                onclick="exitStorageFullscreenIfActive(); openCameraMonitorForNvr(${f.nvrId}, 'offline')"
                class="${badgeCls} cursor-pointer flex-shrink-0 font-mono text-xs"
                title="${escapeHtml(f.nvrName)} · ${chStr} (${escapeHtml(f.name)})">
                <strong>${escapeHtml(f.nvrName)}</strong>
                <span>${chStr}${escapeHtml(shortName.length > 18 ? shortName.slice(0, 17) + '…' : shortName)}</span>
            </button>
        `;
    }).join('');

    const extraHtml = allFaults.length > maxChips
        ? `<span class="badge badge-offline font-mono flex-shrink-0">+${allFaults.length - maxChips} kênh khác</span>`
        : '';

    tickerItems.innerHTML = chipsHtml + extraHtml;
}

function onDashCamLedClick(nvrId, channelNo) {
    const cam = AppState._dashCamChannelMap && AppState._dashCamChannelMap[nvrId]
        ? AppState._dashCamChannelMap[nvrId][channelNo]
        : null;
    if (!cam) return;
    const st = (cam.st || 'UNASSIGNED').toUpperCase();
    if (st === 'UNASSIGNED' || st === 'DISABLED') return;

    if (st === 'ONLINE' && typeof openSnapshotModal === 'function') {
        openSnapshotModal(nvrId, cam.ch, cam.name || `Kênh ${cam.ch}`, cam.ip || '', cam.model || '');
        return;
    }

    if (typeof exitStorageFullscreenIfActive === 'function') {
        exitStorageFullscreenIfActive();
    }
    if (typeof openCameraMonitorForNvr === 'function') {
        openCameraMonitorForNvr(nvrId, 'offline');
    }
}

async function refreshDashboardCameras(triggerBtn = null) {
    if (AppState._isScanningDashCameras) return;
    AppState._isScanningDashCameras = true;

    const btn = triggerBtn || document.getElementById('btnDashScanCameras');
    const icon = document.getElementById('iconDashScanCameras');
    const label = document.getElementById('labelDashScanCameras');
    if (btn) btn.disabled = true;
    if (icon) icon.className = 'ph ph-spinner-gap animate-spin text-base ink-brand';
    if (label) label.textContent = 'Đang quét...';

    try {
        const res = await apiRequest('/cameras/scan-all?refresh_meta=false', { method: 'POST' });
        AppState._pendingCamOverview = res || null;
        await loadDashboardData(false);
        const totals = (res && res.totals) || {};
        if (typeof showToast === 'function') {
            const off = Number(totals.offline) || 0;
            const on = Number(totals.online) || 0;
            showToast(
                off > 0
                    ? `Quét camera xong: ${on} Online, ${off} Mất tín hiệu!`
                    : `Quét camera xong: ${on} camera đang hoạt động ổn định.`,
                off > 0 ? 'warning' : 'success'
            );
        }
    } catch (err) {
        console.error('Dashboard camera scan failed:', err);
        if (typeof showToast === 'function') {
            showToast(`Quét camera thất bại: ${err.message}`, 'error');
        }
    } finally {
        AppState._isScanningDashCameras = false;
        if (btn) btn.disabled = false;
        if (icon) icon.className = 'ph ph-video-camera text-base ink-online';
        if (label) label.textContent = 'Quét Camera';
    }
}

// Percentage-Based Storage Color Rule (5 Clear Tiers: Cool Luminous -> Warm Alert)
// >=70% Abundant (Soft Sky) | 40-69.9% Healthy (Soft Indigo) | 20-39.9% Watch (Soft Gold)
// 10-19.9% Low (Soft Orange) | <10% Critical (Soft Coral Rose)
const DASH_STORAGE_TIERS = {
    abundant: {
        label: 'Rất dư',
        ring: '#38bdf8', hover: '#0ea5e9',
        trackLight: '#e0f2fe', trackDark: 'rgba(56, 189, 248, 0.16)',
        inkLight: '#0284c7', inkDark: '#7dd3fc',
        boxBgLight: '#f0f9ff', boxBorderLight: '#bae6fd',
        boxBgDark: 'rgba(56, 189, 248, 0.11)', boxBorderDark: 'rgba(56, 189, 248, 0.28)',
    },
    healthy: {
        label: 'Ổn định',
        ring: '#818cf8', hover: '#6366f1',
        trackLight: '#e0e7ff', trackDark: 'rgba(129, 140, 248, 0.16)',
        inkLight: '#4f46e5', inkDark: '#a5b4fc',
        boxBgLight: '#eef2ff', boxBorderLight: '#c7d2fe',
        boxBgDark: 'rgba(129, 140, 248, 0.11)', boxBorderDark: 'rgba(129, 140, 248, 0.28)',
    },
    watch: {
        label: 'Lưu ý',
        ring: '#facc15', hover: '#eab308',
        trackLight: '#fef9c3', trackDark: 'rgba(250, 204, 21, 0.16)',
        inkLight: '#a16207', inkDark: '#fde047',
        boxBgLight: '#fefce8', boxBorderLight: '#fef08a',
        boxBgDark: 'rgba(250, 204, 21, 0.11)', boxBorderDark: 'rgba(250, 204, 21, 0.30)',
    },
    low: {
        label: 'Sắp đầy',
        ring: '#fb923c', hover: '#f97316',
        trackLight: '#ffedd5', trackDark: 'rgba(251, 146, 60, 0.17)',
        inkLight: '#c2410c', inkDark: '#fdba74',
        boxBgLight: '#fff7ed', boxBorderLight: '#fed7aa',
        boxBgDark: 'rgba(251, 146, 60, 0.13)', boxBorderDark: 'rgba(251, 146, 60, 0.34)',
    },
    critical: {
        label: 'Nguy cấp',
        ring: '#fb7185', hover: '#f43f5e',
        trackLight: '#ffe4e6', trackDark: 'rgba(251, 113, 133, 0.18)',
        inkLight: '#be123c', inkDark: '#fda4af',
        boxBgLight: '#fff1f2', boxBorderLight: '#fecdd3',
        boxBgDark: 'rgba(251, 113, 133, 0.15)', boxBorderDark: 'rgba(251, 113, 133, 0.36)',
    },
};

function _getNvrChartTheme(freePct, storageErr, isDark) {
    let p;
    if (storageErr) {
        p = DASH_STORAGE_TIERS.low;
    } else if (freePct < 10) {
        p = DASH_STORAGE_TIERS.critical;
    } else if (freePct < 20) {
        p = DASH_STORAGE_TIERS.low;
    } else if (freePct < 40) {
        p = DASH_STORAGE_TIERS.watch;
    } else if (freePct < 70) {
        p = DASH_STORAGE_TIERS.healthy;
    } else {
        p = DASH_STORAGE_TIERS.abundant;
    }
    return {
        tierLabel: p.label,
        ring: p.ring,
        hover: p.hover,
        track: isDark ? p.trackDark : p.trackLight,
        trackHover: isDark ? 'rgba(148, 163, 184, 0.28)' : p.boxBorderLight,
        ink: isDark ? p.inkDark : p.inkLight,
        boxBg: isDark ? p.boxBgDark : p.boxBgLight,
        boxBorder: isDark ? p.boxBorderDark : p.boxBorderLight,
    };
}

function renderDashboardNvrStorage(items) {
    const workspace = document.getElementById('dashboardNvrStorageGrid');
    const loadingEl = document.getElementById('dashZonesLoading');
    const emptyEl = document.getElementById('dashZonesEmptyState');
    const zoneStorage = document.getElementById('dashZoneStorage');
    const zoneStorageGrid = document.getElementById('dashZoneStorageGrid');
    const zoneCamOnly = document.getElementById('dashZoneCamOnly');
    const zoneCamOnlyGrid = document.getElementById('dashZoneCamOnlyGrid');
    if (!workspace || !zoneStorageGrid || !zoneCamOnlyGrid) return;

    const allItems = Array.isArray(items) ? items : [];
    DashPagination.lastBreakdownItems = allItems;

    if (loadingEl) loadingEl.classList.add('hidden');
    _syncDashFleetFilterUI(allItems);

    if (!AppState.charts.nvrStorage) {
        AppState.charts.nvrStorage = {};
    }
    if (!AppState._dashCamChannelMap) {
        AppState._dashCamChannelMap = {};
    }

    if (allItems.length === 0) {
        if (zoneStorage) zoneStorage.classList.add('hidden');
        if (zoneCamOnly) zoneCamOnly.classList.add('hidden');
        if (emptyEl) {
            emptyEl.classList.remove('hidden');
            emptyEl.innerHTML = `
                <i class="ph ph-hard-drives text-3xl mb-2 block opacity-60"></i>
                <p>Chưa có thiết bị NVR nào được đăng ký trong hệ thống.</p>
            `;
        }
        Object.values(AppState.charts.nvrStorage).forEach(ch => {
            if (ch && typeof ch.destroy === 'function') ch.destroy();
        });
        AppState.charts.nvrStorage = {};
        AppState._nvrStorageGridIds = '';
        renderPaginationBar('dashNvrStoragePaginationBar', { total: 0 });
        renderPaginationBar('dashNvrCamOnlyPaginationBar', { total: 0 });
        return;
    }

    const section = document.getElementById('storageOverviewSection');
    const isFullscreen = Boolean(section && section.classList.contains('storage-charts-fullscreen'));
    const filterMode = isFullscreen ? 'all' : (DashPagination.fleetFilter || 'all');
    const searchQ = isFullscreen ? '' : (DashPagination.fleetSearch || '');

    // Separate fleet cleanly into Zone A (Storage + Camera) and Zone B (Camera-Only)
    let storageItems = allItems.filter(i => i.check_storage !== false);
    let camOnlyItems = allItems.filter(i => i.check_storage === false);

    if (searchQ) {
        storageItems = storageItems.filter(i => _matchesDashFleetSearch(i, searchQ));
        camOnlyItems = camOnlyItems.filter(i => _matchesDashFleetSearch(i, searchQ));
    }

    if (filterMode === 'storage') {
        camOnlyItems = [];
    } else if (filterMode === 'camera_only') {
        storageItems = [];
    } else if (filterMode === 'fault') {
        storageItems = storageItems.filter(_isDashNvrFaulty);
        camOnlyItems = camOnlyItems.filter(_isDashNvrFaulty);
    }

    // Empty state for filter / search
    if (storageItems.length === 0 && camOnlyItems.length === 0) {
        if (zoneStorage) zoneStorage.classList.add('hidden');
        if (zoneCamOnly) zoneCamOnly.classList.add('hidden');
        if (emptyEl) {
            emptyEl.classList.remove('hidden');
            if (filterMode === 'fault' && !searchQ) {
                emptyEl.innerHTML = `
                    <i class="ph ph-check-circle ink-online text-3xl mb-2 block"></i>
                    <p class="font-semibold ink-primary">Tất cả ${allItems.length} đầu ghi và camera đang hoạt động ổn định!</p>
                    <button type="button" onclick="setDashboardFleetFilter('all')" class="mt-3 btn btn-secondary btn-sm">Hiển thị toàn bộ đầu ghi</button>
                `;
            } else {
                emptyEl.innerHTML = `
                    <i class="ph ph-magnifying-glass text-3xl mb-2 block opacity-60"></i>
                    <p>Không tìm thấy đầu ghi nào khớp điều kiện lọc hiện tại.</p>
                    <button type="button" onclick="clearDashboardFleetSearch(); setDashboardFleetFilter('all')" class="mt-3 btn btn-secondary btn-sm">Đặt lại bộ lọc</button>
                `;
            }
        }
        Object.values(AppState.charts.nvrStorage).forEach(ch => {
            if (ch && typeof ch.destroy === 'function') ch.destroy();
        });
        AppState.charts.nvrStorage = {};
        AppState._nvrStorageGridIds = '';
        renderPaginationBar('dashNvrStoragePaginationBar', { total: 0 });
        renderPaginationBar('dashNvrCamOnlyPaginationBar', { total: 0 });
        return;
    }

    if (emptyEl) emptyEl.classList.add('hidden');

    // Pagination: disabled in Fullscreen Wallboard so ALL 15+ NVRs appear together on ONE screen
    const storageTotal = storageItems.length;
    const storageTotalPages = isFullscreen ? 1 : Math.max(1, Math.ceil(storageTotal / DashPagination.storagePageSize));
    if (DashPagination.storagePage > storageTotalPages) DashPagination.storagePage = storageTotalPages;
    const storageStart = isFullscreen ? 0 : (DashPagination.storagePage - 1) * DashPagination.storagePageSize;
    const pagedStorageItems = isFullscreen
        ? storageItems
        : storageItems.slice(storageStart, storageStart + DashPagination.storagePageSize);

    const camOnlyTotal = camOnlyItems.length;
    const camOnlyTotalPages = isFullscreen ? 1 : Math.max(1, Math.ceil(camOnlyTotal / DashPagination.camOnlyPageSize));
    if (DashPagination.camOnlyPage > camOnlyTotalPages) DashPagination.camOnlyPage = camOnlyTotalPages;
    const camOnlyStart = isFullscreen ? 0 : (DashPagination.camOnlyPage - 1) * DashPagination.camOnlyPageSize;
    const pagedCamOnlyItems = isFullscreen
        ? camOnlyItems
        : camOnlyItems.slice(camOnlyStart, camOnlyStart + DashPagination.camOnlyPageSize);

    // Show / hide zones & update section header stats
    if (zoneStorage) zoneStorage.classList.toggle('hidden', pagedStorageItems.length === 0);
    if (zoneCamOnly) {
        zoneCamOnly.classList.toggle('hidden', pagedCamOnlyItems.length === 0);
        zoneCamOnly.classList.toggle('dash-fleet-zone-camonly', pagedStorageItems.length > 0);
    }

    if (pagedStorageItems.length > 0) _updateZoneHeaderStats('storage', storageItems);
    if (pagedCamOnlyItems.length > 0) _updateZoneHeaderStats('camera_only', camOnlyItems);

    // Apply mathematically balanced symmetric column counts (zero orphan 1-card rows)
    const storageMaxCols = isFullscreen ? (pagedStorageItems.length > 8 ? 5 : 4) : 4;
    const camOnlyMaxCols = isFullscreen
        ? (pagedCamOnlyItems.length >= 11 ? 6 : 5)
        : 4;
    zoneStorageGrid.dataset.cols = String(_pickBalancedCols(pagedStorageItems.length, storageMaxCols));
    zoneCamOnlyGrid.dataset.cols = String(_pickBalancedCols(pagedCamOnlyItems.length, camOnlyMaxCols));

    const isDark = document.documentElement.classList.contains('dark');
    const storageSig = pagedStorageItems.map(i => `${i.nvr_id || i.id}`).join(',');
    const camOnlySig = pagedCamOnlyItems.map(i => `${i.nvr_id || i.id}`).join(',');
    const combinedSig = `S:[${storageSig}]|C:[${camOnlySig}]`;

    // Rebuild card skeletons ONLY when the displayed NVR set changes (zero flicker on 30s auto-refresh)
    if (AppState._nvrStorageGridIds !== combinedSig) {
        Object.values(AppState.charts.nvrStorage).forEach(ch => {
            if (ch && typeof ch.destroy === 'function') ch.destroy();
        });
        AppState.charts.nvrStorage = {};
        AppState._nvrStorageGridIds = combinedSig;

        zoneStorageGrid.innerHTML = pagedStorageItems.map(_buildStorageCardTemplate).join('');
        zoneCamOnlyGrid.innerHTML = pagedCamOnlyItems.map(_buildCamOnlyCardTemplate).join('');
    }

    // =========================================================================
    // ZONE A: In-Place Update for Storage + Camera NVRs (Donuts + Telemetry + LEDs)
    // =========================================================================
    pagedStorageItems.forEach((item) => {
        const nvrId = item.nvr_id || item.id;
        const status = (item.status || 'OFFLINE').toUpperCase();
        const isOnline = status === 'ONLINE';
        const storageErr = item.storage_error || (
            Array.isArray(item.drives) ? (item.drives.find(d => d && d.permission_denied)?.error_message || null) : null
        );

        let totalBytes = Number(item.total_bytes) || 0;
        let usedBytes = Number(item.used_bytes) || 0;
        if (totalBytes === 0 && Array.isArray(item.drives)) {
            item.drives.forEach(d => {
                totalBytes += (Number(d.total_bytes) || 0);
                usedBytes += (Number(d.used_bytes) || 0);
            });
        }
        const freeBytes = Math.max(0, totalBytes - usedBytes);
        const totalG = totalBytes > 0 ? (totalBytes / (1024 ** 3)).toFixed(2) : (parseFloat(item.total_space_g) || 0).toFixed(2);
        const freeG = totalBytes > 0 ? (freeBytes / (1024 ** 3)).toFixed(2) : (parseFloat(item.free_space_g) || 0).toFixed(2);
        const usedG = totalBytes > 0 ? (usedBytes / (1024 ** 3)).toFixed(2) : Math.max(0, parseFloat(totalG) - parseFloat(freeG)).toFixed(2);

        const freePct = parseFloat(totalG) > 0 ? Math.round((parseFloat(freeG) / parseFloat(totalG)) * 1000) / 10 : 0;
        const usedPct = parseFloat(totalG) > 0 ? Math.round((parseFloat(usedG) / parseFloat(totalG)) * 1000) / 10 : 0;

        const hasDiskData = totalBytes > 0 || parseFloat(totalG) > 0;
        const rawBurnRate = Number(item.burn_rate_gb_h);
        let burnRate = Number.isFinite(rawBurnRate) && rawBurnRate > 0 ? rawBurnRate : 0;
        if (burnRate === 0 && hasDiskData) {
            const totalCh = Number(item.channel_count) > 0 ? Number(item.channel_count) : 16;
            const offlineCh = Number(item.cameras_offline) || (Array.isArray(item.offline_channels) ? item.offline_channels.length : 0);
            const activeCh = Math.max(1, totalCh - offlineCh);
            burnRate = Math.max(5.0, Math.round(activeCh * 0.95 * 100) / 100);
        }
        const freeGNumForCalc = parseFloat(freeG) || 0;
        const rawHoursRem = Number(item.hours_remaining);
        const hoursRem = (Number.isFinite(rawHoursRem) && item.hours_remaining !== undefined && item.hours_remaining !== null && rawBurnRate > 0)
            ? rawHoursRem
            : (burnRate > 0 ? Math.round((freeGNumForCalc / burnRate) * 10) / 10 : 0);
        const daysRem = Math.round((hoursRem / 24) * 10) / 10;

        const badgeEl = document.getElementById(`nvrBadge_${nvrId}`);
        if (badgeEl) {
            let statusBadge = '<span class="badge badge-offline text-[10.5px] py-0.5 px-1.5">Offline</span>';
            if (storageErr) {
                statusBadge = `<span class="badge badge-warning text-[10.5px] py-0.5 px-1.5" title="${escapeHtml(storageErr)}">HTTP 403</span>`;
            } else if (isOnline) {
                statusBadge = '<span class="badge badge-neutral text-[10.5px] py-0.5 px-1.5"><span class="status-dot online" style="width:6px;height:6px;"></span>Online</span>';
            } else if (status === 'WARNING') {
                statusBadge = '<span class="badge badge-warning text-[10.5px] py-0.5 px-1.5">Cảnh báo</span>';
            }
            badgeEl.innerHTML = statusBadge;
        }

        const colorDotEl = document.getElementById(`nvrColorDot_${nvrId}`);
        const chartTheme = _getNvrChartTheme(freePct, Boolean(storageErr), isDark);
        const totEl = document.getElementById(`nvrTot_${nvrId}`);
        const freeEl = document.getElementById(`nvrFree_${nvrId}`);
        const freeBoxEl = document.getElementById(`nvrFreeBox_${nvrId}`);
        const freeLabelEl = document.getElementById(`nvrFreeLabel_${nvrId}`);
        const usedEl = document.getElementById(`nvrUsed_${nvrId}`);
        const pctEl = document.getElementById(`nvrPct_${nvrId}`);
        const pctLabelEl = document.getElementById(`nvrPctLabel_${nvrId}`);
        const centerTimeEl = document.getElementById(`nvrCenterTime_${nvrId}`);
        const burnRateEl = document.getElementById(`nvrBurnRate_${nvrId}`);
        const timeBoxEl = document.getElementById(`nvrTimeBox_${nvrId}`);
        const timeLabelEl = document.getElementById(`nvrTimeLabel_${nvrId}`);
        const timeRemEl = document.getElementById(`nvrTimeRem_${nvrId}`);
        const runwayEl = document.getElementById(`nvrRunway_${nvrId}`);

        if (colorDotEl) {
            colorDotEl.style.backgroundColor = chartTheme.ring;
        }

        if (storageErr) {
            if (totEl) totEl.textContent = '--';
            if (freeEl) freeEl.textContent = 'HTTP 403';
            if (freeBoxEl) {
                freeBoxEl.className = 'flex items-center justify-between gap-1.5 px-2 py-0.5 rounded text-xs';
                freeBoxEl.style.backgroundColor = chartTheme.boxBg;
                freeBoxEl.style.border = `1px solid ${chartTheme.boxBorder}`;
                freeBoxEl.style.color = chartTheme.ink;
            }
            if (freeLabelEl) freeLabelEl.textContent = 'HDD bị khóa:';
            if (usedEl) usedEl.innerHTML = '<span class="ink-warning">Thiếu quyền Store Mgmt</span>';
            if (pctLabelEl) pctLabelEl.textContent = 'Quyền';
            if (pctEl) {
                pctEl.textContent = '403';
                pctEl.className = 'text-[14px] font-bold font-mono leading-none mt-0.5';
                pctEl.style.color = chartTheme.ink;
            }
            if (centerTimeEl) {
                centerTimeEl.textContent = 'Khóa HDD';
                centerTimeEl.className = 'text-[10px] font-mono font-semibold ink-warning mt-0.5 leading-none';
            }
            if (burnRateEl) burnRateEl.textContent = '-- GB/h';
            if (timeBoxEl) timeBoxEl.className = 'status-box-warning rounded-md px-2 py-0.5 flex flex-col justify-between min-w-0';
            if (timeRemEl) timeRemEl.textContent = 'Thiếu quyền';
            if (runwayEl) {
                runwayEl.className = 'text-[11px] font-medium px-2 py-0.5 rounded status-box-warning flex items-center justify-between gap-1 truncate';
                runwayEl.innerHTML = '<span class="truncate"><i class="ph ph-lock mr-1"></i>Bật quyền Store Management</span>';
            }
        } else {
            if (totEl) totEl.textContent = `${totalG}G`;
            if (freeEl) freeEl.textContent = `${freeG}G`;
            if (freeBoxEl) {
                freeBoxEl.className = 'flex items-center justify-between gap-1.5 px-2 py-0.5 rounded text-xs';
                freeBoxEl.style.backgroundColor = chartTheme.boxBg;
                freeBoxEl.style.border = `1px solid ${chartTheme.boxBorder}`;
                freeBoxEl.style.color = chartTheme.ink;
            }
            if (freeLabelEl) freeLabelEl.textContent = 'Trống:';
            if (usedEl) usedEl.textContent = `${usedG}G (${usedPct}%)`;
            if (pctLabelEl) pctLabelEl.textContent = 'Trống';
            if (pctEl) {
                pctEl.textContent = `${freePct}%`;
                pctEl.className = 'text-[14px] font-bold font-mono leading-none mt-0.5';
                pctEl.style.color = chartTheme.ink;
            }

            if (!hasDiskData) {
                if (centerTimeEl) {
                    centerTimeEl.textContent = 'Chưa có ổ';
                    centerTimeEl.className = 'text-[10px] font-mono ink-muted mt-0.5 leading-none';
                }
                if (burnRateEl) burnRateEl.textContent = '-- GB/h';
                if (timeBoxEl) timeBoxEl.className = 'status-box-neutral rounded-md px-2 py-0.5 flex flex-col justify-between min-w-0';
                if (timeRemEl) timeRemEl.textContent = '--';
                if (runwayEl) {
                    runwayEl.className = 'text-[11px] font-medium px-2 py-0.5 rounded status-box-neutral flex items-center justify-between gap-1 truncate';
                    runwayEl.innerHTML = '<span class="truncate">Chưa có dữ liệu ổ cứng</span>';
                }
            } else {
                const formattedBurn = burnRate.toFixed(1).replace(/\.0$/, '');
                if (burnRateEl) burnRateEl.textContent = `~${formattedBurn} GB/h`;

                const hoursDisplay = hoursRem >= 100
                    ? Math.round(hoursRem).toLocaleString('vi-VN')
                    : hoursRem.toFixed(1).replace(/\.0$/, '');

                let centerTxt = '';
                let centerInk = 'ink-secondary';
                let timeCls = 'surface-subtle';
                let timeHtml = '';
                let runwayCls = 'surface-subtle ink-secondary';
                let runwayHtml = '';

                if (hoursRem <= 0) {
                    centerTxt = '0h (Đầy!)';
                    centerInk = 'ink-error';
                    timeCls = 'status-box-error';
                    timeHtml = '0h (Đầy)';
                    runwayCls = 'status-box-error';
                    runwayHtml = '<span class="truncate"><i class="ph ph-warning-circle mr-1"></i>Hết dung lượng trống</span><span class="font-mono font-bold">0h</span>';
                } else if (hoursRem < 17) {
                    centerTxt = `~${hoursDisplay}h`;
                    centerInk = 'ink-error';
                    timeCls = 'status-box-error';
                    timeHtml = `~${hoursDisplay}h <span class="font-normal opacity-80">(${daysRem}d)</span>`;
                    runwayCls = 'status-box-error';
                    runwayHtml = hoursRem < 7
                        ? '<span class="truncate"><i class="ph ph-warning mr-1"></i>Thiếu ca 7h &amp; 17h</span>'
                        : '<span class="truncate"><i class="ph ph-warning mr-1"></i>Đủ 7h · Thiếu ca 17h</span>';
                } else if (hoursRem < 48) {
                    centerTxt = hoursRem < 24 ? `~${hoursDisplay}h` : `~${daysRem} ngày`;
                    centerInk = 'ink-warning';
                    timeCls = 'status-box-warning';
                    timeHtml = `~${hoursDisplay}h <span class="font-normal opacity-80">(${daysRem}d)</span>`;
                    runwayCls = 'status-box-warning';
                    runwayHtml = '<span class="truncate"><i class="ph ph-check-circle mr-1"></i>Đủ ca 7h &amp; 17h</span><span class="font-mono flex-shrink-0">&lt;2d</span>';
                } else {
                    centerTxt = hoursRem >= 9999 ? '>999h' : `~${daysRem} ngày`;
                    centerInk = 'ink-secondary';
                    timeCls = 'surface-subtle';
                    timeHtml = hoursRem >= 9999
                        ? '<span class="ink-primary">&gt;999h</span>'
                        : `<span class="ink-primary">~${hoursDisplay}h</span> <span class="font-normal ink-muted">(${daysRem}d)</span>`;
                    runwayCls = 'surface-subtle ink-secondary';
                    runwayHtml = `<span class="truncate"><i class="ph ph-check-circle ink-brand mr-1"></i>Đủ ca Sáng &amp; Chiều</span><span class="font-mono flex-shrink-0" style="color: ${chartTheme.ink};">${chartTheme.tierLabel}</span>`;
                }

                if (centerTimeEl) {
                    centerTimeEl.textContent = centerTxt;
                    centerTimeEl.className = `text-[10px] font-mono font-semibold mt-0.5 leading-none ${centerInk}`;
                }
                if (timeBoxEl) timeBoxEl.className = `${timeCls} rounded-md px-2 py-0.5 flex flex-col justify-between min-w-0`;
                if (timeLabelEl) timeLabelEl.className = `text-[10.5px] font-medium truncate ${hoursRem >= 48 ? 'ink-muted' : ''}`;
                if (timeRemEl) timeRemEl.innerHTML = timeHtml;
                if (runwayEl) {
                    runwayEl.className = `text-[11px] font-medium px-2 py-0.5 rounded ${runwayCls} flex items-center justify-between gap-1 truncate`;
                    runwayEl.innerHTML = runwayHtml;
                }
            }
        }

        // Shared camera LEDs + faults + header chip
        _updateDashCardCameraSection(item);

        // Update Chart.js Donut silently in-place
        const freeGNum = storageErr ? 0 : parseFloat(freeG);
        const usedGNum = storageErr ? 1 : parseFloat(usedG);
        const freeColor = chartTheme.ring;
        const freeHoverColor = chartTheme.hover;
        const trackColor = chartTheme.track;
        const trackHoverColor = chartTheme.trackHover;
        const arcSpacing = (freeGNum > 0 && usedGNum > 0) ? 2 : 0;
        const canvas = document.getElementById(`chartStorageNvr_${nvrId}`);

        if (canvas) {
            canvas._nvrChartMeta = {
                storageErr,
                freePct,
                usedPct,
                burnRate,
                hoursRem,
                daysRem,
                hasDiskData,
            };

            if (AppState.charts.nvrStorage[nvrId]) {
                const chart = AppState.charts.nvrStorage[nvrId];
                chart.data.datasets[0].data = [freeGNum, usedGNum];
                chart.data.datasets[0].backgroundColor = [freeColor, trackColor];
                chart.data.datasets[0].hoverBackgroundColor = [freeHoverColor, trackHoverColor];
                chart.data.datasets[0].spacing = arcSpacing;
                chart.update('none');
            } else {
                AppState.charts.nvrStorage[nvrId] = new Chart(canvas, {
                    type: 'doughnut',
                    data: {
                        labels: ['Còn trống', 'Đã sử dụng'],
                        datasets: [{
                            data: [freeGNum, usedGNum],
                            backgroundColor: [freeColor, trackColor],
                            hoverBackgroundColor: [freeHoverColor, trackHoverColor],
                            borderWidth: 0,
                            borderRadius: 6,
                            spacing: arcSpacing,
                            hoverOffset: 3
                        }]
                    },
                    options: {
                        responsive: true,
                        maintainAspectRatio: false,
                        animation: { duration: 400 },
                        cutout: '72%',
                        plugins: {
                            legend: { display: false },
                            tooltip: {
                                callbacks: {
                                    label: function(ctx) {
                                        const meta = ctx.chart.canvas._nvrChartMeta || {};
                                        if (meta.storageErr) {
                                            return ' Thiếu quyền đọc ổ cứng (HTTP 403)';
                                        }
                                        const pct = ctx.dataIndex === 0 ? meta.freePct : meta.usedPct;
                                        return ` ${ctx.label}: ${ctx.raw}G (${pct ?? 0}%)`;
                                    },
                                    afterBody: function(items) {
                                        if (!items || !items.length) return [];
                                        const meta = items[0].chart.canvas._nvrChartMeta || {};
                                        if (meta.storageErr || !meta.hasDiskData) return [];
                                        const burnTxt = Number(meta.burnRate || 0).toFixed(1).replace(/\.0$/, '');
                                        const hrsTxt = meta.hoursRem >= 100
                                            ? Math.round(meta.hoursRem).toLocaleString('vi-VN')
                                            : Number(meta.hoursRem || 0).toFixed(1).replace(/\.0$/, '');
                                        return [
                                            `Tiêu hao: ~${burnTxt} GB/giờ`,
                                            meta.hoursRem <= 0
                                                ? 'Thời gian còn: 0 giờ (Đã đầy)'
                                                : `Thời gian còn: ~${hrsTxt} giờ (${meta.daysRem} ngày)`
                                        ];
                                    }
                                }
                            }
                        }
                    }
                });
            }
        }
    });

    // =========================================================================
    // ZONE B: In-Place Update for Camera-Only NVRs (Zero Chart Overhead)
    // =========================================================================
    pagedCamOnlyItems.forEach((item) => {
        const nvrId = item.nvr_id || item.id;
        const status = (item.status || 'OFFLINE').toUpperCase();
        const badgeEl = document.getElementById(`nvrBadge_${nvrId}`);
        if (badgeEl) {
            if (status === 'OFFLINE') {
                badgeEl.innerHTML = '<span class="badge badge-offline text-[10px] py-0 px-1.5">Offline</span>';
            } else if (status === 'WARNING') {
                badgeEl.innerHTML = '<span class="badge badge-warning text-[10px] py-0 px-1.5">Cảnh báo</span>';
            } else {
                badgeEl.innerHTML = '';
            }
        }
        _updateDashCardCameraSection(item);
    });

    // Sync Wallboard Telemetry HUD theme colors whenever charts re-render (e.g. Light/Dark toggle)
    if (AppState.dashboardStats && AppState._lastWallboardHudMeta) {
        renderWallboardTelemetryHud(AppState.dashboardStats, allItems, AppState._lastWallboardHudMeta);
    }

    // Independent pagination bars (hidden automatically in Fullscreen Wallboard)
    renderPaginationBar('dashNvrStoragePaginationBar', {
        page: DashPagination.storagePage,
        pageSize: DashPagination.storagePageSize,
        total: (!isFullscreen && storageTotalPages > 1) ? storageTotal : 0,
        totalPages: storageTotalPages,
        itemLabel: 'đầu ghi Ổ cứng & Camera',
        pageSizeOptions: [8, 12, 24],
        onPageChange: (nextPage) => {
            DashPagination.storagePage = nextPage;
            renderDashboardNvrStorage(allItems);
        },
        onPageSizeChange: (nextSize) => {
            DashPagination.storagePageSize = nextSize;
            DashPagination.storagePage = 1;
            renderDashboardNvrStorage(allItems);
        },
    });

    renderPaginationBar('dashNvrCamOnlyPaginationBar', {
        page: DashPagination.camOnlyPage,
        pageSize: DashPagination.camOnlyPageSize,
        total: (!isFullscreen && camOnlyTotalPages > 1) ? camOnlyTotal : 0,
        totalPages: camOnlyTotalPages,
        itemLabel: 'đầu ghi chỉ Camera',
        pageSizeOptions: [12, 16, 24, 48],
        onPageChange: (nextPage) => {
            DashPagination.camOnlyPage = nextPage;
            renderDashboardNvrStorage(allItems);
        },
        onPageSizeChange: (nextSize) => {
            DashPagination.camOnlyPageSize = nextSize;
            DashPagination.camOnlyPage = 1;
            renderDashboardNvrStorage(allItems);
        },
    });
}

async function loadDashboardOfflineCameraLogs(resetPage = false) {
    const tbody = document.getElementById('cameraOfflineLogsTbody');
    if (!tbody) return;
    if (resetPage) DashPagination.camLogsPage = 1;

    const nvrFilterEl = document.getElementById('dashCamLogNvrFilter');
    if (nvrFilterEl && nvrFilterEl.options.length <= 1 && Array.isArray(AppState.nvrs)) {
        AppState.nvrs.forEach(n => {
            const opt = document.createElement('option');
            opt.value = n.id;
            opt.textContent = n.name;
            nvrFilterEl.appendChild(opt);
        });
    }

    apiRequest('/events/status').then(streams => {
        const badge = document.getElementById('badgeLiveStreamActive');
        if (!badge || !Array.isArray(streams)) return;
        const total = streams.length;
        const connected = streams.filter(s => s.connected).length;
        if (total > 0 && connected === total) {
            badge.className = 'badge badge-online';
            badge.innerHTML = `<span class="status-dot online"></span><span>Đang lắng nghe ${connected}/${total} đầu ghi</span>`;
        } else if (connected > 0) {
            badge.className = 'badge badge-warning';
            badge.innerHTML = `<span class="status-dot warning"></span><span>Kết nối ${connected}/${total} đầu ghi</span>`;
        }
    }).catch(() => {});

    const selectedNvrId = nvrFilterEl ? nvrFilterEl.value : '';
    const typeFilterEl = document.getElementById('dashCamLogTypeFilter');
    const filterMode = typeFilterEl ? typeFilterEl.value : 'ALL';

    let url = `/dashboard/camera-offline-logs/paged?page=${DashPagination.camLogsPage}&page_size=${DashPagination.camLogsPageSize}`;
    if (selectedNvrId) url += `&nvr_id=${encodeURIComponent(selectedNvrId)}`;
    if (filterMode === 'STREAM') {
        url += '&source=eventManager.cgi';
    } else if (filterMode === 'VIDEO_LOSS') {
        url += '&event_type=VIDEO_LOSS';
    }

    try {
        const data = await apiRequest(url);
        const logs = Array.isArray(data) ? data : (data.items || []);
        DashPagination.camLogsPage = data.page || 1;
        DashPagination.camLogsPageSize = data.page_size || DashPagination.camLogsPageSize;
        DashPagination.camLogsTotal = data.total ?? logs.length;
        DashPagination.camLogsTotalPages = data.total_pages || 1;

        renderDashboardOfflineCameraLogsTable(logs, filterMode);
        renderPaginationBar('dashCamLogsPaginationBar', {
            page: DashPagination.camLogsPage,
            pageSize: DashPagination.camLogsPageSize,
            total: DashPagination.camLogsTotal,
            totalPages: DashPagination.camLogsTotalPages,
            itemLabel: 'sự kiện camera',
            pageSizeOptions: [10, 20, 50],
            onPageChange: (nextPage) => {
                DashPagination.camLogsPage = nextPage;
                loadDashboardOfflineCameraLogs(false);
            },
            onPageSizeChange: (nextSize) => {
                DashPagination.camLogsPageSize = nextSize;
                DashPagination.camLogsPage = 1;
                loadDashboardOfflineCameraLogs(false);
            },
        });
    } catch (err) {
        console.error('Failed to load camera offline logs:', err);
        renderPaginationBar('dashCamLogsPaginationBar', { total: 0 });
        tbody.innerHTML = `
            <tr>
                <td colspan="7" class="table-state-cell ink-error">
                    <i class="ph ph-warning-circle text-lg mr-2 align-middle"></i>Lỗi tải nhật ký camera: ${escapeHtml(err.message)}
                </td>
            </tr>
        `;
    }
}

function renderDashboardOfflineCameraLogsTable(logs, filterMode = 'STREAM') {
    const tbody = document.getElementById('cameraOfflineLogsTbody');
    if (!tbody) return;

    if (!logs || logs.length === 0) {
        const emptyHint = filterMode === 'STREAM'
            ? 'Chưa ghi nhận sự cố mất tín hiệu mới nào đẩy về từ đầu ghi. Khi camera mất hình, hệ thống sẽ tự động ghi log tại đây và gửi cảnh báo Telegram.'
            : 'Tất cả camera đang có tín hiệu ổn định. Không có sự cố mất hình phù hợp bộ lọc.';

        tbody.innerHTML = `
            <tr>
                <td colspan="7" class="table-state-cell">
                    <i class="ph ph-check-circle ink-online text-2xl mb-2 block"></i>
                    <span class="block max-w-xl mx-auto ink-secondary">${emptyHint}</span>
                    ${filterMode === 'STREAM' ? `<button type="button" onclick="const el=document.getElementById('dashCamLogTypeFilter'); if(el){el.value='ALL'; loadDashboardOfflineCameraLogs(true);}" class="mt-3 btn btn-ghost btn-sm ink-brand">Xem toàn bộ lịch sử quét trước đây &rarr;</button>` : ''}
                </td>
            </tr>
        `;
        return;
    }

    tbody.innerHTML = logs.map(item => {
        const statusBadge = item.is_loss
            ? `<span class="badge badge-offline"><span class="status-dot offline"></span>Mất tín hiệu</span>`
            : `<span class="badge badge-online"><i class="ph ph-check-circle text-sm"></i>Đã khôi phục</span>`;

        const teleBadge = item.telegram_sent
            ? `<span class="inline-flex items-center gap-1.5 ink-online text-[13px] font-medium"><i class="ph ph-paper-plane-tilt text-sm"></i><span>Đã gửi Telegram</span></span>`
            : `<span class="ink-muted text-[13px]">—</span>`;

        const checkBtn = item.channel_no && item.nvr_id && !String(item.channel_no).includes(',')
            ? `<button type="button" data-nvr-id="${item.nvr_id}" data-ch-no="${item.channel_no}" data-cam-name="${escapeHtml(item.camera_name || '')}" data-nvr-ip="${escapeHtml(item.nvr_ip || '')}" onclick="openSnapshotModal(Number(this.dataset.nvrId), Number(this.dataset.chNo), this.dataset.camName, this.dataset.nvrIp)" class="btn btn-secondary btn-sm" title="Xem ảnh chụp trực tiếp từ đầu ghi">
                <i class="ph ph-camera text-base ink-brand"></i><span>Xem ảnh</span>
            </button>`
            : '<span class="ink-muted">—</span>';

        return `
            <tr class="${item.is_loss ? 'row-fault' : ''}">
                <td class="font-mono text-[13px] ink-secondary whitespace-nowrap">${formatDate(item.created_at)}</td>
                <td class="whitespace-nowrap">
                    <div class="font-semibold ink-primary">${escapeHtml(item.nvr_name)}</div>
                    ${item.nvr_ip ? `<div class="text-xs ink-muted font-mono">${escapeHtml(item.nvr_ip)}</div>` : ''}
                </td>
                <td>
                    <span class="font-mono font-bold ink-brand">CH${String(item.channel_no || '??').padStart(2, '0')}</span>
                    <span class="ink-primary ml-2">${escapeHtml(item.camera_name || 'Camera')}</span>
                </td>
                <td>${statusBadge}</td>
                <td>${teleBadge}</td>
                <td>
                    <span class="badge badge-neutral font-mono">
                        <i class="ph ph-lightning text-xs ink-brand"></i>
                        <span>${escapeHtml(item.source || 'eventManager.cgi')}</span>
                    </span>
                </td>
                <td class="text-right whitespace-nowrap">${checkBtn}</td>
            </tr>
        `;
    }).join('');
}

async function loadDashboardHourlyBurnRates() {
    const tbody = document.getElementById('dashboardHourlyBurnRatesTbody');
    if (!tbody) return;

    const shiftBadge = document.getElementById('badgeHourlyShiftCurrent');
    if (shiftBadge) {
        const now = new Date();
        const hr = now.getHours() + now.getMinutes() / 60;
        if (hr >= 7 && hr < 14) {
            shiftBadge.className = 'badge badge-info';
            shiftBadge.innerHTML = '<i class="ph ph-sun text-sm"></i><span>Đang Ca Sáng (07:00 – 14:00)</span>';
        } else {
            shiftBadge.className = 'badge badge-warning';
            shiftBadge.innerHTML = '<i class="ph ph-moon text-sm"></i><span>Đang Ca Chiều (14:00 – 07:00)</span>';
        }
    }

    try {
        const data = await apiRequest('/shifts/hourly-burn-rates');
        renderDashboardHourlyBurnRates(data);
    } catch (err) {
        console.error('Failed to load hourly burn rates:', err);
        tbody.innerHTML = `
            <tr>
                <td colspan="8" class="table-state-cell ink-error">
                    <i class="ph ph-warning-circle text-lg mr-2 align-middle"></i>Lỗi tính toán tốc độ tiêu hao: ${escapeHtml(err.message)}
                </td>
            </tr>
        `;
    }
}

function renderDashboardHourlyBurnRates(rates) {
    const tbody = document.getElementById('dashboardHourlyBurnRatesTbody');
    if (!tbody) return;

    DashPagination.lastBurnRates = Array.isArray(rates) ? rates : [];
    const total = DashPagination.lastBurnRates.length;

    if (total === 0) {
        renderPaginationBar('dashBurnRatesPaginationBar', { total: 0 });
        tbody.innerHTML = `
            <tr>
                <td colspan="8" class="table-state-cell">
                    Chưa có dữ liệu tốc độ tiêu hao ổ cứng.
                </td>
            </tr>
        `;
        return;
    }

    const totalPages = Math.max(1, Math.ceil(total / DashPagination.burnPageSize));
    if (DashPagination.burnPage > totalPages) DashPagination.burnPage = totalPages;
    const startIdx = (DashPagination.burnPage - 1) * DashPagination.burnPageSize;
    const pagedRates = DashPagination.lastBurnRates.slice(startIdx, startIdx + DashPagination.burnPageSize);

    tbody.innerHTML = pagedRates.map(nvr => {
        const hasPermErr = Boolean(nvr.storage_error);
        const morningBadge = hasPermErr
            ? `<span class="badge badge-warning"><i class="ph ph-lock text-xs"></i>HTTP 403</span>`
            : (nvr.can_last_morning
                ? `<span class="badge badge-online"><i class="ph ph-check-circle text-sm"></i>Đủ (~${nvr.morning_required_gb}G)</span>`
                : `<span class="badge badge-offline"><i class="ph ph-x-circle text-sm"></i>Thiếu (~${nvr.morning_required_gb}G)</span>`);

        const afternoonBadge = hasPermErr
            ? `<span class="badge badge-warning"><i class="ph ph-lock text-xs"></i>HTTP 403</span>`
            : (nvr.can_last_afternoon
                ? `<span class="badge badge-online"><i class="ph ph-check-circle text-sm"></i>Đủ (~${nvr.afternoon_required_gb}G)</span>`
                : `<span class="badge badge-offline"><i class="ph ph-x-circle text-sm"></i>Thiếu (~${nvr.afternoon_required_gb}G)</span>`);

        let remHtml = '';
        if (hasPermErr) {
            remHtml = '<span class="ink-warning font-medium text-[13px]">Thiếu quyền đọc HDD</span>';
        } else if (nvr.hours_remaining >= 999) {
            remHtml = '<span class="ink-online font-mono font-bold">&gt; 1,000 giờ</span>';
        } else if (nvr.hours_remaining < 17) {
            remHtml = `<span class="ink-error font-mono font-bold"><i class="ph ph-warning mr-1"></i>${nvr.hours_remaining} giờ (Gần đầy)</span>`;
        } else {
            remHtml = `<span class="ink-primary font-mono font-semibold">${nvr.hours_remaining} giờ</span> <span class="text-xs ink-muted">(${nvr.days_remaining} ngày)</span>`;
        }

        const storageCell = hasPermErr
            ? `<div class="ink-warning font-semibold"><i class="ph ph-lock mr-1"></i>HTTP 403</div><div class="text-xs ink-muted">Thiếu quyền đọc ổ cứng</div>`
            : `<div class="font-mono font-bold ${nvr.free_gb < 100 ? 'ink-error' : 'ink-online'}">${nvr.free_gb} GB</div><div class="text-xs ink-muted font-mono">/ ${nvr.total_gb} GB</div>`;

        return `
            <tr>
                <td class="whitespace-nowrap">
                    <div class="flex items-center gap-2 font-semibold ink-primary">
                        <i class="ph ph-hard-drive text-base ink-brand"></i>
                        <span>${escapeHtml(nvr.name)}</span>
                    </div>
                </td>
                <td class="font-mono text-[13px] ink-secondary whitespace-nowrap">${escapeHtml(nvr.ip)}:${nvr.port}</td>
                <td class="col-num whitespace-nowrap">${storageCell}</td>
                <td class="col-num font-mono font-semibold ink-brand whitespace-nowrap">~${nvr.burn_rate_gb_h} GB/h</td>
                <td>${morningBadge}</td>
                <td>${afternoonBadge}</td>
                <td class="col-num whitespace-nowrap">${remHtml}</td>
                <td class="text-right whitespace-nowrap">
                    <button type="button" onclick="switchTab('shifts')" class="btn btn-secondary btn-sm" title="Xem lịch sử các ca kiểm tra">
                        <span>Chi tiết ca</span>
                        <i class="ph ph-arrow-right text-sm"></i>
                    </button>
                </td>
            </tr>
        `;
    }).join('');

    renderPaginationBar('dashBurnRatesPaginationBar', {
        page: DashPagination.burnPage,
        pageSize: DashPagination.burnPageSize,
        total,
        totalPages,
        itemLabel: 'đầu ghi NVR',
        pageSizeOptions: [10, 20, 50],
        onPageChange: (nextPage) => {
            DashPagination.burnPage = nextPage;
            renderDashboardHourlyBurnRates(DashPagination.lastBurnRates);
        },
        onPageSizeChange: (nextSize) => {
            DashPagination.burnPageSize = nextSize;
            DashPagination.burnPage = 1;
            renderDashboardHourlyBurnRates(DashPagination.lastBurnRates);
        },
    });
}

function _setStorageFullscreenUI(active) {
    const section = document.getElementById('storageOverviewSection');
    const icon = document.getElementById('iconStorageFullscreen');
    const label = document.getElementById('labelStorageFullscreen');
    const detailBtn = document.getElementById('btnDashStorageDetailNvrs');
    if (!section) return;

    if (active) {
        document.body.classList.add('storage-wallboard-active', 'overflow-hidden');
        section.classList.add('storage-charts-fullscreen');
        if (icon) icon.className = 'ph ph-corners-in text-base';
        if (label) label.textContent = 'Thu nhỏ (ESC)';
        if (detailBtn) detailBtn.classList.add('hidden');

        const tickClock = () => {
            const el = document.getElementById('wallboardClock');
            if (el) el.textContent = new Date().toLocaleTimeString('vi-VN', { hour12: false });
        };
        tickClock();
        if (window._wallboardClockTimer) clearInterval(window._wallboardClockTimer);
        window._wallboardClockTimer = setInterval(tickClock, 1000);
    } else {
        document.body.classList.remove('storage-wallboard-active', 'overflow-hidden');
        section.classList.remove('storage-charts-fullscreen');
        if (icon) icon.className = 'ph ph-corners-out text-base';
        if (label) label.textContent = 'Wallboard';
        if (detailBtn) detailBtn.classList.remove('hidden');

        if (window._wallboardClockTimer) {
            clearInterval(window._wallboardClockTimer);
            window._wallboardClockTimer = null;
        }
    }

    // Re-render fleet immediately so Wallboard shows ALL NVRs un-paginated across both zones
    // and exiting Wallboard restores normal filter & pagination state cleanly
    if (Array.isArray(DashPagination.lastBreakdownItems) && DashPagination.lastBreakdownItems.length > 0) {
        renderDashboardNvrStorage(DashPagination.lastBreakdownItems);
    }

    if (AppState.charts && AppState.charts.nvrStorage) {
        requestAnimationFrame(() => {
            Object.values(AppState.charts.nvrStorage).forEach(ch => {
                if (ch && typeof ch.resize === 'function') ch.resize();
            });
        });
    }
}

async function toggleStorageChartsFullscreen() {
    const section = document.getElementById('storageOverviewSection');
    if (!section) return;

    const isActive = section.classList.contains('storage-charts-fullscreen');
    if (!isActive) {
        _setStorageFullscreenUI(true);
        if (document.documentElement.requestFullscreen && !document.fullscreenElement) {
            try {
                await document.documentElement.requestFullscreen();
            } catch {
                // CSS fullscreen overlay remains active
            }
        }
    } else {
        await exitStorageFullscreenIfActive();
    }
}

async function exitStorageFullscreenIfActive() {
    const section = document.getElementById('storageOverviewSection');
    if (section && section.classList.contains('storage-charts-fullscreen')) {
        _setStorageFullscreenUI(false);
    }
    if (document.fullscreenElement && document.exitFullscreen) {
        try {
            await document.exitFullscreen();
        } catch {
            // Ignore if already exited
        }
    }
}

if (!window._storageFullscreenListenersBound) {
    window._storageFullscreenListenersBound = true;
    document.addEventListener('fullscreenchange', () => {
        if (!document.fullscreenElement) {
            const section = document.getElementById('storageOverviewSection');
            if (section && section.classList.contains('storage-charts-fullscreen')) {
                _setStorageFullscreenUI(false);
            }
        }
    });
    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') {
            const pollModal = document.getElementById('modalPollingSettings');
            if (pollModal && !pollModal.classList.contains('hidden')) {
                if (typeof closePollingSettingsModal === 'function') closePollingSettingsModal();
                return;
            }
            const snapModal = document.getElementById('modalSnapshotPreview');
            if (snapModal && !snapModal.classList.contains('hidden')) {
                if (typeof closeSnapshotModal === 'function') closeSnapshotModal();
                return;
            }
            const section = document.getElementById('storageOverviewSection');
            if (section && section.classList.contains('storage-charts-fullscreen')) {
                exitStorageFullscreenIfActive();
            }
        }
    });
}
